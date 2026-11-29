"""Keeping a collection's lexical index in step with the collection.

Ingest writes a document's chunks to Chroma and to the lexical index under
one per-collection lock (``collection_lock``). A collection that already held
chunks when its index was first created gets a ``stale`` index, which a
backfill fills from the stored chunk texts; the same lock makes each backfill
page atomic against ingest, and a final pass under the lock reconciles the
ids, so a document re-ingested during the backfill is indexed in its latest
version.

A backfill starts on the first hybrid search of a collection without a ready
index, when hybrid search is switched on, or from the explicit build route.
It runs in the background: searches meanwhile run vector-only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from loguru import logger

from syft_space.components.vector_stores.chromadb_local.lexical_index import (
    BUILDING,
    READY,
    STALE,
    ChunkRow,
    LexicalIndex,
)

_PAGE = 1000

_locks: dict[tuple[int, str], asyncio.Lock] = {}
_backfills: dict[str, asyncio.Task] = {}


def collection_lock(collection_name: str) -> asyncio.Lock:
    """The lock that orders lexical writes of one collection."""
    key = (id(asyncio.get_running_loop()), collection_name)
    lock = _locks.get(key)
    if lock is None:
        lock = _locks[key] = asyncio.Lock()
    return lock


async def prepare(index: LexicalIndex, collection: Any) -> bool:
    """Create the index if missing; False when it cannot be written.

    Caller holds the collection lock and calls this before writing to Chroma:
    a collection that is empty now gets a ready index, one that already holds
    chunks a stale one.
    """
    try:
        if index.exists():
            return True
        held = await collection.count()
        await asyncio.to_thread(index.create, READY if held == 0 else STALE)
        return True
    except Exception as e:
        logger.warning(
            f"Lexical index of {index.collection_name} unavailable: "
            f"{type(e).__name__}: {e}"
        )
        return False


async def write_documents(
    index: LexicalIndex, doc_ids: Sequence[str], rows: Sequence[ChunkRow]
) -> None:
    """Replace the chunks of ``doc_ids`` with ``rows``; a failure marks the
    index stale instead of failing the ingest that already reached Chroma."""
    try:
        await asyncio.to_thread(index.replace_documents, doc_ids, rows)
    except Exception as e:
        logger.warning(
            f"Lexical index write to {index.collection_name} failed, marking it "
            f"stale: {type(e).__name__}: {e}"
        )
        await mark_stale(index)


async def delete_documents(index: LexicalIndex, doc_ids: Sequence[str]) -> None:
    if not doc_ids or not index.exists():
        return
    try:
        await asyncio.to_thread(index.delete_documents, doc_ids)
    except Exception as e:
        logger.warning(f"Lexical index delete failed: {type(e).__name__}: {e}")
        await mark_stale(index)


async def mark_stale(index: LexicalIndex) -> None:
    try:
        await asyncio.to_thread(index.set_state, STALE)
    except Exception as e:
        logger.warning(f"Could not mark {index.collection_name} stale: {e}")


def rows_from(
    ids: Sequence[str],
    documents: Sequence[str | None],
    metadatas: Sequence[dict[str, Any] | None],
) -> list[ChunkRow]:
    return [
        ChunkRow(
            chunk_id=chunk_id,
            doc_id=str((metadata or {}).get("doc_id") or ""),
            text=document or "",
        )
        for chunk_id, document, metadata in zip(ids, documents, metadatas, strict=True)
    ]


# -- backfill ---------------------------------------------------------------


def backfill_running(collection_name: str) -> bool:
    task = _backfills.get(collection_name)
    return task is not None and not task.done()


def start_backfill(collection_name: str, open_collection: Any) -> bool:
    """Start a background backfill unless one runs; True when one runs now.

    ``open_collection`` is an async callable returning the Chroma collection.
    """
    if backfill_running(collection_name):
        return True
    _backfills[collection_name] = asyncio.create_task(
        _run_backfill(collection_name, open_collection),
        name=f"LexicalBackfill[{collection_name}]",
    )
    return True


async def _run_backfill(collection_name: str, open_collection: Any) -> None:
    try:
        collection = await open_collection()
        await backfill(LexicalIndex(collection_name), collection)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.opt(exception=e).error(
            f"Lexical backfill of {collection_name} failed: {type(e).__name__}: {e}"
        )


async def backfill(index: LexicalIndex, collection: Any) -> None:
    """Fill ``index`` from the chunk texts ``collection`` stores; a no-op when
    it is ready. Leaves it ready, or stale when a step fails."""
    lock = collection_lock(index.collection_name)
    async with lock:
        if await asyncio.to_thread(index.state) == READY:
            return
        await asyncio.to_thread(index.create, BUILDING)
        await asyncio.to_thread(index.set_state, BUILDING)
    logger.info(f"Lexical backfill of {index.collection_name} started")
    try:
        offset = 0
        while True:
            async with lock:
                page = await collection.get(
                    include=["documents", "metadatas"], limit=_PAGE, offset=offset
                )
                ids = page.get("ids") or []
                rows = rows_from(
                    ids,
                    page.get("documents") or [None] * len(ids),
                    page.get("metadatas") or [None] * len(ids),
                )
                await asyncio.to_thread(index.upsert_chunks, rows)
            if len(ids) < _PAGE:
                break
            offset += _PAGE
        async with lock:
            await _reconcile(index, collection)
            await asyncio.to_thread(index.set_state, READY)
    except Exception:
        await mark_stale(index)
        raise
    logger.info(f"Lexical backfill of {index.collection_name} done")


async def _reconcile(index: LexicalIndex, collection: Any) -> None:
    """Make the index hold exactly the collection's chunk ids; pages read
    while the collection changed may have skipped or kept some."""
    chroma_ids: set[str] = set()
    offset = 0
    while True:
        page = await collection.get(include=[], limit=_PAGE * 10, offset=offset)
        ids = page.get("ids") or []
        chroma_ids.update(ids)
        if len(ids) < _PAGE * 10:
            break
        offset += _PAGE * 10
    stored = await asyncio.to_thread(index.chunk_ids)
    extra = sorted(stored - chroma_ids)
    if extra:
        await asyncio.to_thread(index.delete_chunks, extra)
    missing = sorted(chroma_ids - stored)
    for start in range(0, len(missing), _PAGE):
        got = await collection.get(
            ids=missing[start : start + _PAGE], include=["documents", "metadatas"]
        )
        ids = got.get("ids") or []
        await asyncio.to_thread(
            index.upsert_chunks,
            rows_from(
                ids,
                got.get("documents") or [None] * len(ids),
                got.get("metadatas") or [None] * len(ids),
            ),
        )


# -- collection-level moves -------------------------------------------------


async def drop(collection_name: str) -> None:
    task = _backfills.pop(collection_name, None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.to_thread(LexicalIndex(collection_name).drop)


async def promote(main_name: str, staging_name: str) -> None:
    """Make the staging build's index the dataset's. Without one, the
    dataset's index is dropped: it described the replaced collection."""
    await drop(main_name)
    staging = LexicalIndex(staging_name)
    if staging.exists():
        await asyncio.to_thread(staging.move_to, LexicalIndex(main_name))
