"""Hybrid search on ChromaDB-backed datasets: the word index (SQLite FTS5 and
bge-m3 sparse weights), its upkeep, and reciprocal rank fusion.

Runs on an in-process Chroma with fixed 2-d vectors; no model is loaded.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import chromadb
import pytest

from syft_space.components.shared.filter_types import (
    FilterCondition,
    FilterOperator,
)
from syft_space.components.shared.search_types import SearchContext, SearchParameters
from syft_space.components.vector_stores.chromadb_local import (
    chromadb_vector_store as store_module,
)
from syft_space.components.vector_stores.chromadb_local import (
    hybrid,
    lexical_sync,
    reindex,
)
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    MODEL_KEY,
    ChromaDBLocalVectorStore,
)
from syft_space.components.vector_stores.chromadb_local.lexical_index import (
    READY,
    STALE,
    ChunkRow,
    LexicalIndex,
    fts5_available,
    match_expression,
)

E5 = "intfloat/multilingual-e5-large"
BGE_M3 = "BAAI/bge-m3"

# doc_id -> (text, section, vector)
CORPUS = {
    "a": ("The harbour reopens after repairs.", "news", [0.0, 1.0]),
    "b": ("Ships return to the harbor.", "news", [1.0, 0.0]),
    "c": ("Sesión del parlamento sobre el puerto.", "politics", [-1.0, 0.0]),
    "d": ("Council budget vote.", "politics", [0.6, 0.8]),
}
VECTORS = {text: vector for text, _, vector in CORPUS.values()}
QUERY_VECTOR = [1.0, 0.0]


# ============== in-process Chroma, async surface ==============


class AsyncCollection:
    def __init__(self, collection: Any) -> None:
        self._c = collection
        self.name = collection.name
        self.metadata = collection.metadata
        self.configuration_json: dict = {}

    def get_model(self) -> Any:
        raise RuntimeError("dimension check is not under test here")

    async def get(self, **kwargs: Any) -> Any:
        return self._c.get(**kwargs)

    async def query(self, **kwargs: Any) -> Any:
        kwargs["n_results"] = min(kwargs["n_results"], max(self._c.count(), 1))
        return self._c.query(**kwargs)

    async def add(self, **kwargs: Any) -> None:
        self._c.add(**kwargs)

    async def delete(self, **kwargs: Any) -> None:
        self._c.delete(**kwargs)

    async def count(self) -> int:
        return self._c.count()

    async def modify(self, name: str | None = None, **kwargs: Any) -> None:
        if name is not None:
            self._c.modify(name=name)
            self.name = name


class AsyncClient:
    def __init__(self, client: Any) -> None:
        self._client = client

    async def get_collection(self, name: str) -> AsyncCollection:
        return AsyncCollection(self._client.get_collection(name))

    async def delete_collection(self, name: str) -> None:
        self._client.delete_collection(name)


def _text_of(prefixed: str) -> str:
    return prefixed.split(": ", 1)[1] if ": " in prefixed else prefixed


def _vector(prefixed: str) -> list[float]:
    return VECTORS.get(_text_of(prefixed), QUERY_VECTOR)


@pytest.fixture
def chroma():
    return chromadb.EphemeralClient()


def _store(chroma: Any, **config: Any) -> tuple[ChromaDBLocalVectorStore, Any]:
    store = ChromaDBLocalVectorStore(
        {"collectionName": f"t{uuid4().hex}", "embeddingModel": E5, **config}
    )
    store._generate_embeddings = lambda texts: [_vector(t) for t in texts]  # type: ignore[method-assign]

    async def get_client():
        return AsyncClient(chroma)

    store.get_client = get_client  # type: ignore[method-assign]
    raw = chroma.create_collection(
        store.collection_name,
        metadata={MODEL_KEY: store.model.name},
        embedding_function=None,
    )
    return store, AsyncCollection(raw)


def _chunk(doc_id: str, text: str) -> dict[str, Any]:
    return {
        "doc_id": doc_id,
        "embedding_text": text,
        "text": text,
        "file_name": f"{doc_id}.md",
        "file_type": ".md",
        "file_size": 1,
        "page_numbers": [],
        "headings": [],
        "picture_ids": [],
    }


async def _ingest(store: ChromaDBLocalVectorStore, collection: Any, *doc_ids: str):
    for doc_id in doc_ids or tuple(CORPUS):
        text, section, _ = CORPUS[doc_id]
        await store._store_chunks(
            collection, [_chunk(doc_id, text)], {"section": section}
        )


async def _search(store, query: str, **params: Any):
    ctx = SearchContext(sender="u@example.org", dataset_id=uuid4())
    return await store.search(ctx, query, SearchParameters(**params))


@pytest.fixture(autouse=True)
def chroma_available(monkeypatch):
    monkeypatch.setattr(store_module, "_chromadb_available", lambda: True)


# ============== the index file ==============


def test_this_python_has_fts5():
    assert fts5_available()


def test_query_words_are_quoted_so_fts_syntax_stays_inert():
    assert match_expression('harbour AND "x" NEAR(y)') == (
        '"harbour" OR "and" OR "x" OR "near" OR "y"'
    )
    assert match_expression("¿?") is None


def test_bm25_ignores_case_and_accents():
    index = LexicalIndex("words")
    index.create(READY)
    index.replace_documents(
        ["c"],
        [ChunkRow("c_0", "c", "Sesión del Parlamento"), ChunkRow("c_1", "c", "x")],
    )
    assert [c for c, _ in index.search_bm25("sesion parlamento", 10)] == ["c_0"]


def test_replacing_a_document_drops_its_old_chunks_and_weights():
    index = LexicalIndex("words")
    index.create(READY)
    index.replace_documents(
        ["a"],
        [
            ChunkRow("a_0", "a", "old harbour", {1: 0.5}),
            ChunkRow("a_1", "a", "old pier", {2: 0.5}),
        ],
    )
    index.replace_documents(["a"], [ChunkRow("a_0", "a", "new harbour", {1: 0.7})])
    assert index.chunk_ids() == {"a_0"}
    assert index.search_bm25("pier", 10) == []
    assert index.search_sparse({2: 1.0}, 10) == []
    assert index.search_sparse({1: 2.0}, 10) == [("a_0", pytest.approx(1.4))]
    index.delete_documents(["a"])
    assert index.stats().chunks == 0


def test_sparse_score_is_the_dot_product_over_shared_tokens():
    index = LexicalIndex("words")
    index.create(READY)
    index.replace_documents(
        ["a", "b"],
        [
            ChunkRow("a_0", "a", "x", {1: 0.5, 2: 0.25}),
            ChunkRow("b_0", "b", "y", {2: 1.0, 3: 1.0}),
        ],
    )
    hits = index.search_sparse({1: 1.0, 2: 0.5}, 10)
    assert hits == [("a_0", pytest.approx(0.625)), ("b_0", pytest.approx(0.5))]


# ============== fusion ==============


def test_rrf_sums_weighted_reciprocal_ranks():
    fused = dict(hybrid.rrf([(["x", "y"], 1.0), (["y", "z"], 2.0)], k=10))
    assert fused == {
        "x": pytest.approx(1 / 11),
        "y": pytest.approx(1 / 12 + 2 / 11),
        "z": pytest.approx(2 / 12),
    }
    assert [i for i, _ in hybrid.rrf([(["x", "y"], 1.0), (["y", "z"], 2.0)], 10)] == [
        "y",
        "z",
        "x",
    ]


def test_rrf_breaks_ties_by_best_rank_then_id():
    assert [i for i, _ in hybrid.rrf([(["b", "a"], 1.0), (["a", "b"], 1.0)], 60)] == [
        "a",
        "b",
    ]


def test_candidates_are_four_times_the_limit_at_least_fifty():
    assert hybrid.candidate_count(5) == 50
    assert hybrid.candidate_count(20) == 80


# ============== ingest and backfill ==============


async def test_ingest_writes_the_word_index_beside_the_chunks(chroma):
    store, collection = _store(chroma)
    await _ingest(store, collection)
    stats = store.lexical_index.stats()
    assert (stats.state, stats.chunks, stats.sparse_chunks) == (READY, 4, 0)

    await store._store_chunks(collection, [_chunk("a", "Brand new text.")])
    assert store.lexical_index.search_bm25("harbour", 10) == []
    assert [c for c, _ in store.lexical_index.search_bm25("brand", 10)] == ["a_0"]


async def test_an_index_created_after_chunks_exist_is_stale(chroma):
    store, collection = _store(chroma)
    await _ingest(store, collection, "a")
    store.lexical_index.drop()
    await _ingest(store, collection, "b")
    assert store.lexical_index.state() == STALE


async def test_backfill_fills_from_stored_chunks_and_reconciles(chroma):
    store, collection = _store(chroma)
    await _ingest(store, collection)
    index = store.lexical_index
    index.drop()
    index.create(STALE)
    index.replace_documents(["gone"], [ChunkRow("gone_0", "gone", "orphan")])

    await lexical_sync.backfill(index, collection)

    assert index.state() == READY
    assert index.chunk_ids() == {"a_0", "b_0", "c_0", "d_0"}
    assert [c for c, _ in index.search_bm25("council", 10)] == ["d_0"]


async def test_deleting_the_dataset_drops_its_word_index(chroma):
    store, collection = _store(chroma)
    await _ingest(store, collection, "a")
    assert store.lexical_index.exists()
    await store.delete(None)  # type: ignore[arg-type]
    assert not store.lexical_index.exists()


# ============== search ==============


async def test_word_match_brings_back_a_chunk_below_the_threshold(chroma):
    store, collection = _store(chroma, hybridMode="bm25")
    await _ingest(store, collection)

    result = await _search(store, "harbour repairs", limit=5, similarity_threshold=0.5)

    ids = [d.document_id for d in result.documents]
    # Vector: b (1.0), d (0.8); a (0.5) and c (0.0) fall at the threshold.
    # Words: only a has "harbour". a and b both rank first once: a by id.
    assert ids == ["a_0", "b_0", "d_0"]
    a, b, d = result.documents
    assert a.metadata["vector_similarity"] is None
    assert (a.metadata["lexical_rank"], a.metadata["vector_rank"]) == (1, None)
    assert a.similarity_score == pytest.approx(0.5)
    assert b.metadata["vector_similarity"] == pytest.approx(1.0)
    assert d.similarity_score == pytest.approx((1 / 62) / (2 / 61))
    assert result.metadata["hybrid"]["applied"] is True


async def test_first_in_both_branches_scores_one(chroma):
    store, collection = _store(chroma, hybridMode="bm25")
    await _ingest(store, collection)
    result = await _search(store, "ships", limit=1, similarity_threshold=0.0)
    assert [d.document_id for d in result.documents] == ["b_0"]
    assert result.documents[0].similarity_score == pytest.approx(1.0)


async def test_filters_apply_to_the_word_match_too(chroma):
    store, collection = _store(chroma, hybridMode="bm25")
    await _ingest(store, collection)
    politics = FilterCondition(
        field="section", op=FilterOperator.EQUAL, value="politics"
    )

    result = await _search(
        store, "harbour puerto", limit=5, similarity_threshold=0.5, filters=politics
    )

    assert [d.document_id for d in result.documents] == ["c_0", "d_0"]
    assert all(d.metadata["section"] == "politics" for d in result.documents)


async def test_lexical_weight_zero_is_vector_order(chroma):
    store, collection = _store(chroma, hybridMode="bm25", hybridLexicalWeight=0)
    await _ingest(store, collection)
    result = await _search(store, "harbour", limit=2, similarity_threshold=0.5)
    assert [d.document_id for d in result.documents] == ["b_0", "d_0"]


async def test_without_an_index_search_runs_vector_only_and_builds_it(chroma):
    store, collection = _store(chroma, hybridMode="bm25")
    await _ingest(store, collection)
    store.lexical_index.drop()

    result = await _search(store, "harbour", limit=5, similarity_threshold=0.5)

    assert [d.document_id for d in result.documents] == ["b_0", "d_0"]
    assert result.metadata["hybrid"]["applied"] is False
    await asyncio.gather(lexical_sync._backfills[store.collection_name])
    assert store.lexical_index.state() == READY

    result = await _search(store, "harbour", limit=5, similarity_threshold=0.5)
    assert result.metadata["hybrid"]["applied"] is True
    assert "a_0" in [d.document_id for d in result.documents]


async def test_hybrid_off_reads_no_word_index(chroma):
    store, collection = _store(chroma)
    await _ingest(store, collection)
    store.lexical_index.drop()
    result = await _search(store, "harbour", limit=5, similarity_threshold=0.5)
    assert "hybrid" not in result.metadata
    assert not store.lexical_index.exists()


# ============== sparse (bge-m3) ==============


def _token(word: str) -> int:
    return sum(ord(ch) for ch in word.lower())


class FakeM3:
    """Dense vectors from the corpus table; each word weighs 1.0."""

    def encode(self, texts, *, sparse=False):
        vectors = [_vector(t) for t in texts]
        weights = [{_token(w): 1.0 for w in t.replace(".", " ").split()} for t in texts]
        return vectors, (weights if sparse else None)


async def test_sparse_weights_are_stored_at_ingest_and_ranked(chroma, monkeypatch):
    monkeypatch.setattr(store_module, "get_embedder", lambda spec: FakeM3())
    store, collection = _store(chroma, embeddingModel=BGE_M3, hybridMode="sparse")
    await _ingest(store, collection)
    stats = store.lexical_index.stats()
    assert stats.sparse_chunks == stats.chunks == 4

    result = await _search(store, "harbor", limit=5, similarity_threshold=0.5)

    assert result.metadata["hybrid"]["applied"] is True
    first = result.documents[0]
    assert first.document_id == "b_0"
    assert first.metadata["lexical_rank"] == 1
    assert first.metadata["lexical_score"] == pytest.approx(1.0)


async def test_sparse_without_weights_runs_vector_only(chroma, monkeypatch):
    monkeypatch.setattr(store_module, "get_embedder", lambda spec: FakeM3())
    store, collection = _store(chroma, embeddingModel=BGE_M3, hybridMode="sparse")
    await _ingest(store, collection)
    index = store.lexical_index
    index.drop()
    await lexical_sync.backfill(index, collection)

    result = await _search(store, "harbor", limit=5, similarity_threshold=0.5)

    assert result.metadata["hybrid"]["applied"] is False
    assert "re-ingest" in result.metadata["hybrid"]["reason"]


async def test_sparse_needs_bge_m3():
    with pytest.raises(ValueError, match="bge-m3"):
        await ChromaDBLocalVectorStore.validate_configuration(
            {"collectionName": "x", "embeddingModel": E5, "hybridMode": "sparse"}
        )
    await ChromaDBLocalVectorStore.validate_configuration(
        {"collectionName": "x", "embeddingModel": BGE_M3, "hybridMode": "sparse"}
    )
    with pytest.raises(ValueError, match="rrfK"):
        await ChromaDBLocalVectorStore.validate_configuration(
            {"collectionName": "x", "hybridMode": "bm25", "rrfK": 0}
        )
    with pytest.raises(ValueError, match="hybridMode"):
        await ChromaDBLocalVectorStore.validate_configuration(
            {"collectionName": "x", "hybridMode": "fuzzy"}
        )


# ============== re-ingest ==============


async def test_reembed_writes_the_staging_index_and_the_swap_moves_it(chroma):
    main, main_collection = _store(chroma)
    await _ingest(main, main_collection)
    staging = ChromaDBLocalVectorStore(
        {
            "collectionName": main.config.collection_name + "_reingest",
            "embeddingModel": E5,
        }
    )
    staging._generate_embeddings = main._generate_embeddings  # type: ignore[method-assign]
    staging_collection = AsyncCollection(
        chroma.create_collection(
            staging.collection_name,
            metadata={MODEL_KEY: E5},
            embedding_function=None,
        )
    )

    await reindex.sync_reembedded(main_collection, staging_collection, staging)
    assert staging.lexical_index.chunk_ids() == {"a_0", "b_0", "c_0", "d_0"}

    await reindex.promote(
        AsyncClient(chroma), main.collection_name, staging.collection_name
    )

    assert not staging.lexical_index.exists()
    assert main.lexical_index.state() == READY
    assert main.lexical_index.chunk_ids() == {"a_0", "b_0", "c_0", "d_0"}


async def test_dropping_a_staging_build_drops_its_index(chroma):
    store, collection = _store(chroma)
    await _ingest(store, collection, "a")
    await reindex.drop_staging(store)
    assert not store.lexical_index.exists()


async def test_a_swap_without_a_staging_index_drops_the_old_one(chroma):
    main, main_collection = _store(chroma)
    await _ingest(main, main_collection, "a")
    chroma.create_collection(main.collection_name + "_staging", embedding_function=None)
    await reindex.promote(
        AsyncClient(chroma), main.collection_name, main.collection_name + "_staging"
    )
    assert not main.lexical_index.exists()
