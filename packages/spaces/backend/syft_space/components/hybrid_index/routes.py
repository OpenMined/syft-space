"""Word index routes (admin)."""

from fastapi import APIRouter, Depends

from syft_space.components.hybrid_index.handlers import HybridIndexHandler
from syft_space.components.hybrid_index.schemas import HybridIndexStatus
from syft_space.components.tenants.dependency import get_tenant_dependency
from syft_space.components.tenants.entities import Tenant


def build_hybrid_index_routes(handler: HybridIndexHandler) -> APIRouter:
    router = APIRouter(prefix="/datasets", tags=["datasets"])

    def get_handler() -> HybridIndexHandler:
        return handler

    @router.get("/{name}/word-index", response_model=HybridIndexStatus)
    async def get_word_index(
        name: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: HybridIndexHandler = Depends(get_handler),
    ) -> HybridIndexStatus:
        """The dataset's word index for hybrid search: BM25 and sparse weights."""
        return await handler.status(name, tenant)

    @router.post(
        "/{name}/word-index/build", response_model=HybridIndexStatus, status_code=202
    )
    async def build_word_index(
        name: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: HybridIndexHandler = Depends(get_handler),
    ) -> HybridIndexStatus:
        """Build the BM25 index from the stored chunks in the background, unless
        it is ready or building. Sparse weights need a re-ingest instead."""
        return await handler.build(name, tenant)

    return router
