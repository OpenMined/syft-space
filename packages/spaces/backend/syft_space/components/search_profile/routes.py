"""Search profile routes.

Admin only (no ``@public_route``): the profile and the file check reveal the
dataset's composition, file names included. The benchmark calls them with the
Space admin key, as it calls ``/endpoints/{slug}/preview``.
"""

from fastapi import APIRouter, Depends

from syft_space.components.search_profile.handlers import SearchProfileHandler
from syft_space.components.search_profile.schemas import (
    FileCheckRequest,
    FileCheckResponse,
    SearchProfileResponse,
)
from syft_space.components.tenants.dependency import get_tenant_dependency
from syft_space.components.tenants.entities import Tenant


def build_search_profile_routes(handler: SearchProfileHandler) -> APIRouter:
    router = APIRouter(prefix="/endpoints", tags=["search-profile"])

    def get_handler() -> SearchProfileHandler:
        return handler

    @router.get("/{slug}/search-profile", response_model=SearchProfileResponse)
    async def get_search_profile(
        slug: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchProfileHandler = Depends(get_handler),
    ) -> SearchProfileResponse:
        """How the endpoint's dataset is indexed and searched, and its corpus."""
        return await handler.search_profile(slug, tenant)

    @router.post("/{slug}/files/check", response_model=FileCheckResponse)
    async def check_files(
        slug: str,
        request: FileCheckRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: SearchProfileHandler = Depends(get_handler),
    ) -> FileCheckResponse:
        """Per file name or absolute path: present, chunks, content fingerprint."""
        return await handler.check_files(slug, request.files, tenant)

    return router
