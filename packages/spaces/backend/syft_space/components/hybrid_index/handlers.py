"""The word index of a ChromaDB-backed dataset: its status, an explicit build,
and a build started when hybrid search is switched on."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Final

from fastapi import HTTPException
from loguru import logger

from syft_space.components.dataset_types.registry import DatasetTypeRegistry
from syft_space.components.datasets.repository import DatasetRepository
from syft_space.components.hybrid_index.schemas import HybridIndexStatus
from syft_space.components.tenants.entities import Tenant

if TYPE_CHECKING:
    from syft_space.components.datasets.events import DatasetConfigurationChanged

# The store whose word index the Space keeps; its modules load chromadb, so
# they are imported on first use.
CHROMA_STORE: Final = "chromadb_local"


def _status(store: Any) -> HybridIndexStatus:
    from syft_space.components.vector_stores.chromadb_local import hybrid

    return HybridIndexStatus(**hybrid.index_status(store))


class HybridIndexHandler:
    def __init__(
        self,
        dataset_repository: DatasetRepository,
        dataset_registry: DatasetTypeRegistry,
    ) -> None:
        self.datasets = dataset_repository
        self.registry = dataset_registry

    async def _store(self, name: str, tenant: Tenant) -> Any:
        dataset = await self.datasets.get_by_name(name, tenant.id)
        if dataset is None:
            raise HTTPException(status_code=404, detail=f"Dataset '{name}' not found")
        try:
            dataset_type_cls = self.registry.get_dataset_type(dataset.dtype)
        except KeyError:
            raise HTTPException(
                status_code=400, detail=f"Dataset type '{dataset.dtype}' not registered"
            ) from None
        store = dataset_type_cls(dataset.configuration).vector_store
        if store.name() != CHROMA_STORE:
            raise HTTPException(
                status_code=400,
                detail=f"Hybrid search of {dataset.dtype} datasets is not run by the Space",
            )
        return store

    async def status(self, name: str, tenant: Tenant) -> HybridIndexStatus:
        store = await self._store(name, tenant)
        return await asyncio.to_thread(_status, store)

    async def build(self, name: str, tenant: Tenant) -> HybridIndexStatus:
        """Start a backfill unless the index is ready or one runs."""
        from syft_space.components.vector_stores.chromadb_local import hybrid

        store = await self._store(name, tenant)
        status = await asyncio.to_thread(_status, store)
        if status.bm25 in ("missing", "stale"):
            hybrid.start_backfill(store)
            status = await asyncio.to_thread(_status, store)
        return status


class HybridIndexWarmer:
    """Starts the word index backfill when an edit switches hybrid search on,
    so the first hybrid queries need not run vector-only."""

    async def on_configuration_changed(
        self, event: DatasetConfigurationChanged
    ) -> None:
        if getattr(event.vector_store_cls, "NAME", None) != CHROMA_STORE:
            return
        mode = event.vector_store.new.get("hybridMode") or "off"
        if mode == "off" or mode == (event.vector_store.old.get("hybridMode") or "off"):
            return
        from syft_space.components.vector_stores.chromadb_local import hybrid

        store = event.vector_store_cls(event.vector_store.new)
        status = await asyncio.to_thread(_status, store)
        if status.bm25 in ("missing", "stale"):
            logger.info(
                f"Hybrid search switched on for '{event.dataset.name}': "
                "building its word index"
            )
            hybrid.start_backfill(store)
