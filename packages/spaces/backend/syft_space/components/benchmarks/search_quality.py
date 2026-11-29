"""Search quality: test sets and search comparisons across this Space's endpoints.

A comparison spans several endpoints, so these calls are Space-level, not per
endpoint. Lists and figures come from the benchmark's service routes (no
question or chunk text), kept to what touches this Space's own endpoints; the
texts and the downloads go through a console session of one of the
comparison's endpoints, as the per-endpoint reports do.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from syft_space.components.benchmarks.client import BenchmarkClient, Reply
from syft_space.components.benchmarks.entities import BenchmarkConnection
from syft_space.components.benchmarks.handlers import (
    BenchmarkHandler,
    _console_dict,
    _require,
    _seg,
)
from syft_space.components.tenants.entities import Tenant

_SILENT = "the benchmark did not answer"


class ComparisonCreate(BaseModel):
    """A test set and the endpoints to search it on, the current one first."""

    model_config = ConfigDict(extra="forbid")

    test_set_id: str = Field(min_length=1)
    targets: list[str] = Field(
        min_length=1, description="Endpoint slugs; the first is the baseline"
    )
    name: str = Field(default="", description="Empty: the test set's name and version")
    notes: str = ""


class TestSetImport(BaseModel):
    """A test set export (as the benchmark's export route gives it)."""

    model_config = ConfigDict(extra="forbid")

    document: dict[str, Any]
    name: str = ""
    version: int | None = Field(default=None, ge=1)


@dataclass
class Scope:
    """One benchmark and the endpoints of this Space it measures (slug → name)."""

    connection: BenchmarkConnection
    endpoints: dict[str, str] = field(default_factory=dict)

    def owns(self, targets: Any) -> bool:
        return isinstance(targets, list) and any(t in self.endpoints for t in targets)


def _test_set_here(row: dict[str, Any], scope: Scope) -> bool:
    """A set taken from this Space's endpoints, or imported."""
    source = row.get("source") or {}
    if not isinstance(source, dict):
        return False
    return "imported" in source or scope.owns(source.get("targets"))


class SearchQuality:
    """The Search quality page's calls."""

    def __init__(self, benchmarks: BenchmarkHandler) -> None:
        self.benchmarks = benchmarks

    # --- what this Space measures ------------------------------------------

    async def scopes(self, tenant: Tenant) -> list[Scope]:
        """Per benchmark, the endpoints of this Space it measures."""
        endpoints = {
            e.id: e for e in await self.benchmarks.endpoints.get_all(tenant.id)
        }
        found: dict[UUID, Scope] = {}
        for target in await self.benchmarks.targets.list_for_tenant(tenant.id):
            endpoint = endpoints.get(target.endpoint_id)
            if endpoint is None:
                continue
            connection = await self.benchmarks._connection_for(tenant, target)
            if connection is None:
                continue
            scope = found.setdefault(connection.id, Scope(connection))
            scope.endpoints[endpoint.slug] = endpoint.name or endpoint.slug
        return list(found.values())

    async def measured_endpoints(self, tenant: Tenant) -> list[dict[str, Any]]:
        return [
            {
                "slug": slug,
                "name": name,
                "connection_id": str(scope.connection.id),
                "connection_name": scope.connection.name,
            }
            for scope in await self.scopes(tenant)
            for slug, name in sorted(scope.endpoints.items())
        ]

    # --- test sets -------------------------------------------------------

    async def list_test_sets(self, tenant: Tenant) -> list[dict[str, Any]]:
        """Sets taken from this Space's endpoints, and imported ones."""
        out: list[dict[str, Any]] = []
        for scope, rows in await self._gather(tenant, "/test-sets"):
            out += [
                {**row, "connection_id": str(scope.connection.id)}
                for row in rows
                if isinstance(row, dict) and _test_set_here(row, scope)
            ]
        return out

    async def import_test_set(
        self, tenant: Tenant, connection_id: UUID | None, body: TestSetImport
    ) -> tuple[int, dict[str, Any]]:
        """Import an exported set: 201 new, 200 when the same set is there."""
        scope = await self._scope_for(tenant, connection_id)
        reply = await self._control(scope).raw(
            "POST", "/test-sets/import", body=body.model_dump(exclude_none=True)
        )
        _require(reply, _SILENT)
        data = reply.data if isinstance(reply.data, dict) else {}
        return reply.status, {**data, "connection_id": str(scope.connection.id)}

    # --- comparisons ------------------------------------------------------

    async def list_comparisons(self, tenant: Tenant) -> list[dict[str, Any]]:
        """Comparisons that searched any of this Space's endpoints, newest first."""
        out: list[dict[str, Any]] = []
        for scope, rows in await self._gather(tenant, "/comparisons"):
            out += [
                {**row, "connection_id": str(scope.connection.id)}
                for row in rows
                if isinstance(row, dict) and scope.owns(_keys(row))
            ]
        out.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
        return out

    async def create_comparison(
        self, tenant: Tenant, body: ComparisonCreate
    ) -> dict[str, Any]:
        """Queue a comparison; every endpoint must be measured by one benchmark."""
        scopes = await self.scopes(tenant)
        unknown = [
            slug
            for slug in body.targets
            if not any(slug in scope.endpoints for scope in scopes)
        ]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"Not measured by any benchmark: {', '.join(unknown)}",
            )
        scope = next(
            (s for s in scopes if all(t in s.endpoints for t in body.targets)), None
        )
        if scope is None:
            raise HTTPException(
                status_code=422,
                detail="The endpoints are measured by different benchmarks",
            )
        reply = await self._control(scope).raw(
            "POST", "/comparisons", body=body.model_dump()
        )
        _require(reply, _SILENT)
        data = reply.data if isinstance(reply.data, dict) else {}
        return {**data, "connection_id": str(scope.connection.id)}

    async def get_comparison(
        self, tenant: Tenant, comparison_id: str
    ) -> dict[str, Any]:
        """The comparison with its profiles, job and figures."""
        scope, view = await self._locate(tenant, comparison_id)
        return {**view, "connection_id": str(scope.connection.id)}

    async def comparison_questions(
        self, tenant: Tenant, comparison_id: str, returned: bool
    ) -> dict[str, Any]:
        """Question × endpoint: status and first ranks, without texts."""
        scope, _ = await self._locate(tenant, comparison_id)
        reply = await self._control(scope).raw(
            "GET",
            f"/comparisons/{_seg(comparison_id)}/questions",
            params={"returned": "true"} if returned else None,
        )
        return _console_dict(reply)

    async def comparison_texts(
        self, tenant: Tenant, comparison_id: str
    ) -> dict[str, Any]:
        """The matrix with the question texts and what the search returned."""
        console = await self._console(tenant, comparison_id)
        return _console_dict(
            await console.raw(
                "GET", f"/console/comparisons/{_seg(comparison_id)}/questions"
            )
        )

    async def cancel_comparison(
        self, tenant: Tenant, comparison_id: str
    ) -> dict[str, Any]:
        scope, _ = await self._locate(tenant, comparison_id)
        reply = await self._control(scope).raw(
            "POST", f"/comparisons/{_seg(comparison_id)}/cancel"
        )
        return _console_dict(reply)

    async def delete_comparison(self, tenant: Tenant, comparison_id: str) -> None:
        scope, _ = await self._locate(tenant, comparison_id)
        reply = await self._control(scope).raw(
            "DELETE", f"/comparisons/{_seg(comparison_id)}"
        )
        _require(reply, _SILENT)

    async def download_report(
        self, tenant: Tenant, comparison_id: str
    ) -> tuple[bytes, dict[str, str]]:
        """The comparison's .docx and the headers it came with."""
        console = await self._console(tenant, comparison_id)
        reply = await console.download(
            f"/console/comparisons/{_seg(comparison_id)}/report.docx"
        )
        _require(reply, _SILENT)
        return reply.data or b"", reply.headers

    async def stream_export(
        self, tenant: Tenant, comparison_id: str
    ) -> tuple[AsyncIterator[bytes], dict[str, str]]:
        """The comparison's Excel export as it arrives."""
        console = await self._console(tenant, comparison_id)
        reply = await console.stream(
            f"/console/comparisons/{_seg(comparison_id)}/export.xlsx"
        )
        _require(reply, _SILENT)
        return cast(AsyncIterator[bytes], reply.data), reply.headers

    # --- helpers -----------------------------------------------------------

    def _control(self, scope: Scope) -> BenchmarkClient:
        return self.benchmarks._client(scope.connection)

    async def _gather(self, tenant: Tenant, path: str) -> list[tuple[Scope, list[Any]]]:
        """``path``'s list from every benchmark measuring this Space; a
        benchmark that does not answer is left out unless none answers."""
        answered: list[tuple[Scope, list[Any]]] = []
        failed: Reply | None = None
        for scope in await self.scopes(tenant):
            reply = await self._control(scope).raw("GET", path)
            if reply.ok and isinstance(reply.data, list):
                answered.append((scope, reply.data))
            elif failed is None:
                failed = reply
        if failed is not None and not answered:
            _require(failed, _SILENT, keep_status=False)
        return answered

    async def _scope_for(self, tenant: Tenant, connection_id: UUID | None) -> Scope:
        scopes = await self.scopes(tenant)
        if connection_id is not None:
            scopes = [s for s in scopes if s.connection.id == connection_id]
        elif len(scopes) > 1:
            default = await self.benchmarks.connections.default_for(tenant.id)
            scopes = [s for s in scopes if default and s.connection.id == default.id]
        if not scopes:
            raise HTTPException(
                status_code=409,
                detail="No benchmark measures an endpoint of this Space",
            )
        return scopes[0]

    async def _locate(
        self, tenant: Tenant, comparison_id: str
    ) -> tuple[Scope, dict[str, Any]]:
        """The benchmark holding the comparison, and the comparison; 404 unless
        it searched one of this Space's endpoints."""
        for scope in await self.scopes(tenant):
            reply = await self._control(scope).raw(
                "GET", f"/comparisons/{_seg(comparison_id)}"
            )
            if reply.status == 404:
                continue
            _require(reply, _SILENT)
            view = reply.data if isinstance(reply.data, dict) else {}
            if scope.owns(_keys(view)):
                return scope, view
        raise HTTPException(status_code=404, detail="Comparison not found")

    async def _console(self, tenant: Tenant, comparison_id: str) -> BenchmarkClient:
        """A console session of the first of the comparison's endpoints here."""
        scope, view = await self._locate(tenant, comparison_id)
        slug = next(t for t in _keys(view) if t in scope.endpoints)
        return await self.benchmarks._console(tenant, slug)


def _keys(view: dict[str, Any]) -> list[str]:
    """The target keys of a comparison as the benchmark gives it."""
    return [
        str(t.get("target"))
        for t in view.get("targets") or []
        if isinstance(t, dict) and t.get("target")
    ]
