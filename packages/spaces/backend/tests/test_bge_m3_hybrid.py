"""bge-m3 + sparse hybrid search in the ChromaDB store, with a stand-in model
and an in-memory collection: nothing is downloaded, no Chroma server runs.
The sparse index is a real SQLite file in the test's folder (conftest)."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import torch

from syft_space.components.embeddings import sparse as sparse_module
from syft_space.components.embeddings.sparse import lexical_score, token_weights
from syft_space.components.shared.ingest_types import IngestContext, IngestRequest
from syft_space.components.shared.search_types import SearchContext, SearchParameters
from syft_space.components.vector_stores.chromadb_local import (
    chromadb_vector_store as store_module,
)
from syft_space.components.vector_stores.chromadb_local import hybrid
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    EMBEDDING_MODEL,
    MODEL_KEY,
    ChromaDBLocalVectorStore,
    EmbeddingModelMismatch,
    check_collection_model,
)
from syft_space.components.vector_stores.chromadb_local.sparse_index import (
    READY,
    STALE,
    ChunkWeights,
    SparseIndex,
)

# ============== lexical weights ==============

CLS, PAD, EOS = 0, 1, 2
# One text: <s> 7 9 7 </s> <pad>; the hidden state's first dim is the weight.
_IDS = torch.tensor([[CLS, 7, 9, 7, EOS, PAD]])
_MASK = torch.tensor([[1, 1, 1, 1, 1, 0]])
_HIDDEN = torch.tensor(
    [[[5.0, 0.0], [0.5, 1.0], [-2.0, 1.0], [0.8, 0.0], [3.0, 0.0], [9.0, 0.0]]]
)


def _head() -> torch.nn.Linear:
    head = torch.nn.Linear(2, 1)
    with torch.no_grad():
        head.weight.copy_(torch.tensor([[1.0, 0.0]]))
        head.bias.zero_()
    return head


def test_weights_are_relu_max_over_positions_without_special_tokens():
    weights = token_weights(_head(), _HIDDEN, _IDS, _MASK, {CLS, PAD, EOS})
    # Token 7 at 0.5 and 0.8 keeps 0.8; token 9 is negative, dropped.
    assert weights == [{7: pytest.approx(0.8)}]


def test_lexical_score_sums_products_of_shared_tokens():
    assert lexical_score({1: 0.5, 2: 2.0}, {2: 0.25, 3: 9.0}) == pytest.approx(0.5)


class _Tokenizer:
    cls_token_id, pad_token_id, eos_token_id, unk_token_id = CLS, PAD, EOS, 3

    def __call__(self, texts, **kwargs):
        return {"input_ids": _IDS, "attention_mask": _MASK}


class _Model:
    config = SimpleNamespace(hidden_size=2)

    def eval(self):
        return self

    def __call__(self, input_ids, attention_mask):
        return SimpleNamespace(last_hidden_state=_HIDDEN)


def test_the_embedder_gives_the_cls_vector_and_weights_from_one_pass(monkeypatch):
    loaded: list[tuple[str, int]] = []
    monkeypatch.setattr(
        store_module,
        "_load_hf",
        lambda loader, name, **kw: (
            _Tokenizer() if "Tokenizer" in loader.__name__ else _Model()
        ),
    )

    def load_head(name, hidden_size):
        loaded.append((name, hidden_size))
        return _head()

    monkeypatch.setattr(sparse_module, "load_head", load_head)

    vectors, weights = store_module._BgeM3Embedder()(["x"])

    # [CLS] state (5, 0), L2-normalised; no prefix, no mean pooling.
    assert vectors == [[1.0, 0.0]]
    assert weights == [{7: pytest.approx(0.8)}]
    assert loaded == [(EMBEDDING_MODEL, 2)]


def test_the_model_is_bge_m3_and_chunks_are_256_of_its_tokens():
    from syft_space.components.chunking import chunker

    assert EMBEDDING_MODEL == "BAAI/bge-m3"
    assert chunker._PROSE_TOKENIZER_MODEL == EMBEDDING_MODEL
    assert chunker._PROSE_TOKENIZER_MAX_TOKENS == 256


# ============== the sparse index ==============


def test_a_new_index_is_ready_on_an_empty_collection_stale_otherwise():
    empty = SparseIndex("Collection_empty")
    empty.open_for("id-1", collection_empty=True)
    assert empty.state() == READY
    assert empty.describes() == "id-1"

    held = SparseIndex("Collection_held")
    held.open_for("id-2", collection_empty=False)
    assert held.state() == STALE


def test_an_index_of_an_earlier_collection_is_replaced():
    index = SparseIndex("Collection_x")
    index.open_for("old", collection_empty=True)
    index.replace_document("d", [ChunkWeights("d_0", "d", {5: 1.0})])

    index.open_for("new", collection_empty=True)

    assert index.describes() == "new"
    assert index.chunk_count() == 0


def test_a_document_is_replaced_and_search_ranks_by_shared_weights():
    index = SparseIndex("Collection_x")
    index.open_for("id", collection_empty=True)
    index.replace_document(
        "a", [ChunkWeights("a_0", "a", {1: 1.0}), ChunkWeights("a_1", "a", {2: 3.0})]
    )
    index.replace_document("b", [ChunkWeights("b_0", "b", {1: 0.5, 2: 0.5})])
    # A new version of "a" with one chunk drops the old two.
    index.replace_document("a", [ChunkWeights("a_0", "a", {2: 1.0})])

    assert index.chunk_count() == 2
    # A tie goes to the chunk written first.
    assert index.search({1: 1.0, 2: 1.0}, limit=10) == [
        ("b_0", pytest.approx(1.0)),
        ("a_0", pytest.approx(1.0)),
    ]
    assert index.search({2: 2.0}, limit=10) == [
        ("a_0", pytest.approx(2.0)),
        ("b_0", pytest.approx(1.0)),
    ]
    assert index.search({9: 1.0}, limit=10) == []


def test_drop_removes_the_file():
    index = SparseIndex("Collection_x")
    index.open_for("id", collection_empty=True)
    index.drop()
    assert not index.exists()
    assert index.state() is None


# ============== fusion ==============


def test_rrf_sums_reciprocal_ranks_and_breaks_ties_by_best_rank():
    fused = hybrid.rrf([(["a", "b", "c"], 1.0), (["c", "d"], 1.0)], k=60)
    ids = [item for item, _ in fused]
    # c is in both lists; a is first in one; b and d tie at rank 2: by id.
    assert ids == ["c", "a", "b", "d"]
    assert dict(fused)["c"] == pytest.approx(1 / 63 + 1 / 61)


# ============== the collection's model ==============


@pytest.mark.parametrize(
    "metadata",
    [None, {}, {MODEL_KEY: "intfloat/multilingual-e5-large"}],
)
def test_a_collection_of_another_model_is_refused(metadata):
    collection = SimpleNamespace(name="Collection_x", metadata=metadata)
    with pytest.raises(EmbeddingModelMismatch, match="re-ingest the dataset"):
        check_collection_model(collection)


def test_a_bge_m3_collection_is_accepted():
    check_collection_model(SimpleNamespace(metadata={MODEL_KEY: EMBEDDING_MODEL}))


# ============== store: ingest and hybrid search ==============

# Text -> (vector, lexical weights). The query is close to "apple" in vector
# space and shares a rare token only with "zebra".
_ENCODINGS: dict[str, tuple[list[float], dict[int, float]]] = {
    "apple pie": ([1.0, 0.0], {10: 1.0}),
    "apple tart": ([0.9, math.sqrt(1 - 0.81)], {11: 1.0}),
    "zebra crossing": ([0.0, 1.0], {42: 2.0}),
    "query": ([1.0, 0.0], {42: 1.0}),
}


def _encode(texts: list[str]):
    return [_ENCODINGS[t][0] for t in texts], [_ENCODINGS[t][1] for t in texts]


class _Collection:
    """Enough of a Chroma collection: cosine distance over stored vectors."""

    def __init__(self, metadata: dict[str, Any] | None = None) -> None:
        self.id = uuid4()
        self.name = "Collection_c"
        self.metadata = {MODEL_KEY: EMBEDDING_MODEL} if metadata is None else metadata
        self.rows: dict[str, tuple[str, list[float], dict[str, Any]]] = {}
        self.get_where: list[Any] = []

    async def count(self) -> int:
        return len(self.rows)

    async def delete(self, where):
        for chunk_id in [
            i for i, (_, _, m) in self.rows.items() if m["doc_id"] == where["doc_id"]
        ]:
            del self.rows[chunk_id]

    async def add(self, ids, documents, embeddings, metadatas):
        for i, d, e, m in zip(ids, documents, embeddings, metadatas, strict=True):
            self.rows[i] = (d, e, dict(m))

    async def query(self, query_embeddings, n_results, where, include):
        q = query_embeddings[0]
        ranked = sorted(
            self.rows.items(),
            key=lambda kv: -sum(a * b for a, b in zip(q, kv[1][1], strict=True)),
        )[:n_results]
        return {
            "ids": [[i for i, _ in ranked]],
            "documents": [[r[0] for _, r in ranked]],
            "metadatas": [[dict(r[2]) for _, r in ranked]],
            "distances": [
                [
                    1 - sum(a * b for a, b in zip(q, r[1], strict=True))
                    for _, r in ranked
                ]
            ],
        }

    async def get(self, ids, include, where=None):
        self.get_where.append(where)
        held = [i for i in ids if i in self.rows]
        return {
            "ids": held,
            "documents": [self.rows[i][0] for i in held],
            "metadatas": [dict(self.rows[i][2]) for i in held],
        }


def _store(collection: _Collection) -> ChromaDBLocalVectorStore:
    store = ChromaDBLocalVectorStore.__new__(ChromaDBLocalVectorStore)
    store.config = ChromaDBLocalVectorStore.CONFIG_MODEL(collectionName="c")
    store._encode = _encode

    class _Client:
        async def get_collection(self, name):
            return collection

        async def get_or_create_collection(self, name, configuration, metadata):
            return collection

    async def get_client():
        return _Client()

    store.get_client = get_client
    return store


def _chunk(doc_id: str, text: str) -> dict[str, Any]:
    return {
        "doc_id": doc_id,
        "text": text,
        "embedding_text": text,
        "file_name": f"{doc_id}.md",
        "file_type": ".md",
        "file_size": 1,
        "page_numbers": [],
        "headings": [],
        "picture_ids": [],
    }


async def _ingest_all(store: ChromaDBLocalVectorStore, collection: _Collection):
    for doc_id, text in (
        ("a", "apple pie"),
        ("t", "apple tart"),
        ("z", "zebra crossing"),
    ):
        await store._store_chunks(collection, [_chunk(doc_id, text)])


@pytest.fixture
def _chroma(monkeypatch):
    monkeypatch.setattr(store_module, "_chromadb_available", lambda: True)


async def test_hybrid_search_brings_in_the_word_match_the_vector_misses(_chroma):
    collection = _Collection()
    store = _store(collection)
    await _ingest_all(store, collection)
    assert store.sparse_index.state() == READY
    assert store.sparse_index.chunk_count() == 3

    result = await store.search(
        SearchContext(sender="a@b.c", dataset_id=uuid4()),
        "query",
        SearchParameters(similarity_threshold=0.6, limit=2),
    )

    # Vector: apple pie (1.0), apple tart (0.95); zebra (0.5) is under the
    # threshold. Sparse: only zebra shares token 42. Fused: pie first
    # (vector rank 1), zebra second (sparse rank 1) ahead of tart (rank 2).
    assert [d.document_id for d in result.documents] == ["a_0", "z_0"]
    pie, zebra = result.documents
    assert pie.similarity_score == pytest.approx((1 / 61) / (2 / 61))
    assert pie.metadata["vector_rank"] == 1
    assert pie.metadata["lexical_rank"] is None
    assert zebra.metadata["vector_similarity"] is None
    assert zebra.metadata["lexical_rank"] == 1
    assert zebra.metadata["lexical_score"] == pytest.approx(2.0)
    assert zebra.content == "zebra crossing"
    assert result.metadata["hybrid"]["applied"] is True


async def test_a_chunk_chroma_no_longer_holds_is_skipped(_chroma):
    collection = _Collection()
    store = _store(collection)
    await _ingest_all(store, collection)
    del collection.rows["z_0"]

    result = await store.search(
        SearchContext(sender="a@b.c", dataset_id=uuid4()),
        "query",
        SearchParameters(similarity_threshold=0.6, limit=3),
    )

    assert [d.document_id for d in result.documents] == ["a_0", "t_0"]


async def test_without_a_ready_index_the_search_runs_vector_only(_chroma):
    collection = _Collection()
    store = _store(collection)
    await _ingest_all(store, collection)
    store.sparse_index.mark_stale()

    result = await store.search(
        SearchContext(sender="a@b.c", dataset_id=uuid4()),
        "query",
        SearchParameters(similarity_threshold=0.6, limit=3),
    )

    assert [d.document_id for d in result.documents] == ["a_0", "t_0"]
    assert result.metadata["hybrid"]["applied"] is False
    assert "stale" in result.metadata["hybrid"]["reason"]


async def test_reingesting_every_item_makes_a_stale_index_ready(_chroma):
    collection = _Collection()
    store = _store(collection)
    await _ingest_all(store, collection)
    # A write that failed: zebra's weights are missing.
    store.sparse_index.replace_document("z", [])
    store.sparse_index.mark_stale()

    await store._store_chunks(collection, [_chunk("a", "apple pie")])
    assert store.sparse_index.state() == STALE
    await _ingest_all(store, collection)

    assert store.sparse_index.state() == READY


async def test_an_index_opened_on_a_filled_collection_is_stale(_chroma):
    collection = _Collection()
    collection.rows["old_0"] = ("old", [1.0, 0.0], {"doc_id": "old"})
    store = _store(collection)

    await store._store_chunks(collection, [_chunk("a", "apple pie")])

    # "old" has no weights: the index holds 1 chunk of 2.
    assert store.sparse_index.state() == STALE


async def test_ingest_refuses_a_collection_of_another_model(_chroma):
    collection = _Collection(metadata={})
    store = _store(collection)
    ctx = IngestContext(sender="a@b.c", dataset_id=uuid4())

    with pytest.raises(EmbeddingModelMismatch):
        await store.ingest(ctx, IngestRequest(files=[]))


async def test_search_refuses_a_collection_of_another_model(_chroma):
    collection = _Collection(metadata=None)
    collection.metadata = None
    store = _store(collection)

    result = await store.search(
        SearchContext(sender="a@b.c", dataset_id=uuid4()), "query"
    )

    assert result.documents == []
    assert "multilingual-e5-large" in result.metadata["error"]


async def test_deleting_the_dataset_drops_its_sparse_index(_chroma, tmp_path):
    collection = _Collection()
    store = _store(collection)
    await _ingest_all(store, collection)
    store._document_chunker = SimpleNamespace(purge_page_images=lambda name: None)

    class _Client:
        async def delete_collection(self, name):
            return None

    async def get_client():
        return _Client()

    store.get_client = get_client
    await store.delete(IngestContext(sender="a@b.c", dataset_id=uuid4()))

    assert not store.sparse_index.exists()
