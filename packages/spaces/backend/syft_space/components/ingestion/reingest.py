"""Re-ingest: rebuild a dataset's index with its pending (or current) settings.

The new index is built in a staging collection beside the one search uses and
swapped in under the dataset's collection name when it is complete, so search
keeps answering from the old index during the build and a failed build loses
nothing. Two modes, by source:

- **rebuild** (sources whose items can all be fetched again: local files).
  Every live ingestion job is queued again, whatever its fingerprint, and the
  job processor writes them to the staging collection with the new settings
  (``DatasetTypeFactory.build_for_ingest``). The source's stream keeps
  running, so files changed meanwhile land in the new index too. When no job
  is left the build is swapped in, unless more items failed than before the
  re-ingest: then the dataset is ``failed`` and keeps its staging build;
  retrying the failed items resumes it.
- **reembed** (feeds and sites: a feed keeps no archive and the Space keeps
  no copy of fetched items, so fetching again would lose what left the feed).
  The stored chunks are copied to the staging collection with new vectors;
  chunking cannot change. Ingest keeps writing to the old collection; the
  final copy pass and the swap run under the dataset's index lock, so
  documents ingested during the copy are carried over.

State lives in the dataset row (``reingest_state``, ``reingest_job``), so a
restart resumes: rebuild jobs are still queued, a re-embed copy restarts and
skips what is already copied.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID

from loguru import logger
from pydantic import ValidationError

from syft_space.components.dataset_types.chromadb_local_binding import (
    ChromaDBLocalBinding,
)
from syft_space.components.datasets.entities import Dataset
from syft_space.components.datasets.reingest_state import (
    ReingestJob,
    ReingestMode,
    ReingestState,
    build_configuration,
)
from syft_space.components.ingestion.entities import IngestionJobStatus
from syft_space.components.ingestion.factory import DatasetTypeFactory
from syft_space.components.ingestion.index_locks import IndexLocks
from syft_space.components.ingestion.repository import IngestionJobRepository
from syft_space.components.vector_stores.chromadb_local import reindex
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    ChromaDBLocalVectorStore,
)

if TYPE_CHECKING:
    from syft_space.components.datasets.repository import DatasetRepository
    from syft_space.components.ingestion.job_processor import JobProcessor
    from syft_space.components.ingestion.scanner import SourceScanner


class ReingestRefused(Exception):
    """A re-ingest that cannot start; carries the HTTP status to answer."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def items_refetchable(binding_cls: type[ChromaDBLocalBinding]) -> bool:
    """Whether every item the source ever ingested can be fetched again."""
    return bool(getattr(binding_cls.SOURCE_PROVIDER_CLS, "ITEMS_REFETCHABLE", False))


class Reingester:
    """Starts re-ingests and drives them to the swap."""

    def __init__(
        self,
        dataset_repository: DatasetRepository,
        ingestion_repository: IngestionJobRepository,
        factory: DatasetTypeFactory,
        scanner: SourceScanner,
        job_processor: JobProcessor,
        index_locks: IndexLocks,
        poll_interval: float = 2.0,
    ) -> None:
        self._datasets = dataset_repository
        self._jobs = ingestion_repository
        self._factory = factory
        self._scanner = scanner
        self._job_processor = job_processor
        self._locks = index_locks
        self._poll_interval = poll_interval

        self._copy_tasks: dict[UUID, asyncio.Task] = {}
        self._monitor_task: asyncio.Task | None = None
        self._shutdown = asyncio.Event()

    # -- lifecycle -------------------------------------------------------

    def start_monitor(self, ready: asyncio.Event | None = None) -> None:
        self._shutdown.clear()
        self._monitor_task = asyncio.create_task(
            self._monitor(ready), name="ReingestMonitor"
        )

    async def stop(self) -> None:
        self._shutdown.set()
        tasks = [t for t in [self._monitor_task, *self._copy_tasks.values()] if t]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._copy_tasks.clear()
        self._monitor_task = None

    async def _monitor(self, ready: asyncio.Event | None) -> None:
        if ready is not None:
            await ready.wait()
        while not self._shutdown.is_set():
            try:
                await self.check_all()
            except Exception as e:
                logger.exception(f"Re-ingest check failed: {e}")
            try:
                await asyncio.wait_for(self._shutdown.wait(), self._poll_interval)
            except asyncio.TimeoutError:
                pass

    # -- start -----------------------------------------------------------

    def plan(
        self, dataset: Dataset
    ) -> tuple[type[ChromaDBLocalBinding], dict[str, Any], ReingestMode]:
        """``(binding class, index settings to build with, mode)``.

        Raises:
            ReingestRefused: the dataset's index is not built by the Space
                (400), the settings do not validate (422), or a source that
                cannot be fetched again would need its chunking changed (409).
        """
        binding_cls = self._factory.binding_cls(dataset)
        if not issubclass(binding_cls, ChromaDBLocalBinding):
            raise ReingestRefused(
                400,
                f"Re-ingest is not available for {dataset.dtype} datasets: "
                "the Space does not build their index.",
            )
        desired = {
            **binding_cls.canonical_configuration(dataset.configuration),
            **(dataset.pending_index_settings or {}),
        }
        settings = {key: desired.get(key) for key in binding_cls.index_fields()}
        target = _store_config(
            binding_cls,
            build_configuration(
                binding_cls, dataset.configuration, settings, staging=False
            ),
        )
        if items_refetchable(binding_cls):
            return binding_cls, settings, ReingestMode.REBUILD

        applied = _store_config(binding_cls, dataset.configuration)
        if (applied.chunk_tokens, applied.chunk_overlap) != (
            target.chunk_tokens,
            target.chunk_overlap,
        ):
            raise ReingestRefused(
                409,
                "The Space keeps no copy of this source's items, so a re-ingest "
                "re-embeds the stored chunks and cannot change chunk size or "
                f"overlap (now {applied.chunk_tokens}/{applied.chunk_overlap}). "
                "Set them back to re-ingest with the other settings.",
            )
        return binding_cls, settings, ReingestMode.REEMBED

    async def start(self, dataset: Dataset) -> Dataset:
        """Start a re-ingest; the dataset reads ``reingesting`` on return.

        Raises:
            ReingestRefused: see ``plan``; 409 while one is running.
        """
        async with self._locks(dataset.id):
            fresh = await self._datasets.get_by_id(dataset.id, dataset.tenant_id)
            if fresh is None:
                raise ReingestRefused(404, f"Dataset '{dataset.name}' not found")
            if fresh.reingest_state == ReingestState.REINGESTING.value:
                raise ReingestRefused(
                    409, f"A re-ingest of '{fresh.name}' is already running"
                )
            binding_cls, settings, mode = self.plan(fresh)
            await self._cancel_copy(fresh.id)

            rebuild = mode is ReingestMode.REBUILD
            if rebuild:
                await self._scanner.pause(fresh.id)
            try:
                try:
                    await reindex.drop_staging(
                        _store(binding_cls, fresh.configuration, settings, staging=True)
                    )
                except Exception as e:
                    raise ReingestRefused(
                        503, f"The vector store is not reachable: {e}"
                    ) from e
                baseline = total = 0
                if rebuild:
                    stats = await self._jobs.get_stats_by_dataset(
                        fresh.id, fresh.tenant_id
                    )
                    baseline = stats[IngestionJobStatus.FAILED.value]
                    total = await self._jobs.reset_for_reingest(fresh.id)
                job: ReingestJob = {
                    "mode": mode.value,
                    "settings": settings,
                    "pending": fresh.pending_index_settings,
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "baseline_failed": baseline,
                    "done": 0,
                    "total": total,
                    "error": None,
                }
                updated = await self._datasets.set_reingest(
                    fresh.id, ReingestState.REINGESTING.value, dict(job)
                )
            finally:
                if rebuild and self._factory.has_source(fresh):
                    current = await self._datasets.get_by_id(fresh.id, fresh.tenant_id)
                    if current is not None:
                        await self._scanner.start(current)

        logger.info(f"Re-ingest of '{fresh.name}' started ({mode.value})")
        if rebuild:
            self._job_processor.notify()
        else:
            self._spawn_copy(fresh)
        assert updated is not None
        return updated

    async def discard(self, dataset: Dataset) -> None:
        """Stop a dataset's re-ingest and drop its staging build (on delete)."""
        await self._cancel_copy(dataset.id)
        if not dataset.reingest_state:
            return
        try:
            binding_cls = self._factory.binding_cls(dataset)
            settings = (dataset.reingest_job or {}).get("settings") or {}
            await reindex.drop_staging(
                _store(binding_cls, dataset.configuration, settings, staging=True)
            )
        except Exception as e:
            logger.warning(f"Could not drop the staging build of '{dataset.name}': {e}")

    # -- progress and swap -------------------------------------------------

    async def check_all(self) -> None:
        """Advance every running or failed re-ingest one step."""
        for dataset in await self._datasets.get_with_reingest():
            try:
                mode = (dataset.reingest_job or {}).get("mode")
                if mode == ReingestMode.REEMBED.value:
                    if (
                        dataset.reingest_state == ReingestState.REINGESTING.value
                        and dataset.id not in self._copy_tasks
                    ):
                        self._spawn_copy(dataset)
                else:
                    await self._check_rebuild(dataset)
            except Exception as e:
                logger.exception(f"Re-ingest of '{dataset.name}' check failed: {e}")

    async def _check_rebuild(self, dataset: Dataset) -> None:
        job = dict(dataset.reingest_job or {})
        stats = await self._jobs.get_stats_by_dataset(dataset.id, dataset.tenant_id)
        active = (
            stats[IngestionJobStatus.PENDING.value]
            + stats[IngestionJobStatus.IN_PROGRESS.value]
        )
        done = (
            stats[IngestionJobStatus.COMPLETED.value]
            + stats[IngestionJobStatus.FAILED.value]
            + stats[IngestionJobStatus.CANCELLED.value]
        )
        if active:
            if dataset.reingest_state == ReingestState.FAILED.value or (
                job.get("done"),
                job.get("total"),
            ) != (done, stats["total"]):
                job.update(done=done, total=stats["total"], error=None)
                await self._datasets.set_reingest(
                    dataset.id,
                    ReingestState.REINGESTING.value,
                    job,
                    expected_started_at=job.get("started_at"),
                )
            return
        if dataset.reingest_state != ReingestState.REINGESTING.value:
            return

        async with self._locks(dataset.id):
            current = await self._datasets.get_by_id(dataset.id, dataset.tenant_id)
            if (
                current is None
                or current.reingest_state != ReingestState.REINGESTING.value
            ):
                return
            job = dict(current.reingest_job or {})
            stats = await self._jobs.get_stats_by_dataset(current.id, current.tenant_id)
            if (
                stats[IngestionJobStatus.PENDING.value]
                + stats[IngestionJobStatus.IN_PROGRESS.value]
            ):
                return
            failed = stats[IngestionJobStatus.FAILED.value]
            baseline = int(job.get("baseline_failed") or 0)
            job.update(total=stats["total"], done=stats["total"])
            if failed > baseline:
                job["error"] = (
                    f"{failed} items failed with the new settings "
                    f"({baseline} before). Search uses the previous index: "
                    "retry the failed items or re-ingest again."
                )
                await self._datasets.set_reingest(
                    current.id, ReingestState.FAILED.value, job
                )
                logger.warning(f"Re-ingest of '{current.name}' failed: {job['error']}")
                return
            await self._swap(current, job, move_images=True)

    async def _swap(
        self, dataset: Dataset, job: dict[str, Any], *, move_images: bool
    ) -> None:
        """Swap the staging build in and apply its settings. Caller holds the
        dataset's index lock."""
        binding_cls = self._factory.binding_cls(dataset)
        settings = job.get("settings") or {}
        main = _store(binding_cls, dataset.configuration, settings, staging=False)
        staging = _store(binding_cls, dataset.configuration, settings, staging=True)
        client = await staging.get_client()

        if not job.get("swapping"):
            # An empty build has written nothing; swapping in nothing must
            # still replace the old collection.
            await staging._open_collection(client)
            job["swapping"] = True
            await self._datasets.set_reingest(
                dataset.id, dataset.reingest_state, dict(job)
            )
        await reindex.promote(client, main.collection_name, staging.collection_name)
        if move_images:
            await asyncio.to_thread(
                reindex.move_page_images,
                staging.collection_name,
                main.collection_name,
            )

        pending = dataset.pending_index_settings
        if pending in (job.get("pending"), settings):
            pending = None
        await self._datasets.set_reingest(
            dataset.id,
            None,
            None,
            configuration=build_configuration(
                binding_cls, dataset.configuration, settings, staging=False
            ),
            pending_index_settings=pending,
        )
        logger.info(f"Re-ingest of '{dataset.name}' swapped in")

    # -- re-embed ----------------------------------------------------------

    def _spawn_copy(self, dataset: Dataset) -> None:
        self._copy_tasks[dataset.id] = asyncio.create_task(
            self._run_reembed(dataset.id, dataset.tenant_id),
            name=f"Reembed[{dataset.id}]",
        )

    async def _cancel_copy(self, dataset_id: UUID) -> None:
        task = self._copy_tasks.pop(dataset_id, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run_reembed(self, dataset_id: UUID, tenant_id: UUID) -> None:
        started_at: str | None = None
        try:
            dataset = await self._datasets.get_by_id(dataset_id, tenant_id)
            if (
                dataset is None
                or dataset.reingest_state != ReingestState.REINGESTING.value
            ):
                return
            job = dict(dataset.reingest_job or {})
            started_at = job.get("started_at")
            if not job.get("swapping"):
                await self._copy(dataset, job)
            async with self._locks(dataset_id):
                current = await self._datasets.get_by_id(dataset_id, tenant_id)
                if (
                    current is None
                    or current.reingest_state != ReingestState.REINGESTING.value
                    or (current.reingest_job or {}).get("started_at") != started_at
                ):
                    return
                job = dict(current.reingest_job or {})
                if not job.get("swapping"):
                    # Documents ingested into the old collection during the
                    # copy; nothing is ingested while the lock is held.
                    await self._copy(current, job, report=False)
                await self._swap(current, job, move_images=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Re-embedding dataset {dataset_id} failed: {e}")
            await self._fail_reembed(dataset_id, tenant_id, started_at, e)
        finally:
            task = self._copy_tasks.get(dataset_id)
            if task is asyncio.current_task():
                self._copy_tasks.pop(dataset_id, None)

    async def _copy(
        self, dataset: Dataset, job: dict[str, Any], *, report: bool = True
    ) -> None:
        binding_cls = self._factory.binding_cls(dataset)
        settings = job.get("settings") or {}
        main = _vector_store(binding_cls, dataset.configuration)
        staging = _store(binding_cls, dataset.configuration, settings, staging=True)
        client = await staging.get_client()
        staging_collection = await staging._open_collection(client)
        main_collection = await reindex.open_collection(client, main.collection_name)

        async def progress(done: int, total: int) -> None:
            job.update(done=done, total=total)
            await self._datasets.set_reingest(
                dataset.id,
                ReingestState.REINGESTING.value,
                dict(job),
                expected_started_at=job.get("started_at"),
            )

        await reindex.sync_reembedded(
            main_collection,
            staging_collection,
            staging,
            progress if report else None,
        )

    async def _fail_reembed(
        self,
        dataset_id: UUID,
        tenant_id: UUID,
        started_at: str | None,
        error: Exception,
    ) -> None:
        dataset = await self._datasets.get_by_id(dataset_id, tenant_id)
        if dataset is None or not dataset.reingest_job:
            return
        job = dict(dataset.reingest_job)
        if job.get("started_at") != started_at:
            return
        try:
            binding_cls = self._factory.binding_cls(dataset)
            await reindex.drop_staging(
                _store(
                    binding_cls,
                    dataset.configuration,
                    job.get("settings") or {},
                    staging=True,
                )
            )
        except Exception as e:
            logger.warning(f"Could not drop the staging build of '{dataset.name}': {e}")
        job["error"] = (
            f"Re-embedding failed: {type(error).__name__}: {error}. "
            "Search uses the previous index."
        )
        await self._datasets.set_reingest(
            dataset_id,
            ReingestState.FAILED.value,
            job,
            expected_started_at=started_at,
        )


def _store_config(binding_cls: type[ChromaDBLocalBinding], configuration: dict):
    _, store_cfg = binding_cls.split_config(configuration)
    try:
        return binding_cls.VECTOR_STORE_CLS.CONFIG_MODEL.model_validate(store_cfg)
    except (ValidationError, ValueError) as e:
        raise ReingestRefused(422, f"Invalid index settings: {e}") from e


def _vector_store(
    binding_cls: type[ChromaDBLocalBinding], configuration: dict
) -> ChromaDBLocalVectorStore:
    _, store_cfg = binding_cls.split_config(configuration)
    return binding_cls.VECTOR_STORE_CLS(store_cfg)


def _store(
    binding_cls: type[ChromaDBLocalBinding],
    configuration: dict,
    settings: dict,
    *,
    staging: bool,
) -> ChromaDBLocalVectorStore:
    return _vector_store(
        binding_cls,
        build_configuration(binding_cls, configuration, settings, staging=staging),
    )
