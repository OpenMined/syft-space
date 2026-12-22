"""Presets: setup values saved under a name, to start an endpoint's setup from.

The setup page owns what the values mean; the Space keeps them per tenant,
unread, so every endpoint of the tenant can start from them.
"""

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from syft_space.components.benchmarks.entities import BenchmarkPreset
from syft_space.components.benchmarks.repository import BenchmarkPresetRepository
from syft_space.components.benchmarks.schemas import PresetRequest, PresetResponse
from syft_space.components.tenants.dependency import get_tenant_dependency
from syft_space.components.tenants.entities import Tenant


def _response(row: BenchmarkPreset) -> PresetResponse:
    return PresetResponse(
        id=row.id,
        name=row.name,
        description=row.description,
        values=row.values or {},
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class PresetHandler:
    """Saved presets of one tenant."""

    def __init__(self, repository: BenchmarkPresetRepository) -> None:
        self.presets = repository

    async def list(self, tenant: Tenant) -> list[PresetResponse]:
        return [_response(row) for row in await self.presets.list_for_tenant(tenant.id)]

    async def create(self, tenant: Tenant, request: PresetRequest) -> PresetResponse:
        await self._name_free(tenant, request.name)
        row = BenchmarkPreset(
            tenant_id=tenant.id,
            name=request.name,
            description=request.description,
            values=request.values,
        )
        return _response(await self.presets.create(row))

    async def update(
        self, tenant: Tenant, preset_id: UUID, request: PresetRequest
    ) -> PresetResponse:
        row = await self._get_or_404(tenant, preset_id)
        await self._name_free(tenant, request.name, keep=preset_id)
        row.name = request.name
        row.description = request.description
        row.values = request.values
        row.updated_at = datetime.now(timezone.utc)
        return _response(await self.presets.update(row))

    async def delete(self, tenant: Tenant, preset_id: UUID) -> None:
        """Remove a preset; endpoints that started from it keep their settings."""
        await self._get_or_404(tenant, preset_id)
        await self.presets.delete(preset_id)

    async def _get_or_404(self, tenant: Tenant, preset_id: UUID) -> BenchmarkPreset:
        row = await self.presets.get(tenant.id, preset_id)
        if row is None:
            raise HTTPException(status_code=404, detail="No such preset")
        return row

    async def _name_free(
        self, tenant: Tenant, name: str, keep: UUID | None = None
    ) -> None:
        taken = await self.presets.named(tenant.id, name)
        if taken is not None and taken.id != keep:
            raise HTTPException(
                status_code=409, detail=f"A preset named {name!r} already exists"
            )


def build_preset_routes(handler: PresetHandler) -> APIRouter:
    """Build the preset routes, under /benchmarks/presets."""
    router = APIRouter(prefix="/benchmarks/presets", tags=["benchmarks"])

    def get_handler() -> PresetHandler:
        return handler

    @router.get("", response_model=list[PresetResponse])
    async def list_presets(
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: PresetHandler = Depends(get_handler),
    ) -> list[PresetResponse]:
        """The tenant's saved presets, by name."""
        return await handler.list(tenant)

    @router.post("", response_model=PresetResponse, status_code=status.HTTP_201_CREATED)
    async def create_preset(
        request: PresetRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: PresetHandler = Depends(get_handler),
    ) -> PresetResponse:
        """Save setup values under a new name; 409 when the name is taken."""
        return await handler.create(tenant, request)

    @router.put("/{preset_id}", response_model=PresetResponse)
    async def update_preset(
        preset_id: UUID,
        request: PresetRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: PresetHandler = Depends(get_handler),
    ) -> PresetResponse:
        """Rename a preset or replace its values."""
        return await handler.update(tenant, preset_id, request)

    @router.delete("/{preset_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_preset(
        preset_id: UUID,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: PresetHandler = Depends(get_handler),
    ) -> None:
        """Remove a preset; endpoints that started from it keep their settings."""
        await handler.delete(tenant, preset_id)

    return router
