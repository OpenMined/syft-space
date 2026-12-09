"""Search score truth: both stores report ``1 - cosine_distance / 2``;
``limit`` is a ceiling and the threshold decides how many of those survive."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from syft_space.components.shared.search_types import SearchContext, SearchParameters
from syft_space.components.vector_stores.chromadb_local import (
    chromadb_vector_store as store_module,
)
from syft_space.components.vector_stores.chromadb_local import hybrid
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    ChromaDBLocalVectorStore,
)
from syft_space.components.vector_stores.weaviate_remote import weaviate_vector_store

# ============== Weaviate ==============


def test_weaviate_vector_mode_reads_certainty_not_bm25_score():
    """``near_text`` populates ``certainty``; ``score`` is only set by
    BM25/hybrid, so vector mode must not read it. Hybrid is covered in
    ``test_weaviate_search_modes.py``."""
    src = Path(weaviate_vector_store.__file__).read_text()
    assert "certainty=True" in src
    assert "return result.metadata.certainty or 0.0" in src


# ============== ChromaDB ==============


def _results(distances: list[float]) -> dict:
    ids = [f"c{i}" for i in range(len(distances))]
    return {
        "ids": [ids],
        "distances": [distances],
        "documents": [[f"text {i}" for i in ids]],
        "metadatas": [[{"doc_id": "d"} for _ in ids]],
    }


def _store() -> ChromaDBLocalVectorStore:
    return ChromaDBLocalVectorStore.__new__(ChromaDBLocalVectorStore)


def test_chroma_threshold_drops_the_far_tail():
    # Nearest-first: rows 0,1 pass, the rest miss. Fewer than limit come back.
    results = _results([0.2, 0.4, 1.6, 1.8, 1.9])
    docs, matched = _store()._process_query_results(
        results, "ds", similarity_threshold=0.5, limit=5
    )
    assert [d.document_id for d in docs] == ["c0", "c1"]
    assert matched == {"c0", "c1"}


def test_chroma_score_is_one_minus_half_distance():
    docs, _ = _store()._process_query_results(
        _results([0.0, 1.0]), "ds", similarity_threshold=0.0, limit=5
    )
    assert [d.similarity_score for d in docs] == [1.0, 0.5]


async def test_chroma_search_asks_for_candidates_and_returns_at_most_limit(
    monkeypatch,
):
    # The collection is stubbed; don't require the chromadb package itself.
    monkeypatch.setattr(store_module, "_chromadb_available", lambda: True)
    captured: dict = {}

    class _Collection:
        metadata = {store_module.MODEL_KEY: store_module.EMBEDDING_MODEL}

        async def query(self, **kwargs):
            captured.update(kwargs)
            return _results([0.1] * kwargs["n_results"])

        async def get(self, ids, include):
            return {"ids": [], "documents": []}

    class _Client:
        async def get_collection(self, name):
            return _Collection()

    store = _store()
    store.config = SimpleNamespace(collection_name="docs")
    store._encode = lambda texts: ([[0.0] for _ in texts], [{} for _ in texts])

    async def _client():
        return _Client()

    store.get_client = _client

    ctx = SearchContext(sender="a@b.c", dataset_id=uuid4())
    result = await store.search(
        ctx, "q", SearchParameters(similarity_threshold=0.5, limit=5)
    )

    # The vector branch of hybrid search fetches candidates for the fusion.
    assert captured["n_results"] == hybrid.candidate_count(5)
    assert len(result.documents) == 5
