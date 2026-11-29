"""Search quality: test sets and comparisons across the Space's endpoints.

Covered: lists kept to what touches this Space's endpoints, creation checked
against the measured endpoints, a comparison of another Space hidden, figures
on the control key and texts and downloads on a console session.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from syft_space.components.benchmarks.client import Reply
from syft_space.components.benchmarks.entities import (
    BenchmarkConnection,
    BenchmarkTarget,
)
from syft_space.components.benchmarks.handlers import BenchmarkHandler
from syft_space.components.benchmarks.search_quality import SearchQuality
from syft_space.components.benchmarks.search_quality_routes import (
    build_search_quality_routes,
)
from syft_space.components.tenants.dependency import get_tenant_dependency

from .conftest import make_settings_repo

TENANT = SimpleNamespace(id=uuid4(), name="default")
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _comparison(cid: str, *targets: str, created: str = "2026-11-20") -> dict:
    return {
        "id": cid,
        "name": cid,
        "created_at": created,
        "targets": [{"target": t} for t in targets],
        "job": {"state": "succeeded"},
    }


class _Benchmark:
    """The benchmark: control routes on key ``k``, console routes on ``t``."""

    def __init__(self, token: str | None, calls: list) -> None:
        self.token = token
        self.calls = calls
        self.comparisons = {
            "c-own": _comparison("c-own", "kb", "kb-e5", created="2026-11-21"),
            "c-other": _comparison("c-other", "someone-else"),
            "c-mixed": _comparison("c-mixed", "someone-else", "kb"),
        }

    async def mint_session(self, key: str) -> Reply:
        self.calls.append((self.token, "SESSION", key, None, None))
        return Reply(ok=True, data={"token": "t"})

    async def raw(
        self, method: str, path: str, *, body: Any = None, params: Any = None
    ) -> Reply:
        self.calls.append((self.token, method, path, body, params))
        if path == "/test-sets":
            return Reply(
                ok=True,
                data=[
                    {"id": "s-own", "source": {"targets": ["kb"]}},
                    {"id": "s-imported", "source": {"imported": {"from": "x"}}},
                    {"id": "s-other", "source": {"targets": ["someone-else"]}},
                ],
            )
        if path == "/test-sets/import":
            return Reply(ok=True, status=200, data={"id": "s-again"})
        if path == "/comparisons" and method == "GET":
            return Reply(ok=True, data=list(self.comparisons.values()))
        if path == "/comparisons" and method == "POST":
            return Reply(ok=True, status=202, data={"id": "c-new", "job": {}})
        if path.startswith("/comparisons/") and path.count("/") == 2:
            cid = path.rsplit("/", 1)[1]
            if method == "DELETE":
                return Reply(ok=True, status=204)
            found = self.comparisons.get(cid)
            if found is None:
                return Reply(ok=False, status=404, detail=f"no search comparison {cid}")
            return Reply(ok=True, data={**found, "summary": {"targets": []}})
        if path.endswith("/cancel"):
            return Reply(ok=False, status=409, detail="has already finished")
        return Reply(ok=True, data={"items": [], "path": path})

    async def download(self, path: str, *, params: Any = None) -> Reply:
        self.calls.append((self.token, "GET", path, None, None))
        return Reply(
            ok=True,
            data=b"PK-docx",
            headers={
                "content-type": DOCX,
                "content-disposition": 'attachment; filename="kb-search-quality.docx"',
            },
        )

    async def stream(self, path: str, *, params: Any = None) -> Reply:
        self.calls.append((self.token, "GET", path, None, None))

        async def body() -> AsyncIterator[bytes]:
            yield b"PK-xlsx"

        return Reply(ok=True, data=body(), headers={"content-type": XLSX})


def _setup() -> tuple[TestClient, list]:
    calls: list = []
    connection = BenchmarkConnection(
        tenant_id=TENANT.id, name="local", url="http://benchmark:8200", token="k"
    )
    endpoints = {
        slug: SimpleNamespace(id=uuid4(), slug=slug, name=name)
        for slug, name in (("kb", "Support KB"), ("kb-e5", "KB on e5"))
    }
    unmeasured = SimpleNamespace(id=uuid4(), slug="docs", name="Docs")
    targets = [
        BenchmarkTarget(tenant_id=TENANT.id, endpoint_id=e.id)
        for e in endpoints.values()
    ]

    connections = AsyncMock()
    connections.get = AsyncMock(return_value=connection)
    connections.default_for = AsyncMock(return_value=connection)
    target_repo = AsyncMock()
    target_repo.list_for_tenant = AsyncMock(return_value=targets)
    target_repo.for_endpoint = AsyncMock(
        side_effect=lambda eid: next(t for t in targets if t.endpoint_id == eid)
    )
    endpoint_repo = AsyncMock()
    endpoint_repo.get_all = AsyncMock(return_value=[*endpoints.values(), unmeasured])
    endpoint_repo.get_by_slug = AsyncMock(
        side_effect=lambda slug, _tenant: endpoints.get(slug)
    )

    handler = BenchmarkHandler(
        connection_repository=connections,
        target_repository=target_repo,
        endpoint_repository=endpoint_repo,
        dataset_repository=AsyncMock(),
        dataset_registry=SimpleNamespace(),  # type: ignore[arg-type]
        settings_repository=make_settings_repo(),
        client_factory=lambda url, token: _Benchmark(token, calls),  # type: ignore[arg-type,return-value]
    )
    app = FastAPI()
    app.include_router(
        build_search_quality_routes(SearchQuality(handler)), prefix="/benchmarks"
    )
    app.dependency_overrides[get_tenant_dependency] = lambda: TENANT
    return TestClient(app), calls


def test_measured_endpoints_name_their_benchmark() -> None:
    client, _ = _setup()
    rows = client.get("/benchmarks/measured-endpoints").json()
    assert [(r["slug"], r["name"], r["connection_name"]) for r in rows] == [
        ("kb", "Support KB", "local"),
        ("kb-e5", "KB on e5", "local"),
    ]


def test_test_sets_are_this_spaces_and_imported_ones() -> None:
    client, calls = _setup()
    rows = client.get("/benchmarks/test-sets").json()
    assert [r["id"] for r in rows] == ["s-own", "s-imported"]
    assert all(r["connection_id"] for r in rows)
    assert calls[-1][:3] == ("k", "GET", "/test-sets")


def test_an_import_passes_the_document_and_the_benchmarks_status() -> None:
    client, calls = _setup()
    resp = client.post(
        "/benchmarks/test-sets/import", json={"document": {"format": "x"}}
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == "s-again"
    assert calls[-1][:4] == (
        "k",
        "POST",
        "/test-sets/import",
        {"document": {"format": "x"}, "name": ""},
    )


def test_the_list_keeps_comparisons_touching_this_space_newest_first() -> None:
    client, _ = _setup()
    rows = client.get("/benchmarks/comparisons").json()
    assert [r["id"] for r in rows] == ["c-own", "c-mixed"]


def test_creation_checks_the_endpoints_and_keeps_their_order() -> None:
    client, calls = _setup()
    body = {"test_set_id": "s-own", "targets": ["kb-e5", "kb"], "name": "trial"}
    made = client.post("/benchmarks/comparisons", json=body)
    assert made.status_code == 202
    assert made.json()["id"] == "c-new"
    assert calls[-1][:4] == ("k", "POST", "/comparisons", {**body, "notes": ""})

    refused = client.post(
        "/benchmarks/comparisons", json={"test_set_id": "s", "targets": ["kb", "docs"]}
    )
    assert refused.status_code == 422
    assert "docs" in refused.json()["detail"]


def test_another_spaces_comparison_is_not_found() -> None:
    client, _ = _setup()
    assert client.get("/benchmarks/comparisons/c-other").status_code == 404
    assert client.get("/benchmarks/comparisons/missing").status_code == 404
    assert client.get("/benchmarks/comparisons/c-other/report.docx").status_code == 404
    assert client.get("/benchmarks/comparisons/c-own").json()["id"] == "c-own"


def test_figures_go_on_the_key_and_texts_on_a_session() -> None:
    client, calls = _setup()

    client.get("/benchmarks/comparisons/c-own/questions", params={"returned": "true"})
    assert calls[-1][:5] == (
        "k",
        "GET",
        "/comparisons/c-own/questions",
        None,
        {"returned": "true"},
    )

    texts = client.get("/benchmarks/comparisons/c-mixed/texts").json()
    assert texts["path"] == "/console/comparisons/c-mixed/questions"
    # The session is of this Space's endpoint, never the other Space's.
    assert ("k", "SESSION", "kb", None, None) in calls
    assert calls[-1][0] == "t"


def test_the_downloads_arrive_with_their_name_and_type() -> None:
    client, calls = _setup()
    docx = client.get("/benchmarks/comparisons/c-own/report.docx")
    assert docx.status_code == 200 and docx.content == b"PK-docx"
    assert docx.headers["content-type"] == DOCX
    assert "kb-search-quality.docx" in docx.headers["content-disposition"]
    assert calls[-1][:3] == ("t", "GET", "/console/comparisons/c-own/report.docx")

    xlsx = client.get("/benchmarks/comparisons/c-own/export.xlsx")
    assert xlsx.content == b"PK-xlsx"
    assert calls[-1][:3] == ("t", "GET", "/console/comparisons/c-own/export.xlsx")


def test_cancel_and_delete_reach_the_benchmark_and_pass_refusals_on() -> None:
    client, calls = _setup()
    refused = client.post("/benchmarks/comparisons/c-own/cancel")
    assert (refused.status_code, refused.json()["detail"]) == (
        409,
        "has already finished",
    )
    assert client.delete("/benchmarks/comparisons/c-own").status_code == 204
    assert calls[-1][:3] == ("k", "DELETE", "/comparisons/c-own")
