"""The word index routes, the build started when hybrid search is switched on,
and hybrid settings in the search profile."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from syft_space.components.datasets.events import (
    AxisChange,
    DatasetConfigurationChanged,
)
from syft_space.components.hybrid_index.handlers import (
    HybridIndexHandler,
    HybridIndexWarmer,
)
from syft_space.components.hybrid_index.routes import build_hybrid_index_routes
from syft_space.components.search_profile import (
    chroma_profile as chroma_profile_module,
)
from syft_space.components.search_profile.handlers import SearchProfileHandler
from syft_space.components.tenants.dependency import get_tenant_dependency
from syft_space.components.vector_stores.chromadb_local import lexical_sync
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    ChromaDBLocalVectorStore,
)
from syft_space.components.vector_stores.chromadb_local.lexical_index import (
    READY,
    LexicalIndex,
)

TENANT = SimpleNamespace(id=uuid4())


class _Collection:
    def __init__(self, rows: dict[str, str]) -> None:
        self.rows = rows

    async def get(self, include=None, limit=None, offset=0, ids=None, where=None):
        items = [(i, t) for i, t in self.rows.items() if ids is None or i in ids]
        items = items[offset or 0 :][: limit or None]
        return {
            "ids": [i for i, _ in items],
            "documents": [t for _, t in items],
            "metadatas": [{"doc_id": i.split("_")[0]} for i, _ in items],
        }


def _dataset(configuration: dict[str, Any], dtype: str = "local_file") -> Any:
    return SimpleNamespace(
        id=uuid4(),
        name="news",
        dtype=dtype,
        configuration={"collectionName": "news", **configuration},
        filterable_fields=None,
        pending_index_settings=None,
    )


def _stores(rows: dict[str, str]):
    collection = _Collection(rows)

    class _Client:
        async def get_collection(self, name):
            return collection

    def make(config: dict[str, Any]) -> ChromaDBLocalVectorStore:
        store = ChromaDBLocalVectorStore(config)

        async def get_client():
            return _Client()

        store.get_client = get_client  # type: ignore[method-assign]
        return store

    return make


class _Repo:
    def __init__(self, item: Any) -> None:
        self.item = item

    async def get_by_name(self, name, tenant_id):
        return self.item if self.item.name == name else None

    async def get_by_slug(self, slug, tenant_id):
        return self.item if self.item.slug == slug else None

    async def get_by_id(self, id, tenant_id):
        return self.item if self.item.id == id else None


def _registry(make, name: str = "chromadb_local") -> Any:
    def dataset_type(configuration):
        store = make(configuration)
        if name != "chromadb_local":
            store.name = lambda: name  # type: ignore[method-assign]
        return SimpleNamespace(vector_store=store)

    return SimpleNamespace(get_dataset_type=lambda dtype: dataset_type)


async def _settle(collection_name: str) -> None:
    task = lexical_sync._backfills.get(collection_name)
    if task is not None:
        await asyncio.gather(task)


async def test_status_then_build_fills_the_index():
    make = _stores({"a_0": "The harbour reopens.", "b_0": "Council vote."})
    dataset = _dataset({"hybridMode": "bm25"})
    handler = HybridIndexHandler(_Repo(dataset), _registry(make))  # type: ignore[arg-type]

    status = await handler.status("news", TENANT)
    assert (status.mode, status.bm25, status.chunks) == ("bm25", "missing", 0)
    assert status.sparse_supported is False

    await handler.build("news", TENANT)
    await _settle("Collection_news")
    status = await handler.status("news", TENANT)
    assert (status.bm25, status.chunks, status.sparse_ready) == ("ready", 2, False)


def test_routes_answer_status_404_and_400(monkeypatch):
    make = _stores({})
    app = FastAPI()
    app.dependency_overrides[get_tenant_dependency] = lambda: TENANT
    app.include_router(
        build_hybrid_index_routes(
            HybridIndexHandler(_Repo(_dataset({})), _registry(make))  # type: ignore[arg-type]
        ),
        prefix="/api/v1",
    )
    client = TestClient(app)
    body = client.get("/api/v1/datasets/news/word-index").json()
    assert body["mode"] == "off" and body["bm25"] == "missing"
    assert client.get("/api/v1/datasets/other/word-index").status_code == 404

    weaviate = FastAPI()
    weaviate.dependency_overrides[get_tenant_dependency] = lambda: TENANT
    weaviate.include_router(
        build_hybrid_index_routes(
            HybridIndexHandler(
                _Repo(_dataset({})),  # type: ignore[arg-type]
                _registry(make, name="weaviate_remote"),
            )
        ),
        prefix="/api/v1",
    )
    assert (
        TestClient(weaviate).post("/api/v1/datasets/news/word-index/build").status_code
        == 400
    )


async def test_switching_hybrid_on_starts_the_build():
    make = _stores({"a_0": "The harbour reopens."})

    class _Store(ChromaDBLocalVectorStore):
        def __new__(cls, config):
            return make(config)

    old = {"collectionName": "news"}
    event = DatasetConfigurationChanged(
        dataset=_dataset({}),
        source=AxisChange({}, {}),
        vector_store=AxisChange(old, {**old, "hybridMode": "bm25"}),
        vector_store_cls=_Store,
    )
    await HybridIndexWarmer().on_configuration_changed(event)
    await _settle("Collection_news")
    assert LexicalIndex("Collection_news").state() == READY


async def test_switching_only_rrf_k_starts_nothing():
    old = {"collectionName": "news", "hybridMode": "bm25"}
    event = DatasetConfigurationChanged(
        dataset=_dataset({}),
        source=AxisChange({}, {}),
        vector_store=AxisChange(old, {**old, "rrfK": 10}),
        vector_store_cls=ChromaDBLocalVectorStore,
    )
    await HybridIndexWarmer().on_configuration_changed(event)
    assert "Collection_news" not in lexical_sync._backfills


# ============== search profile ==============


async def _profile(monkeypatch, configuration: dict[str, Any]):
    make = _stores({})
    dataset = _dataset(configuration)
    endpoint = SimpleNamespace(slug="news", dataset_id=dataset.id, response_type="raw")

    async def chroma_profile(store):
        from syft_space.components.search_profile.schemas import (
            ChunkingProfile,
            CorpusProfile,
            IndexProfile,
        )

        return (
            IndexProfile(
                embedding_model=store.model.name,
                embedding_dimension=store.model.dimension,
                legacy=False,
                chunking=ChunkingProfile(tokenizer="t", chunk_size=1, chunk_overlap=0),
            ),
            CorpusProfile(
                documents=0,
                chunks=0,
                fingerprint="f",
                fingerprint_scheme="s",
                content_fingerprints="none",
            ),
            None,
        )

    monkeypatch.setattr(chroma_profile_module, "chroma_profile", chroma_profile)
    handler = SearchProfileHandler(
        _Repo(endpoint),  # type: ignore[arg-type]
        _Repo(dataset),  # type: ignore[arg-type]
        _registry(make),  # type: ignore[arg-type]
    )
    return await handler.search_profile("news", TENANT)


async def test_profile_reports_hybrid_and_fingerprints_it(monkeypatch):
    off = await _profile(monkeypatch, {})
    bm25 = await _profile(monkeypatch, {"hybridMode": "bm25"})
    k10 = await _profile(monkeypatch, {"hybridMode": "bm25", "rrfK": 10})
    off_k10 = await _profile(monkeypatch, {"rrfK": 10})

    assert off.search.hybrid == {"mode": "off"}
    assert bm25.search.hybrid == {
        "mode": "bm25",
        "rrf_k": 60,
        "weights": {"vector": 1.0, "lexical": 1.0},
    }
    assert k10.search.hybrid["rrf_k"] == 10
    assert bm25.hybrid_index["bm25"] == "missing"
    fingerprints = {p.settings_fingerprint for p in (off, bm25, k10)}
    assert len(fingerprints) == 3
    assert off_k10.search.hybrid == off.search.hybrid


@pytest.fixture(autouse=True)
def _no_leftover_backfills():
    yield
    lexical_sync._backfills.clear()
