"""Hybrid search on a Chroma collection: bge-m3's dense vector and its lexical
(sparse) weights, fused by reciprocal rank (Cormack, Clarke and Buettcher,
SIGIR 2009).

Each branch retrieves ``max(4 * limit, 50)`` candidates under the query's
filters:

- **vector**: Chroma's nearest chunks; the similarity threshold applies here,
  and only here: a chunk below it gives the vector branch no rank.
- **sparse**: the chunks whose bge-m3 lexical weights best match the query's
  (``sparse_index``). The index holds no metadata; its ranked ids are read
  back from Chroma with the query's ``where`` in pages, so a candidate the
  filters exclude (or that Chroma no longer holds) is skipped and the next
  one takes its rank.

A chunk scores ``1 / (k + vector rank) + w / (k + sparse rank)`` (a branch
that missed it adds nothing); the top ``limit`` are returned. A result's
``similarity_score`` is that sum over its maximum, ``(1 + w) / (k + 1)``: 1.0
for a chunk first in both branches. It orders results; it is not a cosine
similarity. Each result carries ``vector_similarity`` (``1 - distance / 2``,
null when the vector branch missed it), ``vector_rank``, ``lexical_rank`` and
``lexical_score``.

``k`` = 60 and ``w`` = 1 are the settings the retrieval study measured.

Without a ready index (missing, built for an earlier collection, or stale)
the search runs vector-only and says why in the result's ``hybrid`` metadata.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Final

from loguru import logger

from syft_space.components.chunking import build_image_urls
from syft_space.components.embeddings.sparse import SparseWeights
from syft_space.components.shared.search_types import (
    SearchContext,
    SearchedDocument,
    SearchParameters,
    SearchResult,
)
from syft_space.components.vector_stores.chromadb_local.filters import build_where
from syft_space.components.vector_stores.chromadb_local.sparse_index import (
    READY,
    SparseIndex,
)

if TYPE_CHECKING:
    from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
        ChromaDBLocalVectorStore,
    )

RRF_K: Final = 60
LEXICAL_WEIGHT: Final = 1.0

VECTOR_SIMILARITY: Final = "vector_similarity"
VECTOR_RANK: Final = "vector_rank"
LEXICAL_RANK: Final = "lexical_rank"
LEXICAL_SCORE: Final = "lexical_score"
RESULT_KEYS: Final = (VECTOR_SIMILARITY, VECTOR_RANK, LEXICAL_RANK, LEXICAL_SCORE)

_MIN_CANDIDATES = 50
_MAX_PAGE = 2000
_MAX_PAGES = 20


def candidate_count(limit: int) -> int:
    return max(limit * 4, _MIN_CANDIDATES)


def rrf(
    rankings: Sequence[tuple[Sequence[str], float]], k: int
) -> list[tuple[str, float]]:
    """``(id, fused score)`` best first; ``rankings`` are ``(ids best first,
    weight)``. Ties go to the better best rank, then the id."""
    scores: dict[str, float] = {}
    best: dict[str, int] = {}
    for ids, weight in rankings:
        for rank, item in enumerate(ids, start=1):
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
            best[item] = min(best.get(item, rank), rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], best[kv[0]], kv[0]))


def unavailable_reason(index: SparseIndex, collection_id: str) -> str | None:
    """Why the sparse branch cannot run now; None when it can.
    Synchronous (reads SQLite)."""
    if not index.exists():
        return "no sparse index; re-ingest the dataset"
    if index.describes() != collection_id:
        return "sparse index of an earlier collection; re-ingest the dataset"
    state = index.state()
    if state != READY:
        return f"sparse index {state}; re-ingest the dataset"
    return None


async def sparse_candidates(
    index: SparseIndex,
    collection: Any,
    query_sparse: SparseWeights,
    where: dict[str, Any] | None,
    wanted: int,
) -> list[tuple[str, float, str, dict[str, Any]]]:
    """The top ``wanted`` sparse matches that pass ``where``:
    ``(id, lexical score, text, metadata)``, best first."""
    found: list[tuple[str, float, str, dict[str, Any]]] = []
    offset, page = 0, wanted
    for _ in range(_MAX_PAGES):
        hits = await asyncio.to_thread(index.search, query_sparse, page, offset)
        if not hits:
            break
        got = await collection.get(
            ids=[chunk_id for chunk_id, _ in hits],
            where=where,
            include=["documents", "metadatas"],
        )
        by_id = {
            chunk_id: (document or "", dict(metadata or {}))
            for chunk_id, document, metadata in zip(
                got.get("ids") or [],
                got.get("documents") or [],
                got.get("metadatas") or [],
                strict=False,
            )
        }
        for chunk_id, score in hits:
            if chunk_id in by_id:
                found.append((chunk_id, score, *by_id[chunk_id]))
        if len(found) >= wanted or len(hits) < page:
            break
        offset += page
        page = min(page * 2, _MAX_PAGE)
    return found[:wanted]


async def search(
    store: ChromaDBLocalVectorStore,
    collection: Any,
    ctx: SearchContext,
    params: SearchParameters,
    query_embedding: list,
    query_sparse: SparseWeights,
) -> SearchResult:
    wanted = candidate_count(params.limit)
    where = build_where(params.filters) if params.filters else None

    results = await collection.query(
        query_embeddings=query_embedding,
        n_results=wanted,
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    vector_docs, _ = store._process_query_results(
        results, ctx.dataset_id, params.similarity_threshold, wanted
    )

    index = store.sparse_index
    reason = await asyncio.to_thread(
        unavailable_reason, index, str(getattr(collection, "id", ""))
    )
    if reason is not None:
        logger.warning(
            f"Hybrid search on {store.collection_name} ran vector-only: {reason}"
        )
        documents = vector_docs[: params.limit]
        if documents:
            await store._enrich_with_neighbor_context(
                collection, documents, {d.document_id for d in documents}
            )
        return SearchResult(
            documents=documents,
            metadata={
                "count": len(documents),
                "hybrid": {"mode": "sparse", "applied": False, "reason": reason},
            },
        )

    lexical = await sparse_candidates(index, collection, query_sparse, where, wanted)

    fused = rrf(
        [
            ([d.document_id for d in vector_docs], 1.0),
            ([chunk_id for chunk_id, *_ in lexical], LEXICAL_WEIGHT),
        ],
        RRF_K,
    )[: params.limit]
    top = (1.0 + LEXICAL_WEIGHT) / (RRF_K + 1)

    vector_by_id = {d.document_id: (rank, d) for rank, d in enumerate(vector_docs, 1)}
    lexical_by_id = {
        chunk_id: (rank, score, text, metadata)
        for rank, (chunk_id, score, text, metadata) in enumerate(lexical, 1)
    }
    documents: list[SearchedDocument] = []
    for chunk_id, score in fused:
        vector_hit = vector_by_id.get(chunk_id)
        lexical_hit = lexical_by_id.get(chunk_id)
        if vector_hit is not None:
            content, metadata = vector_hit[1].content, dict(vector_hit[1].metadata)
        else:
            assert lexical_hit is not None
            content, metadata = lexical_hit[2], lexical_hit[3]
            metadata["image_urls"] = build_image_urls(
                ctx.dataset_id,
                metadata.get("doc_id", ""),
                metadata.get("picture_ids") or [],
            )
        metadata[VECTOR_SIMILARITY] = (
            vector_hit[1].similarity_score if vector_hit else None
        )
        metadata[VECTOR_RANK] = vector_hit[0] if vector_hit else None
        metadata[LEXICAL_RANK] = lexical_hit[0] if lexical_hit else None
        metadata[LEXICAL_SCORE] = lexical_hit[1] if lexical_hit else None
        documents.append(
            SearchedDocument(
                document_id=chunk_id,
                content=content,
                metadata=metadata,
                similarity_score=min(1.0, max(0.0, score / top)),
            )
        )

    if documents:
        await store._enrich_with_neighbor_context(
            collection, documents, {d.document_id for d in documents}
        )
    return SearchResult(
        documents=documents,
        metadata={
            "count": len(documents),
            "hybrid": {
                "mode": "sparse",
                "applied": True,
                "rrf_k": RRF_K,
                "weights": {"vector": 1.0, "lexical": LEXICAL_WEIGHT},
            },
        },
    )
