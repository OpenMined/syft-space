"""Search quality routes: test sets and search comparisons across endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import JSONResponse, StreamingResponse

from syft_space.components.benchmarks.routes import DOCX, XLSX, _file_meta
from syft_space.components.benchmarks.search_quality import (
    ComparisonCreate,
    SearchQuality,
    TestSetImport,
)
from syft_space.components.tenants.dependency import get_tenant_dependency
from syft_space.components.tenants.entities import Tenant


def build_search_quality_routes(handler: SearchQuality) -> APIRouter:
    """Routes under ``/benchmarks``: measured endpoints, test sets, comparisons."""
    router = APIRouter(tags=["search quality"])

    def get_handler() -> SearchQuality:
        return handler

    @router.get("/measured-endpoints")
    async def measured_endpoints(
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> list[dict]:
        """This Space's endpoints a benchmark measures, with that benchmark."""
        return await handler.measured_endpoints(tenant)

    @router.get("/test-sets")
    async def list_test_sets(
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> list[dict]:
        """Test sets taken from this Space's endpoints, and imported ones; no texts."""
        return await handler.list_test_sets(tenant)

    @router.post("/test-sets/import", status_code=status.HTTP_201_CREATED)
    async def import_test_set(
        body: TestSetImport,
        connection_id: UUID | None = None,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> JSONResponse:
        """Import an exported test set: 201, or 200 when the same set is there."""
        code, data = await handler.import_test_set(tenant, connection_id, body)
        return JSONResponse(status_code=code or status.HTTP_201_CREATED, content=data)

    @router.get("/comparisons")
    async def list_comparisons(
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> list[dict]:
        """Comparisons that searched this Space's endpoints, newest first."""
        return await handler.list_comparisons(tenant)

    @router.post("/comparisons", status_code=status.HTTP_202_ACCEPTED)
    async def create_comparison(
        body: ComparisonCreate,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> dict:
        """Queue a comparison: a test set searched on endpoints, the current first."""
        return await handler.create_comparison(tenant, body)

    @router.get("/comparisons/{comparison_id}")
    async def get_comparison(
        comparison_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> dict:
        """The comparison, its endpoints' search profiles, its job and figures."""
        return await handler.get_comparison(tenant, comparison_id)

    @router.get("/comparisons/{comparison_id}/questions")
    async def comparison_questions(
        comparison_id: str,
        returned: bool = False,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> dict:
        """Question × endpoint without texts; ``returned`` adds the results."""
        return await handler.comparison_questions(tenant, comparison_id, returned)

    @router.get("/comparisons/{comparison_id}/texts")
    async def comparison_texts(
        comparison_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> dict:
        """The matrix with the question and returned chunk texts."""
        return await handler.comparison_texts(tenant, comparison_id)

    @router.post("/comparisons/{comparison_id}/cancel")
    async def cancel_comparison(
        comparison_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> dict:
        """Stop the comparison; what was searched stays. 409 when finished."""
        return await handler.cancel_comparison(tenant, comparison_id)

    @router.delete(
        "/comparisons/{comparison_id}", status_code=status.HTTP_204_NO_CONTENT
    )
    async def delete_comparison(
        comparison_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> None:
        """Delete a finished comparison; 409 while it runs."""
        await handler.delete_comparison(tenant, comparison_id)

    @router.get("/comparisons/{comparison_id}/report.docx")
    async def download_report(
        comparison_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> Response:
        """The comparison's report document (.docx)."""
        content, headers = await handler.download_report(tenant, comparison_id)
        return Response(content=content, **_file_meta(headers, DOCX))

    @router.get("/comparisons/{comparison_id}/export.xlsx")
    async def stream_export(
        comparison_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchQuality = Depends(get_handler),
    ) -> StreamingResponse:
        """The comparison's Excel export, streamed."""
        body, headers = await handler.stream_export(tenant, comparison_id)
        return StreamingResponse(body, **_file_meta(headers, XLSX))

    return router
