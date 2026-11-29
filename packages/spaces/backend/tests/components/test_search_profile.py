"""The search profile of an endpoint's dataset and the file check.

Runs against an in-process ChromaDB (no server, no embedding model): chunks
are written with fixed vectors, the way the Space's ingest leaves them.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import chromadb
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from syft_space.components.auth.middleware import AdminKeyMiddleware
from syft_space.components.auth.public import discover_public_routes
from syft_space.components.search_profile.handlers import SearchProfileHandler
from syft_space.components.search_profile.routes import build_search_profile_routes
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    DIMENSION_KEY,
    MODEL_KEY,
    ChromaDBLocalVectorStore,
)
from syft_space.components.vector_stores.chromadb_local.content_fingerprint import (
    CONTENT_SCHEME_KEY,
    CONTENT_SHA256_KEY,
    FINGERPRINT_SCHEME,
    document_fingerprint,
)
from syft_space.config import app_settings

TENANT = SimpleNamespace(id=uuid4())
LIGHTHOUSE = ["The council voted 7 to 2.", "Repairs start in April."]
HARBOUR = ['title: "Harbour"\n---\nThe harbour reopens.', "Boats return."]


class _AsyncCollection:
    """The async surface the profile reads, over a synchronous collection."""

    def __init__(self, collection: Any) -> None:
        self._c = collection
        self.name = collection.name
        self.metadata = collection.metadata
        self.configuration_json = collection.configuration_json

    def get_model(self) -> Any:
        return self._c.get_model()

    async def get(self, **kwargs: Any) -> Any:
        return self._c.get(**kwargs)


class _AsyncClient:
    def __init__(self, client: Any) -> None:
        self._client = client

    async def get_collection(self, name: str) -> _AsyncCollection:
        return _AsyncCollection(self._client.get_collection(name))


class _Repo:
    def __init__(self, item: Any) -> None:
        self.item = item

    async def get_by_slug(self, slug: str, tenant_id: Any) -> Any:
        return self.item if self.item.slug == slug else None

    async def get_by_id(self, id: Any, tenant_id: Any) -> Any:
        return self.item if self.item.id == id else None


def _add(collection: Any, doc_id: str, texts: list[str], meta: dict, stamp: bool):
    sha = document_fingerprint(texts, lifted=False)
    collection.add(
        ids=[f"{doc_id}_{i}" for i in range(len(texts))],
        embeddings=[[1.0, float(i)] for i in range(len(texts))],
        documents=texts,
        metadatas=[
            {
                **meta,
                "doc_id": doc_id,
                "chunk_index": i,
                **(
                    {CONTENT_SHA256_KEY: sha, CONTENT_SCHEME_KEY: FINGERPRINT_SCHEME}
                    if stamp
                    else {}
                ),
            }
            for i in range(len(texts))
        ],
    )


@pytest.fixture
def chroma():
    return chromadb.EphemeralClient()


def _setup(chroma: Any, configuration: dict, *, create: bool = True):
    name = f"t{uuid4().hex}"
    configuration = {"collectionName": name, **configuration}
    store = ChromaDBLocalVectorStore(configuration)
    collection = None
    if create:
        collection = chroma.create_collection(
            store.collection_name,
            configuration={"hnsw": store.config.hnsw_configuration()},
            metadata=(
                {MODEL_KEY: store.model.name, DIMENSION_KEY: store.model.dimension}
                if not store.config.is_legacy
                else None
            ),
            embedding_function=None,
        )

    async def get_client():
        return _AsyncClient(chroma)

    store.get_client = get_client  # type: ignore[method-assign]
    dataset = SimpleNamespace(
        id=uuid4(),
        name="news",
        dtype="local_file",
        configuration=configuration,
        filterable_fields=["file_name"],
        pending_index_settings=None,
    )
    endpoint = SimpleNamespace(slug="news", dataset_id=dataset.id, response_type="raw")
    registry = SimpleNamespace(
        get_dataset_type=lambda dtype: lambda config: SimpleNamespace(
            vector_store=store
        )
    )
    handler = SearchProfileHandler(_Repo(endpoint), _Repo(dataset), registry)  # type: ignore[arg-type]
    return handler, collection


def _legacy_corpus(collection: Any) -> None:
    _add(
        collection,
        "d1",
        LIGHTHOUSE,
        {"file_name": "lighthouse.md", "absolute_path": "/docs/lighthouse.md"},
        stamp=True,
    )
    _add(
        collection,
        "d2",
        HARBOUR,
        {"file_name": "harbour.md", "absolute_path": "/docs/harbour.md"},
        stamp=False,
    )


async def test_a_legacy_dataset_profiles_as_resolved(chroma) -> None:
    handler, collection = _setup(chroma, {"hnswConstructionEf": 200})
    _legacy_corpus(collection)

    profile = await handler.search_profile("news", TENANT)

    assert profile.response_type == "raw"
    assert profile.dataset.type == "local_file"
    assert profile.dataset.vector_store == "chromadb_local"
    index = profile.index
    assert index is not None
    assert index.legacy is True
    assert index.embedding_model == "intfloat/multilingual-e5-large"
    assert index.embedding_dimension == 1024
    assert index.collection_model is None
    assert index.chunking.tokenizer == "sentence-transformers/all-MiniLM-L6-v2"
    assert (index.chunking.chunk_size, index.chunking.chunk_overlap) == (256, 0)
    assert index.hnsw["ef_construction"] == 200
    assert index.hnsw["space"] == "cosine"
    assert "ef_search" not in index.hnsw
    assert profile.search.ef_search == 100
    assert profile.search.top_k_default == 5
    assert profile.search.similarity_threshold_default == 0.5
    assert profile.search.hybrid == {"mode": "off"}
    assert profile.filterable_fields == ["file_name"]


async def test_the_corpus_hashes_file_names_and_texts(chroma) -> None:
    handler, collection = _setup(chroma, {"embeddingModel": "BAAI/bge-m3"})
    _legacy_corpus(collection)

    corpus = (await handler.search_profile("news", TENANT)).corpus

    assert corpus is not None
    assert (corpus.documents, corpus.chunks) == (2, 4)
    assert corpus.content_fingerprints == "mixed"
    pairs = sorted(
        [
            ["harbour.md", document_fingerprint(HARBOUR, lifted=False)],
            ["lighthouse.md", document_fingerprint(LIGHTHOUSE, lifted=False)],
        ]
    )
    expected = hashlib.sha256(
        json.dumps(pairs, separators=(",", ":")).encode()
    ).hexdigest()
    assert corpus.fingerprint == expected


async def test_a_corpus_change_moves_the_fingerprint_not_the_settings(chroma) -> None:
    handler, collection = _setup(chroma, {"embeddingModel": "BAAI/bge-m3"})
    _legacy_corpus(collection)
    before = await handler.search_profile("news", TENANT)
    again = await handler.search_profile("news", TENANT)

    # A re-ingest replaces the document's chunks, stamp included.
    collection.delete(where={"doc_id": "d1"})
    _add(
        collection,
        "d1",
        [LIGHTHOUSE[0], "Repairs start in May."],
        {"file_name": "lighthouse.md"},
        stamp=True,
    )
    after = await handler.search_profile("news", TENANT)

    assert again.fingerprint == before.fingerprint
    assert after.fingerprint != before.fingerprint
    assert after.settings_fingerprint == before.settings_fingerprint
    assert after.corpus.documents == before.corpus.documents


async def test_a_dataset_before_its_first_ingest_has_an_empty_corpus(chroma) -> None:
    handler, _ = _setup(chroma, {"embeddingModel": "BAAI/bge-m3"}, create=False)

    profile = await handler.search_profile("news", TENANT)

    assert profile.corpus is not None
    assert (profile.corpus.documents, profile.corpus.chunks) == (0, 0)
    assert profile.corpus.content_fingerprints == "none"
    assert profile.index.collection_model is None


async def test_the_file_check_reads_stored_and_computes_legacy(chroma) -> None:
    handler, collection = _setup(chroma, {})
    _legacy_corpus(collection)

    reply = await handler.check_files(
        "news", ["lighthouse.md", "/docs/harbour.md", "gone.md"], TENANT
    )

    by_file = {f.file: f for f in reply.files}
    assert reply.scheme == FINGERPRINT_SCHEME
    stored = by_file["lighthouse.md"]
    assert stored.present and stored.chunks == 2
    assert stored.content_sha256 == document_fingerprint(LIGHTHOUSE, lifted=False)
    assert stored.documents[0].fingerprint_source == "stored"
    computed = by_file["/docs/harbour.md"]
    assert computed.present and computed.chunks == 2
    # The header left in chunk 0 is not article text.
    assert computed.content_sha256 == document_fingerprint(
        ["The harbour reopens.", "Boats return."], lifted=True
    )
    assert computed.documents[0].fingerprint_source == "computed"
    gone = by_file["gone.md"]
    assert not gone.present and gone.chunks is None and gone.documents == []


async def test_an_ambiguous_name_lists_every_document(chroma) -> None:
    handler, collection = _setup(chroma, {})
    _add(collection, "a", ["One."], {"file_name": "same.md"}, stamp=True)
    _add(collection, "b", ["Two."], {"file_name": "same.md"}, stamp=True)

    (checked,) = (await handler.check_files("news", ["same.md"], TENANT)).files

    assert checked.present
    assert checked.content_sha256 is None
    assert {d.doc_id for d in checked.documents} == {"a", "b"}


async def test_an_unknown_endpoint_is_404(chroma) -> None:
    handler, _ = _setup(chroma, {})
    with pytest.raises(HTTPException) as caught:
        await handler.search_profile("other", TENANT)
    assert caught.value.status_code == 404


def test_the_routes_need_the_admin_key(monkeypatch, chroma) -> None:
    handler, _ = _setup(chroma, {})
    app = FastAPI()
    app.add_middleware(AdminKeyMiddleware)
    app.include_router(build_search_profile_routes(handler), prefix="/api/v1")
    discover_public_routes(app)
    monkeypatch.setattr(app_settings, "admin_api_key", "secret")
    client = TestClient(app)

    assert client.get("/api/v1/endpoints/news/search-profile").status_code == 401
    assert (
        client.post(
            "/api/v1/endpoints/news/files/check", json={"files": ["a.md"]}
        ).status_code
        == 401
    )
