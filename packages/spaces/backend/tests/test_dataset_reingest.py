"""Re-ingesting a ChromaDB-backed dataset.

The new index is built in a staging collection and swapped in under the
dataset's collection name; search keeps the old one until then. Local files
are rebuilt through the ingestion jobs; feed-like sources have their stored
chunks re-embedded. Chroma and the embedder are faked: nothing is downloaded.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from syft_space.components.dataset_types import register_builtin_types
from syft_space.components.dataset_types.registry import DATASET_TYPE_REGISTRY
from syft_space.components.datasets.entities import Dataset
from syft_space.components.datasets.handlers import DatasetHandler
from syft_space.components.datasets.provisioner_state_repository import (
    ProvisionerStateRepository,
)
from syft_space.components.datasets.reingest_state import ReingestState
from syft_space.components.datasets.repository import DatasetRepository
from syft_space.components.datasets.routes import build_dataset_routes
from syft_space.components.datasets.schemas import (
    DatasetResponse,
    IndexState,
    UpdateDatasetRequest,
)
from syft_space.components.datasets.selection_repository import (
    DatasetSelectionRepository,
)
from syft_space.components.embeddings.registry import LEGACY_EMBEDDING_MODEL
from syft_space.components.ingestion.entities import IngestionJobStatus
from syft_space.components.ingestion.factory import DatasetTypeFactory
from syft_space.components.ingestion.handlers import IngestionHandler
from syft_space.components.ingestion.index_locks import IndexLocks
from syft_space.components.ingestion.reingest import Reingester, ReingestRefused
from syft_space.components.ingestion.repository import IngestionJobRepository
from syft_space.components.tenants.dependency import get_tenant_dependency
from syft_space.components.vector_stores.chromadb_local import reindex
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    MODEL_KEY,
    ChromaDBLocalVectorStore,
)

E5_LARGE = "intfloat/multilingual-e5-large"
E5_SMALL = "intfloat/multilingual-e5-small"
MAIN = "Collection_docs"
STAGING = "Collection_docs_reingest"
APPLIED = {
    "collectionName": "docs",
    "embeddingModel": E5_LARGE,
    "chunkSize": 256,
    "chunkOverlap": 0,
}
INDEX_KEYS = (
    "embeddingModel",
    "chunkSize",
    "chunkOverlap",
    "hnswConstructionEf",
    "hnswMaxNeighbors",
)


def _pending(**changes: Any) -> dict[str, Any]:
    pending = {key: APPLIED.get(key) for key in INDEX_KEYS}
    pending.update(changes)
    return pending


# ============== fake Chroma ==============


def _matches(metadata: dict, where: dict | None) -> bool:
    if not where:
        return True
    wanted = where["doc_id"]
    if isinstance(wanted, dict):
        return metadata.get("doc_id") in wanted["$in"]
    return metadata.get("doc_id") == wanted


class FakeCollection:
    def __init__(self, client: FakeClient, name: str, metadata: dict | None) -> None:
        self.client = client
        self.name = name
        self.metadata = metadata or {}
        self.rows: dict[str, dict[str, Any]] = {}

    def get_model(self):
        raise RuntimeError("no model before the first write")

    async def get(self, include=None, limit=None, offset=0, where=None, ids=None):
        rows = [
            (chunk_id, row)
            for chunk_id, row in self.rows.items()
            if _matches(row["metadata"], where)
        ]
        rows = rows[offset or 0 :]
        if limit is not None:
            rows = rows[:limit]
        return {
            "ids": [chunk_id for chunk_id, _ in rows],
            "documents": [row["document"] for _, row in rows],
            "metadatas": [dict(row["metadata"]) for _, row in rows],
        }

    async def add(self, ids, documents, embeddings, metadatas):
        for chunk_id, document, embedding, metadata in zip(
            ids, documents, embeddings, metadatas, strict=True
        ):
            self.rows[chunk_id] = {
                "document": document,
                "embedding": embedding,
                "metadata": dict(metadata),
            }

    async def delete(self, where=None):
        for chunk_id in [
            c for c, row in self.rows.items() if _matches(row["metadata"], where)
        ]:
            del self.rows[chunk_id]

    async def modify(self, name=None, metadata=None, configuration=None):
        if name is not None:
            del self.client.collections[self.name]
            self.name = name
            self.client.collections[name] = self


class FakeClient:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    async def get_collection(self, name):
        if name not in self.collections:
            raise ValueError(f"Collection {name} does not exist")
        return self.collections[name]

    async def get_or_create_collection(self, name, configuration=None, metadata=None):
        if name not in self.collections:
            self.collections[name] = FakeCollection(self, name, metadata)
        return self.collections[name]

    async def delete_collection(self, name):
        if name not in self.collections:
            raise ValueError(f"Collection {name} does not exist")
        del self.collections[name]

    def seed(self, name: str, model: str, docs: dict[str, list[str]], **meta) -> None:
        collection = FakeCollection(self, name, {MODEL_KEY: model})
        for doc_id, texts in docs.items():
            for i, text in enumerate(texts):
                collection.rows[f"{doc_id}_{i}"] = {
                    "document": text,
                    "embedding": [0.0],
                    "metadata": {
                        "doc_id": doc_id,
                        "chunk_index": i,
                        "headings": ["Title"],
                        "syft_indexed_at": "2026-11-01T00:00:00+00:00",
                        **meta,
                    },
                }
        self.collections[name] = collection


@pytest.fixture
def chroma(monkeypatch, tmp_path) -> FakeClient:
    client = FakeClient()

    async def get_client(self):
        return client

    embedded: list[tuple[str, str]] = []

    def generate(self, texts):
        embedded.extend((self.model.name, t) for t in texts)
        return [[float(len(t))] for t in texts]

    monkeypatch.setattr(ChromaDBLocalVectorStore, "get_client", get_client)
    monkeypatch.setattr(ChromaDBLocalVectorStore, "_generate_embeddings", generate)
    monkeypatch.setattr(reindex.chunking, "PAGE_IMAGES_BASE_DIR", tmp_path / "images")
    client.embedded = embedded  # type: ignore[attr-defined]
    return client


# ============== fixtures ==============


@pytest.fixture(scope="module", autouse=True)
def builtin_types():
    if not DATASET_TYPE_REGISTRY.is_dataset_type_registered("local_file"):
        register_builtin_types(DATASET_TYPE_REGISTRY)
    return DATASET_TYPE_REGISTRY


@pytest.fixture
def datasets(main_db) -> DatasetRepository:
    return DatasetRepository(main_db)


@pytest.fixture
def jobs(main_db) -> IngestionJobRepository:
    return IngestionJobRepository(main_db)


@pytest.fixture
def scanner():
    scanner = MagicMock()
    scanner.pause = AsyncMock(return_value=True)
    scanner.start = AsyncMock(return_value=1)
    return scanner


@pytest.fixture
def reingester(datasets, jobs, scanner) -> Reingester:
    return Reingester(
        datasets,
        jobs,
        DatasetTypeFactory(DATASET_TYPE_REGISTRY),
        scanner,
        MagicMock(),
        IndexLocks(),
    )


async def _dataset(
    datasets: DatasetRepository,
    tenant,
    *,
    dtype: str = "local_file",
    configuration: dict | None = None,
    pending: dict | None = None,
) -> Dataset:
    configuration = dict(APPLIED if configuration is None else configuration)
    if dtype == "rss":
        configuration["feedUrls"] = "https://example.org/feed.xml"
    return await datasets.create(
        Dataset(
            tenant_id=tenant.id,
            name="docs",
            dtype=dtype,
            configuration=configuration,
            pending_index_settings=pending,
        )
    )


async def _job(jobs, dataset, external_id: str, status: IngestionJobStatus):
    job = await jobs.upsert_by_external_id(
        tenant_id=dataset.tenant_id,
        dataset_id=dataset.id,
        external_id=external_id,
        fingerprint="fp",
    )
    if status is IngestionJobStatus.DELETED:
        await jobs.mark_deleted_by_external_id(dataset.id, external_id)
    elif status is not IngestionJobStatus.PENDING:
        await jobs.update_status(job.id, status, "boom")
    return job


async def _finish_jobs(jobs, dataset, status=IngestionJobStatus.COMPLETED) -> None:
    for job in await jobs.get_pending_jobs(dataset.id):
        await jobs.update_status(job.id, status, "boom")


async def _row(datasets, dataset) -> Dataset:
    row = await datasets.get_by_id(dataset.id, dataset.tenant_id)
    assert row is not None
    return row


# ============== starting ==============


class TestStart:
    async def test_a_rebuild_requeues_every_live_job_and_reads_reingesting(
        self, reingester, datasets, jobs, scanner, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant, pending=_pending(chunkSize=128))
        await _job(jobs, dataset, "a.md", IngestionJobStatus.COMPLETED)
        await _job(jobs, dataset, "b.md", IngestionJobStatus.FAILED)
        await _job(jobs, dataset, "c.md", IngestionJobStatus.CANCELLED)
        await _job(jobs, dataset, "gone.md", IngestionJobStatus.DELETED)

        updated = await reingester.start(dataset)

        assert updated.reingest_state == ReingestState.REINGESTING.value
        job = updated.reingest_job
        assert job["mode"] == "rebuild"
        assert job["settings"]["chunkSize"] == 128
        assert job["baseline_failed"] == 1
        assert job["total"] == 3
        for external_id in ("a.md", "b.md", "c.md"):
            row = await jobs.get_by_external_id(dataset.id, external_id)
            assert row.status == IngestionJobStatus.PENDING.value
            assert row.retry_count == 0
        gone = await jobs.get_by_external_id(dataset.id, "gone.md")
        assert gone.status == IngestionJobStatus.DELETED.value
        scanner.pause.assert_awaited_once_with(dataset.id)
        scanner.start.assert_awaited_once()
        # Applied settings and pending stay until the swap.
        assert updated.configuration == APPLIED
        assert updated.pending_index_settings == _pending(chunkSize=128)
        response = DatasetResponse.from_dataset(await _row(datasets, dataset))
        assert response.index_state is IndexState.REINGESTING
        assert response.reingest.mode == "rebuild"

    async def test_a_leftover_staging_collection_is_dropped(
        self, reingester, datasets, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant)
        chroma.seed(STAGING, E5_SMALL, {"old": ["stale"]})

        await reingester.start(dataset)

        assert STAGING not in chroma.collections

    async def test_a_second_start_while_running_is_409(
        self, reingester, datasets, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant)
        await reingester.start(dataset)

        with pytest.raises(ReingestRefused) as refused:
            await reingester.start(dataset)
        assert refused.value.status_code == 409

    async def test_two_concurrent_starts_run_one(
        self, reingester, datasets, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant)

        results = await asyncio.gather(
            reingester.start(dataset),
            reingester.start(dataset),
            return_exceptions=True,
        )

        refused = [r for r in results if isinstance(r, ReingestRefused)]
        assert len(refused) == 1
        assert refused[0].status_code == 409

    async def test_a_weaviate_dataset_is_refused(self, reingester, datasets, tenant):
        dataset = await _dataset(
            datasets,
            tenant,
            dtype="remote_weaviate",
            configuration={"collectionName": "Docs"},
        )

        with pytest.raises(ReingestRefused) as refused:
            await reingester.start(dataset)
        assert refused.value.status_code == 400
        assert "does not build their index" in refused.value.detail

    async def test_ingest_targets_the_staging_collection_with_the_new_settings(
        self, reingester, datasets, chroma, tenant
    ):
        dataset = await _dataset(
            datasets, tenant, pending=_pending(embeddingModel=E5_SMALL)
        )
        factory = DatasetTypeFactory(DATASET_TYPE_REGISTRY)
        assert factory.build_for_ingest(dataset).collection_name == MAIN

        updated = await reingester.start(dataset)

        binding = factory.build_for_ingest(updated)
        assert binding.collection_name == STAGING
        assert binding.vector_store.model.name == E5_SMALL
        # Search builds from the applied configuration.
        assert factory.build(updated).collection_name == MAIN
        assert factory.build(updated).vector_store.model.name == E5_LARGE


# ============== rebuild to the swap ==============


class TestRebuild:
    async def test_running_jobs_update_progress_without_a_swap(
        self, reingester, datasets, jobs, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant, pending=_pending(chunkSize=128))
        first = await _job(jobs, dataset, "a.md", IngestionJobStatus.COMPLETED)
        await _job(jobs, dataset, "b.md", IngestionJobStatus.COMPLETED)
        await reingester.start(dataset)
        await jobs.update_status(first.id, IngestionJobStatus.COMPLETED)

        await reingester.check_all()

        row = await _row(datasets, dataset)
        assert row.reingest_state == ReingestState.REINGESTING.value
        assert (row.reingest_job["done"], row.reingest_job["total"]) == (1, 2)
        assert row.configuration == APPLIED

    async def test_a_finished_build_is_swapped_in_and_pending_applied(
        self, reingester, datasets, jobs, chroma, tenant
    ):
        chroma.seed(MAIN, E5_LARGE, {"old": ["old text"]})
        dataset = await _dataset(
            datasets, tenant, pending=_pending(embeddingModel=E5_SMALL, chunkSize=128)
        )
        await _job(jobs, dataset, "a.md", IngestionJobStatus.COMPLETED)
        await reingester.start(dataset)
        chroma.seed(STAGING, E5_SMALL, {"new": ["new text"]})
        await _finish_jobs(jobs, dataset)

        await reingester.check_all()

        row = await _row(datasets, dataset)
        assert row.reingest_state is None
        assert row.reingest_job is None
        assert row.pending_index_settings is None
        assert row.configuration["embeddingModel"] == E5_SMALL
        assert row.configuration["chunkSize"] == 128
        assert row.configuration["collectionName"] == "docs"
        assert STAGING not in chroma.collections
        assert list(chroma.collections[MAIN].rows) == ["new_0"]
        assert DatasetResponse.from_dataset(row).index_state is IndexState.CURRENT

    async def test_an_empty_build_still_replaces_the_old_collection(
        self, reingester, datasets, chroma, tenant
    ):
        chroma.seed(MAIN, E5_LARGE, {"old": ["old text"]})
        dataset = await _dataset(
            datasets, tenant, pending=_pending(embeddingModel=E5_SMALL)
        )
        await reingester.start(dataset)

        await reingester.check_all()

        main = chroma.collections[MAIN]
        assert main.rows == {}
        assert main.metadata[MODEL_KEY] == E5_SMALL

    async def test_page_images_of_the_build_replace_the_old_ones(
        self, reingester, datasets, chroma, tenant
    ):
        images = reindex.chunking.PAGE_IMAGES_BASE_DIR
        (images / MAIN / "doc").mkdir(parents=True)
        (images / MAIN / "doc" / "old.png").write_bytes(b"old")
        dataset = await _dataset(datasets, tenant)
        await reingester.start(dataset)
        (images / STAGING / "doc").mkdir(parents=True)
        (images / STAGING / "doc" / "new.png").write_bytes(b"new")

        await reingester.check_all()

        assert [p.name for p in (images / MAIN / "doc").iterdir()] == ["new.png"]
        assert not (images / STAGING).exists()

    async def test_more_failures_than_before_keep_the_old_index(
        self, reingester, datasets, jobs, chroma, tenant
    ):
        chroma.seed(MAIN, E5_LARGE, {"old": ["old text"]})
        dataset = await _dataset(datasets, tenant, pending=_pending(chunkSize=128))
        await _job(jobs, dataset, "a.md", IngestionJobStatus.COMPLETED)
        await _job(jobs, dataset, "b.md", IngestionJobStatus.COMPLETED)
        await reingester.start(dataset)
        await _finish_jobs(jobs, dataset, IngestionJobStatus.FAILED)

        await reingester.check_all()

        row = await _row(datasets, dataset)
        assert row.reingest_state == ReingestState.FAILED.value
        assert "2 items failed" in row.reingest_job["error"]
        assert row.configuration == APPLIED
        assert row.pending_index_settings == _pending(chunkSize=128)
        assert list(chroma.collections[MAIN].rows) == ["old_0"]
        response = DatasetResponse.from_dataset(row)
        assert response.index_state is IndexState.REINGEST_FAILED
        assert response.reingest.error

    async def test_retrying_the_failed_items_resumes_and_swaps(
        self, reingester, datasets, jobs, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant, pending=_pending(chunkSize=128))
        await _job(jobs, dataset, "a.md", IngestionJobStatus.COMPLETED)
        await reingester.start(dataset)
        await _finish_jobs(jobs, dataset, IngestionJobStatus.FAILED)
        await reingester.check_all()

        await jobs.reset_failed_jobs(dataset.id, tenant.id)
        await reingester.check_all()
        assert (await _row(datasets, dataset)).reingest_state == "reingesting"

        await _finish_jobs(jobs, dataset)
        await reingester.check_all()

        row = await _row(datasets, dataset)
        assert row.reingest_state is None
        assert row.configuration["chunkSize"] == 128

    async def test_failures_already_there_do_not_block_the_swap(
        self, reingester, datasets, jobs, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant)
        await _job(jobs, dataset, "a.md", IngestionJobStatus.COMPLETED)
        await _job(jobs, dataset, "broken.md", IngestionJobStatus.FAILED)
        await reingester.start(dataset)
        for job in await jobs.get_pending_jobs(dataset.id):
            status = (
                IngestionJobStatus.FAILED
                if job.external_id == "broken.md"
                else IngestionJobStatus.COMPLETED
            )
            await jobs.update_status(job.id, status, "boom")

        await reingester.check_all()

        assert (await _row(datasets, dataset)).reingest_state is None

    async def test_a_legacy_dataset_stays_legacy(
        self, reingester, datasets, chroma, tenant
    ):
        dataset = await _dataset(
            datasets, tenant, configuration={"collectionName": "docs"}
        )

        updated = await reingester.start(dataset)
        await reingester.check_all()

        assert all(v is None for v in updated.reingest_job["settings"].values())
        row = await _row(datasets, dataset)
        assert row.configuration == {"collectionName": "docs"}
        assert chroma.collections[MAIN].metadata[MODEL_KEY] == LEGACY_EMBEDDING_MODEL

    async def test_a_newer_pending_edit_survives_the_swap(
        self, reingester, datasets, jobs, chroma, tenant
    ):
        dataset = await _dataset(datasets, tenant, pending=_pending(chunkSize=128))
        await _job(jobs, dataset, "a.md", IngestionJobStatus.COMPLETED)
        await reingester.start(dataset)
        await _finish_jobs(jobs, dataset, IngestionJobStatus.FAILED)
        await reingester.check_all()
        newer = _pending(chunkSize=64)
        await datasets.update_by_name("docs", tenant.id, pending_index_settings=newer)
        await jobs.reset_failed_jobs(dataset.id, tenant.id)
        await reingester.check_all()
        await _finish_jobs(jobs, dataset)

        await reingester.check_all()

        row = await _row(datasets, dataset)
        assert row.configuration["chunkSize"] == 128
        assert row.pending_index_settings == newer

    async def test_a_restart_between_rename_and_commit_finishes_the_swap(
        self, reingester, datasets, chroma, tenant
    ):
        dataset = await _dataset(
            datasets, tenant, pending=_pending(embeddingModel=E5_SMALL)
        )
        updated = await reingester.start(dataset)
        chroma.seed(MAIN, E5_SMALL, {"new": ["new text"]})
        job = {**updated.reingest_job, "swapping": True}
        await datasets.set_reingest(dataset.id, "reingesting", job)

        await reingester.check_all()

        row = await _row(datasets, dataset)
        assert row.reingest_state is None
        assert list(chroma.collections[MAIN].rows) == ["new_0"]


# ============== feed sources: re-embed ==============


class TestReembed:
    async def test_a_chunking_change_is_refused(self, reingester, datasets, tenant):
        dataset = await _dataset(
            datasets, tenant, dtype="rss", pending=_pending(chunkSize=128)
        )

        with pytest.raises(ReingestRefused) as refused:
            await reingester.start(dataset)
        assert refused.value.status_code == 409
        assert "cannot change chunk size" in refused.value.detail

    async def test_a_model_change_reembeds_the_stored_chunks(
        self, reingester, datasets, jobs, scanner, chroma, tenant
    ):
        chroma.seed(MAIN, E5_LARGE, {"a": ["first", "second"], "b": ["third"]})
        dataset = await _dataset(
            datasets, tenant, dtype="rss", pending=_pending(embeddingModel=E5_SMALL)
        )
        await _job(jobs, dataset, "feed:item", IngestionJobStatus.COMPLETED)

        updated = await reingester.start(dataset)
        assert updated.reingest_job["mode"] == "reembed"
        await reingester._copy_tasks[dataset.id]

        row = await _row(datasets, dataset)
        assert row.reingest_state is None
        assert row.configuration["embeddingModel"] == E5_SMALL
        main = chroma.collections[MAIN]
        assert main.metadata[MODEL_KEY] == E5_SMALL
        assert sorted(main.rows) == ["a_0", "a_1", "b_0"]
        assert main.rows["a_0"]["document"] == "first"
        assert ("intfloat/multilingual-e5-small", "passage: Title\nfirst") in (
            chroma.embedded
        )
        # Nothing is fetched again: the jobs and the stream are left alone.
        job = await jobs.get_by_external_id(dataset.id, "feed:item")
        assert job.status == IngestionJobStatus.COMPLETED.value
        scanner.pause.assert_not_awaited()

    async def test_a_legacy_feed_can_take_a_model_with_the_same_chunking(
        self, reingester, datasets, chroma, tenant
    ):
        chroma.seed(MAIN, LEGACY_EMBEDDING_MODEL, {"a": ["first"]})
        dataset = await _dataset(
            datasets,
            tenant,
            dtype="rss",
            configuration={"collectionName": "docs"},
            pending=_pending(embeddingModel=E5_SMALL),
        )

        await reingester.start(dataset)
        await reingester._copy_tasks[dataset.id]

        assert (await _row(datasets, dataset)).configuration["embeddingModel"] == (
            E5_SMALL
        )

    async def test_a_failed_reembed_keeps_the_old_index(
        self, reingester, datasets, chroma, monkeypatch, tenant
    ):
        chroma.seed(MAIN, E5_LARGE, {"a": ["first"]})
        dataset = await _dataset(
            datasets, tenant, dtype="rss", pending=_pending(embeddingModel=E5_SMALL)
        )

        def broken(self, texts):
            raise RuntimeError("model unavailable")

        monkeypatch.setattr(ChromaDBLocalVectorStore, "_generate_embeddings", broken)

        await reingester.start(dataset)
        await reingester._copy_tasks[dataset.id]

        row = await _row(datasets, dataset)
        assert row.reingest_state == ReingestState.FAILED.value
        assert "model unavailable" in row.reingest_job["error"]
        assert row.configuration["embeddingModel"] == E5_LARGE
        assert STAGING not in chroma.collections
        assert chroma.collections[MAIN].metadata[MODEL_KEY] == E5_LARGE

    async def test_a_restart_resumes_the_copy(
        self, reingester, datasets, jobs, scanner, chroma, tenant
    ):
        chroma.seed(MAIN, E5_LARGE, {"a": ["first"]})
        dataset = await _dataset(
            datasets, tenant, dtype="rss", pending=_pending(embeddingModel=E5_SMALL)
        )
        await reingester.start(dataset)
        await reingester._cancel_copy(dataset.id)
        assert (await _row(datasets, dataset)).reingest_state == "reingesting"

        restarted = Reingester(
            datasets,
            jobs,
            DatasetTypeFactory(DATASET_TYPE_REGISTRY),
            scanner,
            MagicMock(),
            IndexLocks(),
        )
        await restarted.check_all()
        await restarted._copy_tasks[dataset.id]

        assert (await _row(datasets, dataset)).reingest_state is None


class TestSync:
    async def test_a_second_pass_copies_only_what_changed(self, chroma):
        chroma.seed(MAIN, E5_LARGE, {"a": ["first"], "b": ["second"]})
        store = ChromaDBLocalVectorStore(
            {"collectionName": "docs_reingest", "embeddingModel": E5_SMALL}
        )
        client = chroma
        main = await client.get_collection(MAIN)
        staging = await store._open_collection(client)
        await reindex.sync_reembedded(main, staging, store)
        chroma.embedded.clear()

        main.rows["b_0"]["metadata"]["syft_indexed_at"] = "2026-11-02T00:00:00+00:00"
        main.rows["c_0"] = {
            "document": "third",
            "embedding": [0.0],
            "metadata": {"doc_id": "c", "chunk_index": 0},
        }
        del main.rows["a_0"]
        await reindex.sync_reembedded(main, staging, store)

        assert sorted(staging.rows) == ["b_0", "c_0"]
        assert sorted(text for _, text in chroma.embedded) == [
            "passage: Title\nsecond",
            "passage: third",
        ]


# ============== guards around a running re-ingest ==============


class TestGuards:
    async def test_an_index_edit_while_reingesting_is_409(
        self, reingester, datasets, main_db, endpoint_repository, chroma, tenant
    ):
        from fastapi import HTTPException

        dataset = await _dataset(datasets, tenant)
        await reingester.start(dataset)
        handler = DatasetHandler(
            DATASET_TYPE_REGISTRY,
            datasets,
            ProvisionerStateRepository(main_db),
            endpoint_repository=endpoint_repository,
            selection_repository=DatasetSelectionRepository(main_db),
        )

        with pytest.raises(HTTPException) as refused:
            await handler.update_dataset(
                "docs", UpdateDatasetRequest(configuration={"chunkSize": 64}), tenant
            )
        assert refused.value.status_code == 409

        response = await handler.update_dataset(
            "docs", UpdateDatasetRequest(summary="still editable"), tenant
        )
        assert response.summary == "still editable"

    async def test_stopping_ingestion_while_reingesting_is_409(
        self, reingester, datasets, chroma, tenant
    ):
        from fastapi import HTTPException

        dataset = await _dataset(datasets, tenant)
        await reingester.start(dataset)
        manager = MagicMock()
        handler = IngestionHandler(manager, datasets)

        with pytest.raises(HTTPException) as refused:
            await handler.stop_ingestion(dataset.id, tenant)
        assert refused.value.status_code == 409


class TestRoute:
    def _client(self, dataset, start) -> TestClient:
        handler = MagicMock()
        handler.repository.get_by_name = AsyncMock(return_value=dataset)
        handler.get_dataset = AsyncMock(return_value={"ok": True})
        manager = MagicMock()
        manager.reingester.start = start
        app = FastAPI()
        app.include_router(build_dataset_routes(handler, manager))
        app.dependency_overrides[get_tenant_dependency] = lambda: SimpleNamespace(
            id="t"
        )
        return TestClient(app)

    def test_an_unknown_dataset_is_404(self):
        client = self._client(None, AsyncMock())
        assert client.post("/datasets/docs/reingest").status_code == 404

    def test_a_refusal_keeps_its_status(self):
        start = AsyncMock(side_effect=ReingestRefused(409, "already running"))
        response = self._client(object(), start).post("/datasets/docs/reingest")
        assert response.status_code == 409
        assert response.json()["detail"] == "already running"


class TestProcessor:
    async def test_a_job_reset_while_the_batch_waited_is_not_processed(
        self, datasets, jobs, tenant
    ):
        from syft_space.components.ingestion.job_processor import JobProcessor

        dataset = await _dataset(datasets, tenant)
        job = await _job(jobs, dataset, "a.md", IngestionJobStatus.PENDING)
        stale_batch = await jobs.get_pending_jobs(dataset.id)
        await jobs.update_status(job.id, IngestionJobStatus.COMPLETED)
        processor = JobProcessor(
            datasets, jobs, DatasetTypeFactory(DATASET_TYPE_REGISTRY), IndexLocks()
        )
        processor.bind(
            shutdown_event=asyncio.Event(), job_signal=asyncio.Event(), sources={}
        )
        jobs.get_pending_jobs = AsyncMock(return_value=stale_batch)
        processor._process_single_job = AsyncMock()

        await processor._process_pending_jobs()

        processor._process_single_job.assert_not_awaited()

    async def test_a_pending_job_is_processed_under_the_dataset_lock(
        self, datasets, jobs, tenant
    ):
        from syft_space.components.ingestion.job_processor import JobProcessor

        dataset = await _dataset(datasets, tenant)
        await _job(jobs, dataset, "a.md", IngestionJobStatus.PENDING)
        locks = IndexLocks()
        processor = JobProcessor(
            datasets, jobs, DatasetTypeFactory(DATASET_TYPE_REGISTRY), locks
        )
        processor.bind(
            shutdown_event=asyncio.Event(), job_signal=asyncio.Event(), sources={}
        )
        held: list[bool] = []

        async def process(job):
            held.append(locks(dataset.id).locked())

        processor._process_single_job = process

        await processor._process_pending_jobs()

        assert held == [True]
