"""Reading a dataset's corpus out of its ChromaDB collection.

Per document: its file name and path, how many chunks it has, and its content
fingerprint (``sha256-nfkc-nows``). The fingerprint is read from the chunk
metadata written at ingest; a collection indexed before that has none, and
the fingerprint is computed from the stored chunk texts by the same rule.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from syft_space.components.vector_stores.chromadb_local.content_fingerprint import (
    CONTENT_SCHEME_KEY,
    CONTENT_SHA256_KEY,
    FINGERPRINT_SCHEME,
    chunks_fingerprint,
)

CORPUS_FINGERPRINT_SCHEME: Final = f"sorted-file-names+{FINGERPRINT_SCHEME}"

_PAGE: Final = 1000
# Values per ``$in`` clause.
_IN_BATCH: Final = 200


@dataclass
class StoredDocument:
    doc_id: str
    file_name: str = ""
    absolute_path: str = ""
    chunks: int = 0
    stored: set[str] = field(default_factory=set)
    unstamped: bool = False
    content_sha256: str = ""
    fingerprint_source: str = ""

    @property
    def stored_sha256(self) -> str | None:
        """The ingest-time fingerprint, when every chunk carries the same one."""
        if self.unstamped or len(self.stored) != 1:
            return None
        return next(iter(self.stored))


def _doc_id(chunk_id: str, meta: dict[str, Any]) -> str:
    return str(meta.get("doc_id") or chunk_id.rsplit("_", 1)[0])


def _collect(
    found: dict[str, StoredDocument], ids: Sequence[str], metadatas: Sequence[Any]
) -> None:
    for i, chunk_id in enumerate(ids):
        meta = (metadatas[i] if i < len(metadatas) else None) or {}
        doc_id = _doc_id(chunk_id, meta)
        doc = found.setdefault(doc_id, StoredDocument(doc_id))
        doc.chunks += 1
        doc.file_name = doc.file_name or str(meta.get("file_name") or "")
        doc.absolute_path = doc.absolute_path or str(meta.get("absolute_path") or "")
        stamped = meta.get(CONTENT_SHA256_KEY)
        if stamped and meta.get(CONTENT_SCHEME_KEY) == FINGERPRINT_SCHEME:
            doc.stored.add(str(stamped))
        else:
            doc.unstamped = True


async def _get_all(collection: Any, where: dict[str, Any] | None, include: list[str]):
    offset = 0
    while True:
        page = await collection.get(
            where=where, limit=_PAGE, offset=offset, include=include
        )
        ids = page.get("ids") or []
        if not ids:
            return
        yield page
        if len(ids) < _PAGE:
            return
        offset += len(ids)


def _batches(values: Sequence[str]) -> Iterable[list[str]]:
    for start in range(0, len(values), _IN_BATCH):
        yield list(values[start : start + _IN_BATCH])


async def _fingerprint(collection: Any, docs: Iterable[StoredDocument]) -> None:
    """Fill ``content_sha256``: stored where present, else from the chunk texts."""
    missing: list[StoredDocument] = []
    for doc in docs:
        stored = doc.stored_sha256
        if stored:
            doc.content_sha256, doc.fingerprint_source = stored, "stored"
        else:
            missing.append(doc)
    by_id = {doc.doc_id: doc for doc in missing}
    for batch in _batches(list(by_id)):
        chunks: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        async for page in _get_all(
            collection, {"doc_id": {"$in": batch}}, ["documents", "metadatas"]
        ):
            ids = page.get("ids") or []
            texts = page.get("documents") or []
            metadatas = page.get("metadatas") or []
            for i, chunk_id in enumerate(ids):
                meta = (metadatas[i] if i < len(metadatas) else None) or {}
                text = (texts[i] if i < len(texts) else "") or ""
                chunks.setdefault(_doc_id(chunk_id, meta), []).append((text, meta))
        for doc_id in batch:
            doc = by_id[doc_id]
            doc.content_sha256 = chunks_fingerprint(chunks.get(doc_id, []))
            doc.fingerprint_source = "computed"


async def corpus_documents(collection: Any) -> list[StoredDocument]:
    """Every document of the collection, fingerprinted."""
    found: dict[str, StoredDocument] = {}
    async for page in _get_all(collection, None, ["metadatas"]):
        _collect(found, page.get("ids") or [], page.get("metadatas") or [])
    await _fingerprint(collection, found.values())
    return sorted(found.values(), key=lambda d: (d.file_name, d.doc_id))


async def matching_documents(
    collection: Any, files: Sequence[str]
) -> list[StoredDocument]:
    """The documents whose file name or absolute path is one of ``files``."""
    found: dict[str, StoredDocument] = {}
    wanted = list(dict.fromkeys(f for f in files if f))
    for batch in _batches(wanted):
        where = {
            "$or": [
                {"file_name": {"$in": batch}},
                {"absolute_path": {"$in": batch}},
            ]
        }
        async for page in _get_all(collection, where, ["metadatas"]):
            _collect(found, page.get("ids") or [], page.get("metadatas") or [])
    await _fingerprint(collection, found.values())
    return list(found.values())


def corpus_fingerprint(docs: Iterable[StoredDocument]) -> str:
    """sha256 of the canonical JSON of the sorted ``[file_name, content_sha256]``
    pairs: the same files with the same texts give the same fingerprint,
    whatever their doc ids, chunking or paths."""
    pairs = sorted([doc.file_name, doc.content_sha256] for doc in docs)
    canonical = json.dumps(pairs, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def fingerprint_sources(docs: Sequence[StoredDocument]) -> str:
    sources = {doc.fingerprint_source for doc in docs}
    if not sources:
        return "none"
    return sources.pop() if len(sources) == 1 else "mixed"
