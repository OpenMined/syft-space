"""Collection-level steps of a re-ingest on the embedded ChromaDB.

A re-ingest builds a staging collection beside the dataset's and then swaps
it in under the dataset's name, so the name every reader knows (search, the
benchmark's direct reads) never changes. ``sync_reembedded`` fills the
staging collection from the stored chunks for sources that keep no copy of
their items.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from syft_space.components import chunking
from syft_space.components.vector_stores.chromadb_local import lexical_sync
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    _ADD_BATCH_SIZE,
    ChromaDBLocalVectorStore,
)
from syft_space.components.vector_stores.chromadb_local.content_fingerprint import (
    CONTENT_SHA256_KEY,
)
from syft_space.components.vector_stores.chromadb_local.lexical_index import (
    ChunkRow,
    LexicalIndex,
)

_PAGE = 1000
_DOCS_PER_BATCH = 32

Progress = Callable[[int, int], Awaitable[None]]


async def open_collection(client: Any, name: str) -> Any | None:
    """The collection named ``name``, or None when there is none."""
    try:
        return await client.get_collection(name=name)
    except Exception:
        return None


async def drop_collection(client: Any, name: str) -> None:
    if await open_collection(client, name) is not None:
        await client.delete_collection(name=name)


async def promote(client: Any, main_name: str, staging_name: str) -> None:
    """Replace the ``main_name`` collection with the staging one.

    Search finds no collection between the drop and the rename, a window of
    two Chroma calls. Without a staging collection the swap already happened
    (a restart between the rename and the commit), so it is not redone; a
    staging lexical index left by that restart still moves. The lexical
    index moves with the collection.
    """
    staging = await open_collection(client, staging_name)
    if staging is None:
        logger.info(f"No staging collection {staging_name}; already swapped in")
        if LexicalIndex(staging_name).exists():
            await lexical_sync.promote(main_name, staging_name)
        return
    await drop_collection(client, main_name)
    await staging.modify(name=main_name)
    await lexical_sync.promote(main_name, staging_name)


async def drop_staging(store: ChromaDBLocalVectorStore) -> None:
    """Drop a staging collection, its lexical index and page images, if any."""
    client = await store.get_client()
    await drop_collection(client, store.collection_name)
    await lexical_sync.drop(store.collection_name)
    shutil.rmtree(
        chunking.PAGE_IMAGES_BASE_DIR / store.collection_name, ignore_errors=True
    )


def move_page_images(staging_name: str, main_name: str) -> None:
    """Make the staging build's page images the dataset's."""
    staging_dir = chunking.PAGE_IMAGES_BASE_DIR / staging_name
    if not staging_dir.exists():
        return
    main_dir = chunking.PAGE_IMAGES_BASE_DIR / main_name
    if main_dir.exists():
        shutil.rmtree(main_dir)
    staging_dir.rename(main_dir)


def embedding_text(document: str, metadata: dict[str, Any]) -> str:
    """The text a stored chunk was embedded from: its headings, then its text,
    the way the chunker contextualises it."""
    headings = metadata.get("headings") or []
    if isinstance(headings, str):
        headings = [headings]
    return "\n".join([*(str(h) for h in headings), document])


async def doc_markers(collection: Any | None) -> dict[str, tuple]:
    """``doc_id`` -> what identifies the stored version of that document.

    The chunk count, the index time and the content hash: a copy carries all
    three, a re-ingest of the item changes at least the index time.
    """
    markers: dict[str, tuple] = {}
    if collection is None:
        return markers
    counts: dict[str, int] = {}
    offset = 0
    while True:
        page = await collection.get(include=["metadatas"], limit=_PAGE, offset=offset)
        ids = page.get("ids") or []
        for metadata in page.get("metadatas") or []:
            metadata = metadata or {}
            doc_id = str(metadata.get("doc_id") or "")
            if not doc_id:
                continue
            counts[doc_id] = counts.get(doc_id, 0) + 1
            markers[doc_id] = (
                metadata.get("syft_indexed_at"),
                metadata.get(CONTENT_SHA256_KEY),
            )
        if len(ids) < _PAGE:
            break
        offset += _PAGE
    return {doc_id: (counts[doc_id], *marker) for doc_id, marker in markers.items()}


async def sync_reembedded(
    main: Any | None,
    staging: Any,
    store: ChromaDBLocalVectorStore,
    progress: Progress | None = None,
) -> None:
    """Make ``staging`` hold every document of ``main``, embedded by ``store``.

    Chunk ids, texts and metadata are copied; only the vectors are new.
    Documents already in staging in the same version are skipped, so a second
    call copies only what changed since the first, and a resumed call does not
    start over. Documents gone from ``main`` are removed from staging.
    """
    source = await doc_markers(main)
    target = await doc_markers(staging)

    gone = [doc_id for doc_id in target if doc_id not in source]
    for start in range(0, len(gone), _DOCS_PER_BATCH):
        await staging.delete(
            where={"doc_id": {"$in": gone[start : start + _DOCS_PER_BATCH]}}
        )
    await lexical_sync.delete_documents(store.lexical_index, gone)

    todo = [doc_id for doc_id, marker in source.items() if target.get(doc_id) != marker]
    total = len(source)
    done = total - len(todo)
    if progress:
        await progress(done, total)

    for start in range(0, len(todo), _DOCS_PER_BATCH):
        batch = todo[start : start + _DOCS_PER_BATCH]
        await _copy_documents(main, staging, store, batch)
        done += len(batch)
        if progress:
            await progress(done, total)


async def _copy_documents(
    main: Any, staging: Any, store: ChromaDBLocalVectorStore, doc_ids: list[str]
) -> None:
    got = await main.get(
        where={"doc_id": {"$in": doc_ids}}, include=["documents", "metadatas"]
    )
    ids: list[str] = got.get("ids") or []
    documents: list[str] = [d or "" for d in got.get("documents") or []]
    metadatas: list[dict[str, Any]] = [m or {} for m in got.get("metadatas") or []]
    if not ids:
        return
    texts = [
        store.model.passage_prefix + embedding_text(document, metadata)
        for document, metadata in zip(documents, metadatas, strict=True)
    ]
    embeddings, sparse = await asyncio.to_thread(store._encode_passages, texts)

    index = store.lexical_index
    async with lexical_sync.collection_lock(store.collection_name):
        lexical = await lexical_sync.prepare(index, staging)
        await staging.delete(where={"doc_id": {"$in": doc_ids}})
        for start in range(0, len(ids), _ADD_BATCH_SIZE):
            end = start + _ADD_BATCH_SIZE
            await staging.add(
                ids=ids[start:end],
                documents=documents[start:end],
                embeddings=embeddings[start:end],
                metadatas=metadatas[start:end],
            )
        if lexical:
            await lexical_sync.write_documents(
                index,
                doc_ids,
                [
                    ChunkRow(
                        chunk_id=chunk_id,
                        doc_id=str(metadata.get("doc_id") or ""),
                        text=document,
                        sparse=sparse[i] if sparse is not None else None,
                    )
                    for i, (chunk_id, document, metadata) in enumerate(
                        zip(ids, documents, metadatas, strict=True)
                    )
                ],
            )
