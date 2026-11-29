"""Editing the settings of a ChromaDB-backed dataset after creation.

Index settings (model, chunking, HNSW build) are saved as pending: the stored
configuration keeps what the collection was built with until a re-ingest.
Search settings (HNSW ef_search) apply to the next query.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from syft_space.components.dataset_types import register_builtin_types
from syft_space.components.dataset_types.local_file_chromadb import (
    LocalFileChromaDBDatasetType,
)
from syft_space.components.dataset_types.registry import DATASET_TYPE_REGISTRY
from syft_space.components.dataset_types.remote_weaviate import (
    RemoteWeaviateDatasetType,
)
from syft_space.components.datasets.entities import Dataset
from syft_space.components.datasets.handlers import DatasetHandler
from syft_space.components.datasets.provisioner_state_repository import (
    ProvisionerStateRepository,
)
from syft_space.components.datasets.repository import DatasetRepository
from syft_space.components.datasets.schemas import (
    DatasetListItem,
    IndexState,
    UpdateDatasetRequest,
)
from syft_space.components.datasets.selection_repository import (
    DatasetSelectionRepository,
)
from syft_space.components.shared.search_types import SearchContext
from syft_space.components.vector_stores.chromadb_local import (
    chromadb_vector_store as store_module,
)
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    DIMENSION_KEY,
    MODEL_KEY,
    ChromaDBLocalVectorStore,
)
from syft_space.components.vector_stores.chromadb_local.schemas import (
    ChromaDBLocalVectorStoreConfiguration,
)

E5_LARGE = "intfloat/multilingual-e5-large"
E5_SMALL = "intfloat/multilingual-e5-small"
MINILM = "sentence-transformers/all-MiniLM-L6-v2"

INDEX_KEYS = ["embeddingModel", "chunkSize", "chunkOverlap"] + [
    "hnswConstructionEf",
    "hnswMaxNeighbors",
]
APPLIED = {
    "collectionName": "docs",
    "embeddingModel": E5_LARGE,
    "chunkSize": 256,
    "chunkOverlap": 0,
}


@pytest.fixture(scope="module", autouse=True)
def builtin_types():
    if not DATASET_TYPE_REGISTRY.is_dataset_type_registered("local_file"):
        register_builtin_types(DATASET_TYPE_REGISTRY)
    return DATASET_TYPE_REGISTRY


@pytest.fixture
async def dataset_repository(main_db) -> DatasetRepository:
    return DatasetRepository(main_db)


@pytest.fixture
async def handler(main_db, endpoint_repository, dataset_repository):
    return DatasetHandler(
        DATASET_TYPE_REGISTRY,
        dataset_repository,
        ProvisionerStateRepository(main_db),
        endpoint_repository=endpoint_repository,
        selection_repository=DatasetSelectionRepository(main_db),
    )


async def _stored(repository, tenant, configuration: dict[str, Any]) -> None:
    await repository.create(
        Dataset(
            tenant_id=tenant.id,
            name="docs",
            dtype="local_file",
            configuration=dict(configuration),
        )
    )


async def _edit(handler, tenant, configuration: dict[str, Any]):
    return await handler.update_dataset(
        "docs", UpdateDatasetRequest(configuration=configuration), tenant
    )


# ============== schema groups ==============


class TestGroups:
    def test_index_settings_are_the_editable_index_section(self):
        properties = LocalFileChromaDBDatasetType.configuration_schema()["properties"]
        assert LocalFileChromaDBDatasetType.index_fields() == INDEX_KEYS
        for key in INDEX_KEYS:
            assert properties[key]["editable"] is True
            assert properties[key]["section"] == "index"

    def test_ef_search_is_an_editable_search_setting(self):
        prop = LocalFileChromaDBDatasetType.configuration_schema()["properties"][
            "hnswSearchEf"
        ]
        assert prop["section"] == "search"
        assert prop["editable"] is True
        assert prop["axis"] == "vector_store"

    def test_a_type_without_an_index_section_has_no_index_fields(self):
        assert RemoteWeaviateDatasetType.index_fields() == []

    @pytest.mark.parametrize("value", [0, 10001])
    def test_ef_search_out_of_range_is_refused(self, value):
        with pytest.raises(ValueError):
            ChromaDBLocalVectorStoreConfiguration.model_validate(
                {"collectionName": "docs", "hnswSearchEf": value}
            )


# ============== index edits wait for a re-ingest ==============


class TestIndexEdit:
    async def test_an_index_edit_is_pending_and_the_applied_settings_stay(
        self, handler, dataset_repository, tenant
    ):
        await _stored(dataset_repository, tenant, APPLIED)

        response = await _edit(handler, tenant, {"chunkSize": 128})

        assert response.index_state is IndexState.REINGEST_REQUIRED
        assert response.pending_index_settings == {
            "embeddingModel": E5_LARGE,
            "chunkSize": 128,
            "chunkOverlap": 0,
            "hnswConstructionEf": None,
            "hnswMaxNeighbors": None,
        }
        row = await dataset_repository.get_by_name("docs", tenant.id)
        assert row.configuration == APPLIED
        assert row.pending_index_settings == response.pending_index_settings

    async def test_a_model_change_with_the_chunk_cleared_pins_the_new_default(
        self, handler, dataset_repository, tenant
    ):
        await _stored(dataset_repository, tenant, APPLIED)

        response = await _edit(
            handler, tenant, {"embeddingModel": MINILM, "chunkSize": None}
        )

        assert response.pending_index_settings["embeddingModel"] == MINILM
        assert response.pending_index_settings["chunkSize"] == 254

    async def test_a_second_edit_builds_on_the_pending_settings(
        self, handler, dataset_repository, tenant
    ):
        await _stored(dataset_repository, tenant, APPLIED)
        await _edit(handler, tenant, {"chunkSize": 128})

        response = await _edit(handler, tenant, {"chunkOverlap": 32})

        assert response.pending_index_settings["chunkSize"] == 128
        assert response.pending_index_settings["chunkOverlap"] == 32

    async def test_editing_back_to_the_applied_settings_clears_pending(
        self, handler, dataset_repository, tenant
    ):
        await _stored(dataset_repository, tenant, APPLIED)
        await _edit(handler, tenant, {"chunkSize": 128, "hnswMaxNeighbors": 32})

        response = await _edit(
            handler, tenant, {"chunkSize": 256, "hnswMaxNeighbors": None}
        )

        assert response.index_state is IndexState.CURRENT
        assert response.pending_index_settings is None
        row = await dataset_repository.get_by_name("docs", tenant.id)
        assert row.pending_index_settings is None
        assert row.configuration == APPLIED

    @pytest.mark.parametrize(
        "edit",
        [
            {"embeddingModel": "acme/embedder"},
            {"embeddingModel": MINILM},
            {"chunkOverlap": 200},
        ],
    )
    async def test_invalid_index_settings_are_refused_and_nothing_is_saved(
        self, handler, dataset_repository, tenant, edit
    ):
        await _stored(dataset_repository, tenant, APPLIED)

        with pytest.raises(HTTPException) as exc:
            await _edit(handler, tenant, edit)

        assert exc.value.status_code == 422
        row = await dataset_repository.get_by_name("docs", tenant.id)
        assert row.configuration == APPLIED
        assert row.pending_index_settings is None

    async def test_a_legacy_dataset_keeps_resolving_as_legacy(
        self, handler, dataset_repository, tenant
    ):
        legacy = {"collectionName": "docs"}
        await _stored(dataset_repository, tenant, legacy)

        response = await _edit(handler, tenant, {"hnswMaxNeighbors": 32})

        assert response.pending_index_settings == {
            "embeddingModel": None,
            "chunkSize": None,
            "chunkOverlap": None,
            "hnswConstructionEf": None,
            "hnswMaxNeighbors": 32,
        }
        row = await dataset_repository.get_by_name("docs", tenant.id)
        assert row.configuration == legacy

    async def test_the_list_shows_the_state_too(self, dataset_repository, tenant):
        dataset = Dataset(
            tenant_id=tenant.id,
            name="docs",
            dtype="local_file",
            configuration=dict(APPLIED),
            pending_index_settings={"chunkSize": 128},
        )
        dataset.endpoints = []
        item = DatasetListItem.from_dataset(dataset)
        assert item.index_state is IndexState.REINGEST_REQUIRED
        assert item.pending_index_settings == {"chunkSize": 128}


# ============== search settings apply at once ==============


class TestSearchEdit:
    async def test_ef_search_is_stored_in_the_configuration(
        self, handler, dataset_repository, tenant
    ):
        await _stored(dataset_repository, tenant, APPLIED)

        response = await _edit(handler, tenant, {"hnswSearchEf": 200})

        assert response.index_state is IndexState.CURRENT
        row = await dataset_repository.get_by_name("docs", tenant.id)
        assert row.configuration == {**APPLIED, "hnswSearchEf": 200}

    async def test_a_search_edit_leaves_pending_index_settings_alone(
        self, handler, dataset_repository, tenant
    ):
        await _stored(dataset_repository, tenant, APPLIED)
        pending = (
            await _edit(handler, tenant, {"chunkSize": 128})
        ).pending_index_settings

        response = await _edit(handler, tenant, {"hnswSearchEf": 200})

        assert response.pending_index_settings == pending
        row = await dataset_repository.get_by_name("docs", tenant.id)
        assert row.configuration == {**APPLIED, "hnswSearchEf": 200}


# ============== ef_search reaches the collection ==============


class _Collection:
    def __init__(self, ef_search: int | None, *, fail: bool = False) -> None:
        self.name = "Collection_docs"
        self.metadata = {MODEL_KEY: E5_LARGE, DIMENSION_KEY: 1024}
        self.configuration_json = (
            {"hnsw": {"space": "cosine", "ef_search": ef_search}}
            if ef_search is not None
            else {}
        )
        self.modified: list[dict[str, Any]] = []
        self.fail = fail
        self.queried = False

    def get_model(self):
        return SimpleNamespace(dimension=1024)

    async def modify(self, configuration):
        if self.fail:
            raise RuntimeError("chroma said no")
        self.modified.append(configuration)

    async def query(self, **kwargs):
        self.queried = True
        return {"ids": [[]], "distances": [[]], "documents": [[]], "metadatas": [[]]}


def _store(monkeypatch, collection: _Collection, **fields: Any):
    monkeypatch.setattr(store_module, "_chromadb_available", lambda: True)
    store = ChromaDBLocalVectorStore({**APPLIED, **fields})
    store._generate_embeddings = lambda texts: [[0.0] for _ in texts]
    client = SimpleNamespace(get_collection=AsyncMock(return_value=collection))
    store.get_client = AsyncMock(return_value=client)
    return store


def _ctx() -> SearchContext:
    return SearchContext(
        sender="a@b.c", dataset_id="00000000-0000-0000-0000-000000000001"
    )


class TestEfSearch:
    async def test_a_changed_ef_search_is_set_before_the_query(self, monkeypatch):
        collection = _Collection(100)
        store = _store(monkeypatch, collection, hnswSearchEf=250)

        result = await store.search(_ctx(), "q")

        assert collection.modified == [{"hnsw": {"ef_search": 250}}]
        assert collection.queried
        assert "error" not in result.metadata

    async def test_an_unchanged_ef_search_is_not_rewritten(self, monkeypatch):
        collection = _Collection(250)
        await _store(monkeypatch, collection, hnswSearchEf=250).search(_ctx(), "q")
        assert collection.modified == []

    async def test_clearing_ef_search_restores_chromas_default(self, monkeypatch):
        collection = _Collection(250)
        await _store(monkeypatch, collection).search(_ctx(), "q")
        assert collection.modified == [{"hnsw": {"ef_search": 100}}]

    async def test_an_unreadable_configuration_is_left_alone(self, monkeypatch):
        collection = _Collection(None)
        await _store(monkeypatch, collection, hnswSearchEf=250).search(_ctx(), "q")
        assert collection.modified == []

    async def test_a_failed_update_does_not_stop_the_search(self, monkeypatch):
        collection = _Collection(100, fail=True)

        result = await _store(monkeypatch, collection, hnswSearchEf=250).search(
            _ctx(), "q"
        )

        assert collection.queried
        assert "error" not in result.metadata

    def test_a_new_collection_is_created_with_it(self):
        config = ChromaDBLocalVectorStoreConfiguration.model_validate(
            {"collectionName": "docs", "hnswSearchEf": 250}
        )
        assert config.hnsw_configuration() == {"space": "cosine", "ef_search": 250}
