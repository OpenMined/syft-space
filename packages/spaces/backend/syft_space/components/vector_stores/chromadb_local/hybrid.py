"""Hybrid search on a Chroma collection: vector and word match, fused by
reciprocal rank (Cormack, Clarke and Buettcher, SIGIR 2009).

Each branch retrieves ``max(4 * limit, 50)`` candidates under the query's
filters:

- **vector**: Chroma's nearest chunks; the similarity threshold applies here,
  and only here: a chunk below it gives the vector branch no rank.
- **word match**: ``bm25`` over the collection's FTS5 index, or ``sparse``
  (bge-m3's lexical weights). The index holds no metadata; its ranked ids are
  read back from Chroma with the query's ``where`` in pages, so a candidate
  the filters exclude (or that Chroma no longer holds) is skipped and the
  next one takes its rank.

A chunk scores ``1 / (k + vector rank) + w / (k + lexical rank)`` (a branch
that missed it adds nothing); the top ``limit`` are returned. A result's
``similarity_score`` is that sum over its maximum, ``(1 + w) / (k + 1)``: 1.0
for a chunk first in both branches. It orders results; it is not a cosine
similarity. Each result carries ``vector_similarity`` (``1 - distance / 2``,
null when the vector branch missed it), ``vector_rank``, ``lexical_rank`` and
``lexical_score``.

Without a ready index (being built, or sparse weights missing) the search
runs vector-only and says why in the result's ``hybrid`` metadata.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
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
from syft_space.components.vector_stores.chromadb_local import lexical_sync
from syft_space.components.vector_stores.chromadb_local.filters import build_where
from syft_space.components.vector_stores.chromadb_local.lexical_index import (
    READY,
    LexicalIndex,
)

if TYPE_CHECKING:
    from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
        ChromaDBLocalVectorStore,
    )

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


@dataclass(frozen=True)
class Availability:
    ready: bool
    reason: str | None = None
    # bm25 a backfill can make ready; sparse weights need a re-ingest.
    backfill: bool = False


def availability(
    mode: str, model_has_sparse: bool, index: LexicalIndex
) -> Availability:
    """Whether the word-match branch can run now. Synchronous (reads SQLite)."""
    if mode == "sparse" and not model_has_sparse:
        return Availability(
            False, "sparse needs a bge-m3 index; re-ingest with bge-m3 first"
        )
    stats = index.stats()
    if stats.state is None:
        return Availability(False, "word index not built yet", backfill=True)
    if stats.state != READY:
        return Availability(False, f"word index {stats.state}", backfill=True)
    if mode == "sparse" and stats.sparse_chunks < stats.chunks:
        return Availability(
            False,
            f"sparse weights cover {stats.sparse_chunks} of {stats.chunks} "
            "chunks; re-ingest to compute them",
        )
    return Availability(True)


def start_backfill(store: ChromaDBLocalVectorStore) -> bool:
    async def open_collection() -> Any:
        client = await store.get_client()
        return await client.get_collection(name=store.collection_name)

    return lexical_sync.start_backfill(store.collection_name, open_collection)


async def lexical_candidates(
    index: LexicalIndex,
    collection: Any,
    mode: str,
    query: str,
    query_sparse: SparseWeights | None,
    where: dict[str, Any] | None,
    wanted: int,
) -> list[tuple[str, float, str, dict[str, Any]]]:
    """The top ``wanted`` word matches that pass ``where``:
    ``(id, lexical score, text, metadata)``, best first."""
    found: list[tuple[str, float, str, dict[str, Any]]] = []
    offset, page = 0, wanted
    for _ in range(_MAX_PAGES):
        if mode == "sparse":
            hits = await asyncio.to_thread(
                index.search_sparse, query_sparse or {}, page, offset
            )
        else:
            hits = await asyncio.to_thread(index.search_bm25, query, page, offset)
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
    query: str,
    params: SearchParameters,
    query_embedding: list,
    query_sparse: SparseWeights | None,
) -> SearchResult:
    config = store.config
    mode = config.hybrid_mode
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

    index = store.lexical_index
    available = await asyncio.to_thread(availability, mode, store.model.sparse, index)
    if not available.ready:
        building = available.backfill and start_backfill(store)
        logger.warning(
            f"Hybrid search ({mode}) on {store.collection_name} ran vector-only: "
            f"{available.reason}"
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
                "hybrid": {
                    "mode": mode,
                    "applied": False,
                    "reason": available.reason,
                    "building": bool(building),
                },
            },
        )

    lexical = await lexical_candidates(
        index, collection, mode, query, query_sparse, where, wanted
    )

    k, weight = config.effective_rrf_k, config.lexical_weight
    fused = rrf(
        [
            ([d.document_id for d in vector_docs], 1.0),
            ([chunk_id for chunk_id, *_ in lexical], weight),
        ],
        k,
    )[: params.limit]
    top = (1.0 + weight) / (k + 1)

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
            "hybrid": {"mode": mode, "applied": True, **config.hybrid_profile()},
        },
    )


def index_status(store: ChromaDBLocalVectorStore) -> dict[str, Any]:
    """The word index as hybrid search sees it. Synchronous (reads SQLite).

    ``bm25``: ``ready``, ``building`` (a backfill runs), ``missing`` (none
    yet: the next hybrid search or the build route starts one) or ``stale``.
    ``sparse``: whether the model has lexical weights and how many chunks
    hold them; ``ready`` when all do.
    """
    stats = store.lexical_index.stats()
    if lexical_sync.backfill_running(store.collection_name):
        state = "building"
    elif stats.state is None:
        state = "missing"
    elif stats.state == READY:
        state = "ready"
    elif stats.state == "building":
        # Left by a backfill that did not finish (a restart): rebuilt on use.
        state = "stale"
    else:
        state = stats.state
    return {
        "mode": store.config.hybrid_mode,
        "bm25": state,
        "chunks": stats.chunks,
        "sparse_supported": store.model.sparse,
        "sparse_chunks": stats.sparse_chunks,
        "sparse_ready": (
            store.model.sparse
            and state == "ready"
            and stats.sparse_chunks == stats.chunks
            and stats.chunks > 0
        ),
    }
