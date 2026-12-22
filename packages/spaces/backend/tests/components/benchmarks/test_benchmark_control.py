"""Benchmark connections, targets, runs and the console proxy."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from syft_space.components.benchmarks.client import Reply
from syft_space.components.benchmarks.entities import (
    BenchmarkConnection,
    BenchmarkTarget,
)
from syft_space.components.benchmarks.handlers import BenchmarkHandler
from syft_space.components.benchmarks.schemas import (
    ConnectionRequest,
    ProviderUrls,
    RunRequest,
    TargetRequest,
)

from .conftest import make_settings_repo

TENANT = SimpleNamespace(id=uuid4(), name="default")
ENDPOINT_ID = uuid4()
DATASET_ID = uuid4()


def _endpoint(**overrides: object) -> SimpleNamespace:
    body = {
        "id": ENDPOINT_ID,
        "slug": "support-kb",
        "name": "Support KB",
        "dataset_id": DATASET_ID,
    }
    body.update(overrides)
    return SimpleNamespace(**body)


def _connection(**overrides: object) -> BenchmarkConnection:
    body = {
        "tenant_id": TENANT.id,
        "name": "Local benchmark",
        "url": "http://benchmark:8200",
        "token": "secret",
        "space_url": "http://space:8081",
        "chroma_host": "space",
        "chroma_port": 8100,
        "is_default": True,
        "is_active": True,
    }
    body.update(overrides)
    return BenchmarkConnection(**body)


class _Client:
    """A benchmark that answers, and remembers what it was told."""

    def __init__(self, reachable: bool = True) -> None:
        self.reachable = reachable
        self.targets: dict[str, dict] = {}
        self.runs: list[tuple[str, dict]] = []
        self.known_jobs: list[dict] = []
        self.known_next_run: str | None = None
        self.snapshots = 0
        self.settings_values: dict[str, object] = {}
        self.credentials: dict[str, str] = {}
        self.provider: dict[str, object] = {}
        self.console_calls: list[tuple[str, str, object, dict]] = []

    async def snapshot(self) -> SimpleNamespace:
        self.snapshots += 1
        return SimpleNamespace(
            reachable=self.reachable,
            detail="" if self.reachable else "benchmark is not answering",
            capabilities={"arms": ["closed_book"]} if self.reachable else {},
            defaults={"probe": {"retrieval_top_k": 5}} if self.reachable else {},
        )

    async def put_target(self, key: str, spec: dict) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        self.targets[key] = spec
        return Reply(ok=True, data=spec)

    async def start_run(self, key: str, request: dict) -> Reply:
        self.runs.append((key, request))
        return Reply(
            ok=True, data={"id": "job-1", "state": "queued", "phase": "pending"}
        )

    async def target(self, key: str) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(
            ok=True,
            data={**self.targets.get(key, {}), "next_run_at": self.known_next_run},
        )

    async def window(self, key: str, days: int | None = None) -> Reply:
        self.window_asks = (key, days)
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(
            ok=True,
            data={"count": 4, "undated": 1, "total": 9, "window_days": days or 1},
        )

    async def jobs(self, key: str) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(ok=True, data=list(self.known_jobs))

    async def cancel(self, job_id: str) -> Reply:
        return Reply(
            ok=True, data={"id": job_id, "state": "cancelled", "phase": "done"}
        )

    async def models(self, query: dict) -> Reply:
        self.asked_for_models = query
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(
            ok=True,
            data={
                "models": [{"id": "anthropic/claude-sonnet-5", "name": "Sonnet"}],
                "vendors": ["anthropic"],
                "pins": {
                    "~anthropic/claude-sonnet-latest": "anthropic/claude-sonnet-5"
                },
                "fetched": {"openrouter": "2026-09-20T11:02:57+00:00"},
                "total": 1,
            },
        )

    async def refresh_models(self) -> Reply:
        if not self.reachable:
            return Reply(
                ok=False,
                status=403,
                detail="calls outside are not allowed: add openrouter.ai to "
                "external_hosts",
            )
        return Reply(ok=True, data={"models": [], "total": 0})

    async def mint_session(self, key: str) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(
            ok=True,
            data={"token": f"token-for-{key}", "expires_at": "2026-09-24T18:00:00Z"},
        )

    async def get_settings(self) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(ok=True, data={"values": dict(self.settings_values)})

    async def capabilities(self) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(ok=True, data={"provider": dict(self.provider)})

    async def patch_settings(self, changes: dict) -> Reply:
        """The benchmark's merge: a value sets an override, ``None`` removes it."""
        if not self.reachable:
            return Reply(ok=False, detail="down")
        for field, value in changes.items():
            if value is None:
                self.settings_values.pop(field, None)
            else:
                self.settings_values[field] = value
        return Reply(ok=True, data={"values": dict(self.settings_values)})

    async def list_credentials(self) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        return Reply(
            ok=True,
            data=[
                {"name": name, "updated_at": "2026-09-24T18:00:00Z"}
                for name in self.credentials
            ],
        )

    async def put_credential(self, name: str, value: str) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        self.credentials[name] = value
        return Reply(ok=True)

    async def delete_credential(self, name: str) -> Reply:
        if not self.reachable:
            return Reply(ok=False, detail="down")
        self.credentials.pop(name, None)
        return Reply(ok=True)

    async def raw(
        self, method: str, path: str, *, body: object = None, params: dict | None = None
    ) -> Reply:
        self.console_calls.append((method, path, body, params or {}))
        if not self.reachable:
            return Reply(ok=False, detail="down")
        if method == "GET" and path == "/console/results":
            return Reply(ok=True, data={"items": [], "total": 0})
        if method == "DELETE":
            return Reply(ok=True, data=None)
        return Reply(ok=True, data={"ok": True})


def _handler(
    client: _Client | None = None,
    connections: list[BenchmarkConnection] | None = None,
    target: BenchmarkTarget | None = None,
    endpoint: SimpleNamespace | None = None,
    settings_repo: AsyncMock | None = None,
) -> tuple[BenchmarkHandler, _Client]:
    rows = connections if connections is not None else []
    talker = client or _Client()

    connection_repo = AsyncMock()
    connection_repo.list_for_tenant = AsyncMock(return_value=rows)
    connection_repo.get = AsyncMock(return_value=rows[0] if rows else None)
    connection_repo.default_for = AsyncMock(return_value=rows[0] if rows else None)
    connection_repo.create = AsyncMock(side_effect=lambda row: row)
    connection_repo.update = AsyncMock(side_effect=lambda row: row)
    connection_repo.delete = AsyncMock(return_value=True)
    connection_repo.clear_default = AsyncMock()

    target_repo = AsyncMock()
    target_repo.for_endpoint = AsyncMock(return_value=target)
    target_repo.list_for_connection = AsyncMock(return_value=[target] if target else [])
    target_repo.count_by_connection = AsyncMock(return_value={})
    target_repo.create = AsyncMock(side_effect=lambda row: row)
    target_repo.update = AsyncMock(side_effect=lambda row: row)
    target_repo.delete = AsyncMock(return_value=True)
    target_repo.remember_job = AsyncMock()

    endpoint_repo = AsyncMock()
    endpoint_repo.get_by_slug = AsyncMock(return_value=endpoint or _endpoint())
    endpoint_repo.get_by_id = AsyncMock(return_value=endpoint or _endpoint())

    dataset_repo = AsyncMock()
    dataset_repo.get_by_id = AsyncMock(
        return_value=SimpleNamespace(dtype="blogspot_chromadb", configuration={})
    )
    registry = SimpleNamespace(
        get_dataset_type=lambda dtype: (
            lambda config: SimpleNamespace(collection_name="Collection_support_kb")
        )
    )

    handler = BenchmarkHandler(
        connection_repository=connection_repo,
        target_repository=target_repo,
        endpoint_repository=endpoint_repo,
        dataset_repository=dataset_repo,
        dataset_registry=registry,  # type: ignore[arg-type]
        settings_repository=settings_repo or make_settings_repo(),
        client_factory=lambda url, token: talker,  # type: ignore[arg-type,return-value]
    )
    return handler, talker


# --- connections ------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_first_benchmark_becomes_the_default_without_being_asked() -> None:
    """The first connection becomes the default."""
    handler, _ = _handler()
    await handler.connect(
        TENANT, ConnectionRequest(name="Local", url="http://benchmark:8200")
    )
    stored = handler.connections.create.await_args.args[0]  # type: ignore[attr-defined]
    assert stored.is_default is True


@pytest.mark.asyncio
async def test_the_control_key_never_comes_back_out() -> None:
    """The response says whether a key is set, never the key."""
    handler, _ = _handler(connections=[_connection()])
    view = (await handler.list_connections(TENANT))[0]
    assert view.has_token is True
    assert "secret" not in view.model_dump_json()


@pytest.mark.asyncio
async def test_renaming_a_connection_does_not_revoke_its_key() -> None:
    """An update without a token keeps the stored one."""
    row = _connection()
    handler, _ = _handler(connections=[row])
    await handler.update_connection(
        TENANT,
        row.id,
        ConnectionRequest(name="Renamed", url=row.url, space_url=row.space_url),
    )
    assert row.token == "secret"


@pytest.mark.asyncio
async def test_a_benchmark_that_is_down_still_connects_and_says_why() -> None:
    """An unreachable benchmark is reported, not raised."""
    handler, _ = _handler(client=_Client(reachable=False))
    made = await handler.connect(
        TENANT, ConnectionRequest(name="Local", url="http://benchmark:8200")
    )
    assert made.reachable is False
    assert made.detail


@pytest.mark.asyncio
async def test_editing_a_connection_re_pushes_every_endpoint_it_measures() -> None:
    """An edited connection re-pushes its targets, which carry its details."""
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        probe={"retrieval_top_k": 9},
    )
    handler, client = _handler(connections=[row], target=target)
    await handler.update_connection(
        TENANT,
        row.id,
        ConnectionRequest(name=row.name, url=row.url, space_url="http://moved:8081"),
    )
    handler.targets.list_for_connection.assert_awaited_with(row.id)  # type: ignore[attr-defined]
    assert client.targets["support-kb"]["url"] == "http://moved:8081"
    assert client.targets["support-kb"]["probe"] == {"retrieval_top_k": 9}


@pytest.mark.asyncio
async def test_the_connection_list_counts_its_endpoints_in_one_query() -> None:
    row = _connection()
    handler, _ = _handler(connections=[row])
    handler.targets.count_by_connection = AsyncMock(return_value={row.id: 3})  # type: ignore[attr-defined]

    [view] = await handler.list_connections(TENANT)

    assert view.endpoints == 3
    handler.targets.count_by_connection.assert_awaited_once_with(TENANT.id)  # type: ignore[attr-defined]


# --- targets ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_endpoint_nobody_opted_in_is_not_measured_rather_than_zero() -> None:
    """An endpoint without a target reports ``measured: false``."""
    handler, _ = _handler(connections=[_connection()])
    view = await handler.get_target(TENANT, "support-kb")
    assert view.measured is False


@pytest.mark.asyncio
async def test_the_probe_reaches_the_benchmark_as_set_on_the_endpoint() -> None:
    """Only the fields set on the endpoint are pushed; the rest are the benchmark's."""
    handler, client = _handler(connections=[_connection()])
    await handler.save_target(
        TENANT, "support-kb", TargetRequest(probe={"retrieval_top_k": 11})
    )
    assert client.targets["support-kb"]["probe"] == {"retrieval_top_k": 11}


@pytest.mark.asyncio
async def test_the_collection_is_resolved_rather_than_typed() -> None:
    """The collection is resolved from the endpoint's dataset."""
    handler, client = _handler(connections=[_connection()])
    await handler.save_target(TENANT, "support-kb", TargetRequest())
    assert client.targets["support-kb"]["collection"] == "Collection_support_kb"


@pytest.mark.asyncio
async def test_a_collection_named_by_hand_wins_over_the_resolved_one() -> None:
    """An explicit collection overrides the resolved one."""
    handler, client = _handler(connections=[_connection()])
    await handler.save_target(
        TENANT, "support-kb", TargetRequest(collection="Collection_legacy")
    )
    assert client.targets["support-kb"]["collection"] == "Collection_legacy"


@pytest.mark.asyncio
async def test_a_benchmark_that_is_down_does_not_block_saving() -> None:
    """A target is saved while the benchmark is down."""
    handler, _ = _handler(client=_Client(reachable=False), connections=[_connection()])
    await handler.save_target(TENANT, "support-kb", TargetRequest())
    handler.targets.create.assert_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_measuring_needs_a_benchmark_to_be_connected_first() -> None:
    """Saving a target with no connection is refused with a reason."""
    handler, _ = _handler(connections=[])
    with pytest.raises(HTTPException) as refused:
        await handler.save_target(TENANT, "support-kb", TargetRequest())
    assert refused.value.status_code == 409
    assert "Connect one" in refused.value.detail


# --- runs -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_paused_endpoint_is_not_measured_on_request_either() -> None:
    """A paused target cannot be run."""
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        enabled=False,
    )
    handler, _ = _handler(connections=[row], target=target)
    with pytest.raises(HTTPException) as refused:
        await handler.start_run(TENANT, "support-kb", RunRequest())
    assert refused.value.status_code == 409


@pytest.mark.asyncio
async def test_a_run_is_started_against_settings_the_benchmark_has_been_told() -> None:
    """Settings are pushed before a run starts."""
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        probe={"retrieval_top_k": 5},
    )
    handler, client = _handler(connections=[row], target=target)
    await handler.start_run(TENANT, "support-kb", RunRequest(limit=2))
    assert client.targets["support-kb"]["probe"] == {"retrieval_top_k": 5}
    assert client.runs == [("support-kb", {"limit": 2, "defer_judging": False})]


@pytest.mark.asyncio
async def test_the_endpoint_instrument_round_trips_through_get_target() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        instrument={"judge_model": "gpt-4o"},
    )
    handler, _ = _handler(connections=[row], target=target)
    view = await handler.get_target(TENANT, "support-kb")
    assert view.instrument == {"judge_model": "gpt-4o"}


@pytest.mark.asyncio
async def test_the_endpoint_page_gets_the_connections_capabilities_too() -> None:
    """The target response carries the connection's capabilities."""
    # A recent checked_at keeps _if_stale from refreshing the capabilities.
    row = _connection(
        capabilities={"generators": ["mcq", "qa"]},
        checked_at=datetime.now(timezone.utc),
    )
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, _ = _handler(connections=[row], target=target)
    view = await handler.get_target(TENANT, "support-kb")
    assert view.capabilities["generators"] == ["mcq", "qa"]


# --- memory of the last run --------------------------------------------------


@pytest.mark.asyncio
async def test_a_benchmark_that_is_down_does_not_erase_the_last_run() -> None:
    """While the benchmark is down, the remembered job is shown."""
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        last_job={"id": "old", "state": "succeeded", "phase": "done"},
    )
    handler, _ = _handler(
        client=_Client(reachable=False), connections=[row], target=target
    )
    jobs = await handler.list_jobs(TENANT, "support-kb")
    assert [job.id for job in jobs] == ["old"]


@pytest.mark.asyncio
async def test_a_job_carries_its_progress_plan() -> None:
    plan = {"questions": 30, "models": ["a/m"], "passes": 2, "steps": 60}
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        last_job={
            "id": "live",
            "state": "running",
            "phase": "evaluate",
            "progress_plan": plan,
        },
    )
    handler, _ = _handler(
        client=_Client(reachable=False), connections=[row], target=target
    )
    [job] = await handler.list_jobs(TENANT, "support-kb")
    assert job.model_dump(mode="json")["progress_plan"] == plan


@pytest.mark.asyncio
async def test_a_job_carries_its_documents() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)
    client.known_jobs = [
        {
            "id": "scoped",
            "state": "succeeded",
            "phase": "done",
            "documents": 2,
            "documents_missing": ["/root/documents/b.md"],
        },
        {"id": "plain", "state": "succeeded", "phase": "done"},
    ]
    scoped, plain = await handler.list_jobs(TENANT, "support-kb")
    assert scoped.documents == 2
    assert scoped.documents_missing == ["/root/documents/b.md"]
    assert plain.documents is None
    assert plain.documents_missing is None


@pytest.mark.asyncio
async def test_a_partial_job_carries_its_failed_passes() -> None:
    """A job that finished with errors says which model's pass failed."""
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)
    problem = {
        "model": "vendor/m",
        "arm": "model_with_context",
        "block": "direct",
        "reason": "UntranslatableCharacter",
        "expected": 92,
        "recorded": 58,
    }
    client.known_jobs = [
        {
            "id": "partial",
            "state": "partial",
            "phase": "done",
            "pass_problems": [problem],
        },
        {"id": "plain", "state": "succeeded", "phase": "done"},
    ]
    partial, plain = await handler.list_jobs(TENANT, "support-kb")
    assert partial.state == "partial"
    assert partial.model_dump(mode="json")["pass_problems"] == [problem]
    assert plain.pass_problems == []


@pytest.mark.asyncio
async def test_a_run_the_benchmark_has_forgotten_leaves_the_page_too() -> None:
    """An empty job list clears the remembered job."""
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        last_job={"id": "old", "state": "succeeded", "phase": "done"},
    )
    handler, _ = _handler(connections=[row], target=target)
    assert await handler.list_jobs(TENANT, "support-kb") == []
    handler.targets.remember_job.assert_awaited_with(target.id, None)  # type: ignore[attr-defined]


# --- the schedule ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_schedule_set_here_reaches_the_benchmark() -> None:
    """The schedule is pushed to the benchmark, which runs it."""
    handler, client = _handler(connections=[_connection()], endpoint=_endpoint())
    await handler.save_target(
        TENANT,
        "support-kb",
        TargetRequest(enabled=True, schedule="24h", schedule_at="03:00"),
    )
    spec = client.targets["support-kb"]
    assert spec["schedule"] == "24h"
    assert spec["schedule_at"] == "03:00"


@pytest.mark.asyncio
async def test_when_it_next_runs_is_asked_of_the_benchmark_not_invented_here() -> None:
    """``next_run_at`` comes from the benchmark."""
    client = _Client()
    client.known_next_run = "2026-09-18T03:00:00Z"
    handler, _ = _handler(
        client=client,
        connections=[_connection()],
        endpoint=_endpoint(),
        target=BenchmarkTarget(
            tenant_id=TENANT.id,
            endpoint_id=ENDPOINT_ID,
            enabled=True,
            schedule="24h",
            schedule_at="03:00",
        ),
    )
    out = await handler.get_target(TENANT, "support-kb")
    assert out.next_run_at is not None
    assert out.next_run_at.hour == 3
    assert out.next_run_at.tzinfo is not None


@pytest.mark.asyncio
async def test_a_benchmark_that_cannot_answer_leaves_the_moment_empty() -> None:
    """Without an answer from the benchmark, ``next_run_at`` is empty."""
    handler, _ = _handler(
        client=_Client(reachable=False),
        connections=[_connection()],
        endpoint=_endpoint(),
        target=BenchmarkTarget(
            tenant_id=TENANT.id,
            endpoint_id=ENDPOINT_ID,
            enabled=True,
            schedule="24h",
            schedule_at="03:00",
        ),
    )
    out = await handler.get_target(TENANT, "support-kb")
    assert out.schedule == "24h"
    assert out.next_run_at is None


# --- the model catalogue ----------------------------------------------------


@pytest.mark.asyncio
async def test_the_catalogue_is_passed_through_unshaped() -> None:
    """The model catalogue is passed through unchanged."""
    connection = _connection()
    handler, client = _handler(connections=[connection])

    out = await handler.models(TENANT, connection.id, {"q": "claude", "limit": 0})

    assert out["models"][0]["id"] == "anthropic/claude-sonnet-5"
    assert out["pins"]
    assert out["fetched"]["openrouter"]
    assert client.asked_for_models["q"] == "claude"


def test_the_picker_filters_reach_the_benchmark() -> None:
    """Catalogue filters are forwarded to the benchmark."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from syft_space.components.benchmarks.routes import build_benchmark_routes
    from syft_space.components.tenants.dependency import get_tenant_dependency

    connection = _connection()
    handler, client = _handler(connections=[connection])
    app = FastAPI()
    app.include_router(build_benchmark_routes(handler))
    app.dependency_overrides[get_tenant_dependency] = lambda: TENANT

    answer = TestClient(app).get(
        f"/benchmarks/connections/{connection.id}/models",
        params={"web_search": "any", "lacks": "temperature"},
    )

    assert answer.status_code == 200, answer.text
    assert client.asked_for_models["web_search"] == "any"
    assert client.asked_for_models["lacks"] == "temperature"


@pytest.mark.asyncio
async def test_a_benchmark_that_is_down_does_not_look_like_an_empty_catalogue() -> None:
    """A failed catalogue call is an error, not an empty list."""
    connection = _connection()
    handler, _ = _handler(client=_Client(reachable=False), connections=[connection])

    with pytest.raises(HTTPException) as refusal:
        await handler.models(TENANT, connection.id, {})

    assert refusal.value.status_code == 502


@pytest.mark.asyncio
async def test_a_refused_refresh_keeps_the_benchmarks_own_words() -> None:
    """A refused refresh keeps the benchmark's status and detail."""
    connection = _connection()
    handler, _ = _handler(client=_Client(reachable=False), connections=[connection])

    with pytest.raises(HTTPException) as refusal:
        await handler.refresh_models(TENANT, connection.id)

    assert refusal.value.status_code == 403
    assert "external_hosts" in refusal.value.detail


# --- keeping the benchmark's description current ----------------------------


@pytest.mark.asyncio
async def test_a_stale_description_is_refreshed_when_the_page_opens() -> None:
    """An expired self-description is refreshed."""
    from datetime import datetime, timedelta, timezone

    stale = _connection(
        capabilities={"arms": []},
        checked_at=datetime.now(timezone.utc) - timedelta(days=2),
    )
    handler, client = _handler(connections=[stale])

    listed = await handler.list_connections(TENANT)

    assert client.snapshots == 1
    assert listed[0].capabilities == {"arms": ["closed_book"]}


@pytest.mark.asyncio
async def test_a_fresh_description_is_not_asked_for_again() -> None:
    """A fresh self-description is not refetched."""
    from datetime import datetime, timezone

    fresh = _connection(
        capabilities={"arms": ["mcq"]},
        checked_at=datetime.now(timezone.utc),
    )
    handler, client = _handler(connections=[fresh])

    await handler.list_connections(TENANT)

    assert client.snapshots == 0


@pytest.mark.asyncio
async def test_a_naive_timestamp_does_not_take_the_page_down() -> None:
    """A naive ``checked_at`` from SQLite is read as UTC."""
    from datetime import datetime, timezone

    naive = _connection(
        capabilities={"arms": ["mcq"]},
        checked_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    handler, client = _handler(connections=[naive])

    listed = await handler.list_connections(TENANT)

    assert client.snapshots == 0, "a moment written minutes ago is not stale"
    assert listed[0].capabilities == {"arms": ["mcq"]}


@pytest.mark.asyncio
async def test_a_benchmark_that_is_down_leaves_the_page_standing() -> None:
    """A failed refresh keeps the cached description."""
    stale = _connection(capabilities={"arms": ["mcq"]})
    handler, _ = _handler(client=_Client(reachable=False), connections=[stale])

    listed = await handler.list_connections(TENANT)

    assert listed[0].capabilities == {"arms": ["mcq"]}
    assert listed[0].reachable is False


# --- the model providers ------------------------------------------------------


@pytest.mark.asyncio
async def test_the_provider_view_pairs_the_url_override_with_the_key_presence() -> None:
    row = _connection(defaults={"subject_url": "http://localhost:11434"})
    client = _Client()
    client.settings_values = {"subject_url": "https://openrouter.ai/api/v1"}
    client.credentials = {"subject_key": "sealed-already"}
    handler, _ = _handler(client=client, connections=[row])

    view = await handler.get_provider(TENANT, row.id)

    assert view.subject.url == "https://openrouter.ai/api/v1"
    assert view.subject.url_default == "http://localhost:11434"
    assert view.subject.key_set is True
    assert view.generator.key_set is False


@pytest.mark.asyncio
async def test_unreadable_keys_are_reported_as_unknown_not_absent() -> None:
    """Settings answer but the key list does not: no role claims "no key"."""

    class _KeysDown(_Client):
        async def list_credentials(self) -> Reply:
            return Reply(ok=False, detail="refused")

    row = _connection()
    client = _KeysDown()
    client.settings_values = {"subject_url": "https://openrouter.ai/api/v1"}
    client.credentials = {"subject_key": "sealed-already"}
    handler, _ = _handler(client=client, connections=[row])

    view = await handler.get_provider(TENANT, row.id)

    assert view.subject.url == "https://openrouter.ai/api/v1"
    assert view.subject.key_set is None
    assert view.generator.key_set is None
    assert view.subject.key_updated_at is None


@pytest.mark.asyncio
async def test_each_role_carries_the_benchmarks_locality() -> None:
    """Whether a role stays inside is the benchmark's call, passed through."""
    row = _connection()
    client = _Client()
    client.provider = {
        "local": True,
        "roles": [
            {"role": "generator", "local": True},
            {"role": "subject", "local": False},
        ],
    }
    handler, _ = _handler(client=client, connections=[row])

    view = await handler.get_provider(TENANT, row.id)

    assert view.shared.local is True
    assert view.generator.local is True
    assert view.subject.local is False
    assert view.judge.local is None, "a role the benchmark did not report"


@pytest.mark.asyncio
async def test_saving_provider_urls_reaches_the_benchmarks_settings() -> None:
    row = _connection()
    handler, client = _handler(connections=[row])

    await handler.save_provider(
        TENANT, row.id, ProviderUrls(subject_url="https://openrouter.ai/api/v1")
    )

    assert client.settings_values["subject_url"] == "https://openrouter.ai/api/v1"


@pytest.mark.asyncio
async def test_other_overrides_survive_a_provider_save() -> None:
    """The addresses form owns only the URL fields; models and thresholds stay."""
    row = _connection()
    handler, client = _handler(connections=[row])
    client.settings_values = {
        "judge_model": "google/gemini-2.5-pro",
        "retrieval_top_k": 8,
        "subject_url": "https://openrouter.ai/api/v1",
    }

    await handler.save_provider(
        TENANT, row.id, ProviderUrls(subject_url="https://openrouter.ai/api/v1")
    )

    assert client.settings_values == {
        "judge_model": "google/gemini-2.5-pro",
        "retrieval_top_k": 8,
        "subject_url": "https://openrouter.ai/api/v1",
    }


@pytest.mark.asyncio
async def test_a_blank_address_removes_the_override() -> None:
    """A blank shared default goes back to the benchmark's, never to ""."""
    row = _connection(defaults={"ollama_url": "http://localhost:11434"})
    handler, client = _handler(connections=[row])
    client.settings_values = {
        "ollama_url": "http://gpu:11434",
        "judge_url": "http://judge:11434/v1",
    }

    view = await handler.save_provider(TENANT, row.id, ProviderUrls(ollama_url="  "))

    assert client.settings_values == {}
    assert view.shared.url == ""
    assert view.shared.url_default == "http://localhost:11434"


@pytest.mark.asyncio
async def test_a_provider_key_is_sent_sealed_and_never_read_back() -> None:
    row = _connection()
    handler, client = _handler(connections=[row])

    view = await handler.save_provider_credential(
        TENANT, row.id, "subject_key", "sk-live-something"
    )

    assert client.credentials["subject_key"] == "sk-live-something"
    assert view.key_set is True
    assert view.key_updated_at is not None
    assert "sk-live-something" not in view.model_dump_json()


@pytest.mark.asyncio
async def test_an_unknown_credential_name_is_refused_before_it_reaches_the_benchmark() -> (
    None
):
    row = _connection()
    handler, client = _handler(connections=[row])

    with pytest.raises(HTTPException) as refused:
        await handler.save_provider_credential(TENANT, row.id, "database_url", "x")

    assert refused.value.status_code == 404
    assert client.credentials == {}


@pytest.mark.asyncio
async def test_clearing_a_provider_key_falls_back_to_the_shared_default() -> None:
    row = _connection()
    client = _Client()
    client.credentials = {"judge_key": "sk-old"}
    handler, _ = _handler(client=client, connections=[row])

    view = await handler.delete_provider_credential(TENANT, row.id, "judge_key")

    assert "judge_key" not in client.credentials
    assert view.key_set is False
    assert view.key_updated_at is None


@pytest.mark.asyncio
async def test_the_web_check_is_a_provider_role_of_its_own() -> None:
    row = _connection()
    handler, client = _handler(connections=[row])

    await handler.save_provider(
        TENANT, row.id, ProviderUrls(filter_url="https://api.openai.com/v1")
    )
    await handler.save_provider_credential(TENANT, row.id, "filter_key", "sk-web")
    view = await handler.get_provider(TENANT, row.id)

    assert client.settings_values["filter_url"] == "https://api.openai.com/v1"
    assert view.filter.url == "https://api.openai.com/v1"
    assert view.filter.key_set is True
    assert view.subject.key_set is False


class _ReadsDown(_Client):
    """Writes land; every read afterwards fails."""

    async def get_settings(self) -> Reply:
        return Reply(ok=False, detail="down")

    async def list_credentials(self) -> Reply:
        return Reply(ok=False, detail="down")

    async def capabilities(self) -> Reply:
        return Reply(ok=False, detail="down")


@pytest.mark.asyncio
async def test_a_stored_key_is_a_success_even_when_the_view_cannot_be_reread() -> None:
    """The key is stored; only the follow-up read failed, so no 502."""
    row = _connection()
    client = _ReadsDown()
    handler, _ = _handler(client=client, connections=[row])

    view = await handler.save_provider_credential(TENANT, row.id, "judge_key", "sk")

    assert client.credentials == {"judge_key": "sk"}
    assert view.key_set is True, "taken from the operation"
    assert view.key_updated_at is None


@pytest.mark.asyncio
async def test_a_cleared_key_is_a_success_even_when_the_view_cannot_be_reread() -> None:
    row = _connection()
    client = _ReadsDown()
    client.credentials = {"judge_key": "sk-old"}
    handler, _ = _handler(client=client, connections=[row])

    view = await handler.delete_provider_credential(TENANT, row.id, "judge_key")

    assert client.credentials == {}
    assert view.key_set is False
    assert view.key_updated_at is None


@pytest.mark.asyncio
async def test_saved_addresses_are_a_success_even_when_the_view_cannot_be_reread() -> (
    None
):
    """The addresses are stored; the view shows them from the benchmark's reply."""
    row = _connection()
    client = _ReadsDown()
    handler, _ = _handler(client=client, connections=[row])

    view = await handler.save_provider(
        TENANT, row.id, ProviderUrls(judge_url="http://judge:11434/v1")
    )

    assert client.settings_values["judge_url"] == "http://judge:11434/v1"
    assert view.judge.url == "http://judge:11434/v1"
    assert view.judge.key_set is None


@pytest.mark.asyncio
async def test_the_provider_view_asks_the_benchmark_all_at_once() -> None:
    """The three reads overlap: each waits until all three have started."""
    barrier = asyncio.Barrier(3)

    class _Overlapping(_Client):
        async def get_settings(self) -> Reply:
            await barrier.wait()
            return await super().get_settings()

        async def list_credentials(self) -> Reply:
            await barrier.wait()
            return await super().list_credentials()

        async def capabilities(self) -> Reply:
            await barrier.wait()
            return await super().capabilities()

    row = _connection()
    handler, _ = _handler(client=_Overlapping(), connections=[row])

    view = await asyncio.wait_for(handler.get_provider(TENANT, row.id), timeout=2)

    assert view.subject.key_set is False


# --- the console, embedded ----------------------------------------------------


@pytest.mark.asyncio
async def test_the_console_client_carries_the_session_token_to_the_benchmark() -> None:
    row = _connection(url="http://benchmark:8200")
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)
    made: list[tuple[str, str | None]] = []

    def factory(url: str, token: str | None) -> _Client:
        made.append((url, token))
        return client

    handler._new_client = factory  # type: ignore[assignment]

    await handler.list_results(TENANT, "support-kb", {})

    assert made == [
        ("http://benchmark:8200", "secret"),
        ("http://benchmark:8200", "token-for-support-kb"),
    ]


@pytest.mark.asyncio
async def test_listing_results_mints_a_session_scoped_to_this_target() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)

    await handler.list_results(TENANT, "support-kb", {"verdict": "wrong"})

    assert client.console_calls == [
        ("GET", "/console/results", None, {"verdict": "wrong"})
    ]


@pytest.mark.asyncio
async def test_updating_a_pair_proxies_through_the_console() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)

    await handler.update_pair(
        TENANT, "support-kb", "pair-1", {"status": "rejected", "note": "dup"}
    )

    assert client.console_calls == [
        ("PATCH", "/console/pairs/pair-1", {"status": "rejected", "note": "dup"}, {})
    ]


@pytest.mark.asyncio
async def test_a_failed_withdrawal_is_not_reported_as_done() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)

    async def refused(method: str, path: str, **_: object) -> Reply:
        client.console_calls.append((method, path, None, {}))
        return Reply(ok=False, status=404, detail="no override on that result")

    client.raw = refused  # type: ignore[method-assign]

    with pytest.raises(HTTPException) as refusal:
        await handler.withdraw_verdict(TENANT, "support-kb", "result-1")

    assert refusal.value.status_code == 404
    assert client.console_calls == [
        ("DELETE", "/console/results/result-1/verdict", None, {})
    ]


@pytest.mark.asyncio
async def test_overriding_a_verdict_proxies_the_body_untouched() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)

    await handler.override_verdict(
        TENANT, "support-kb", "result-1", {"verdict": "correct", "reasoning": "checked"}
    )

    assert client.console_calls == [
        (
            "POST",
            "/console/results/result-1/verdict",
            {"verdict": "correct", "reasoning": "checked"},
            {},
        )
    ]


@pytest.mark.asyncio
async def test_a_console_call_a_paused_benchmark_refuses_surfaces_as_502() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, _ = _handler(
        client=_Client(reachable=False), connections=[row], target=target
    )

    with pytest.raises(HTTPException) as refused:
        await handler.list_results(TENANT, "support-kb", {})

    assert refused.value.status_code == 502


# --- the benchmark refusing the settings themselves ---------------------------

CLASH = "Judge openai/gpt-5.1 and tested model openai/gpt-5.1 are from the same company"


class _StrictClient(_Client):
    """A benchmark that refuses a judge from a tested model's company with 422."""

    def __init__(self, *, refuse_run: bool = False) -> None:
        super().__init__()
        self.refuse_run = refuse_run

    async def put_target(self, key: str, spec: dict) -> Reply:
        if "openai/gpt-5.1" in (spec.get("instrument") or {}).get("subject_models", []):
            return Reply(ok=False, status=422, detail=CLASH)
        return await super().put_target(key, spec)

    async def start_run(self, key: str, request: dict) -> Reply:
        if self.refuse_run:
            return Reply(ok=False, status=422, detail=CLASH)
        return await super().start_run(key, request)


@pytest.mark.asyncio
async def test_a_refused_save_reaches_the_browser_and_is_not_stored() -> None:
    """The benchmark's 422 is passed on and the target is not stored."""
    handler, client = _handler(client=_StrictClient(), connections=[_connection()])
    with pytest.raises(HTTPException) as refused:
        await handler.save_target(
            TENANT,
            "support-kb",
            TargetRequest(instrument={"subject_models": ["openai/gpt-5.1"]}),
        )
    assert refused.value.status_code == 422
    assert refused.value.detail == CLASH
    handler.targets.create.assert_not_called()  # type: ignore[attr-defined]
    assert client.targets == {}


@pytest.mark.asyncio
async def test_a_refused_push_before_a_run_reaches_the_browser() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        instrument={"subject_models": ["openai/gpt-5.1"]},
    )
    handler, client = _handler(client=_StrictClient(), connections=[row], target=target)
    with pytest.raises(HTTPException) as refused:
        await handler.start_run(TENANT, "support-kb", RunRequest())
    assert refused.value.status_code == 422
    assert refused.value.detail == CLASH
    assert client.runs == []


@pytest.mark.asyncio
async def test_a_refused_run_reaches_the_browser_as_422_not_502() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, _ = _handler(
        client=_StrictClient(refuse_run=True), connections=[row], target=target
    )
    with pytest.raises(HTTPException) as refused:
        await handler.start_run(TENANT, "support-kb", RunRequest())
    assert refused.value.status_code == 422
    assert refused.value.detail == CLASH


@pytest.mark.asyncio
async def test_the_web_check_model_reaches_the_benchmark_untouched() -> None:
    handler, client = _handler(connections=[_connection()])
    await handler.save_target(
        TENANT,
        "support-kb",
        TargetRequest(instrument={"filter_model": "openai/gpt-5.1"}),
    )
    assert client.targets["support-kb"]["instrument"] == {
        "filter_model": "openai/gpt-5.1"
    }


@pytest.mark.asyncio
async def test_the_web_search_settings_reach_the_benchmark_untouched() -> None:
    handler, client = _handler(connections=[_connection()])
    instrument = {
        "web_search_engine": "plugin",
        "web_search_closed_book": True,
        "web_search_with_context": True,
        "web_search_generator": False,
        "web_search_judge": False,
        "web_search_max_results": 7,
        "filter_judge_model": "anthropic/claude-opus-5",
    }
    await handler.save_target(
        TENANT, "support-kb", TargetRequest(instrument=instrument)
    )
    assert client.targets["support-kb"]["instrument"] == instrument


def test_a_validation_refusal_reads_as_field_and_reason() -> None:
    import httpx

    from syft_space.components.benchmarks.client import _detail

    resp = httpx.Response(
        422,
        json={
            "detail": [
                {"loc": ["body", "instrument", "arms"], "msg": "bad arm"},
            ]
        },
    )
    assert _detail(resp) == "instrument.arms: bad arm"


# --- the time window ----------------------------------------------------------


@pytest.mark.asyncio
async def test_the_window_count_is_the_benchmarks_not_computed_here() -> None:
    """The window count comes from the benchmark."""
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(connections=[row], target=target)

    counted = await handler.window(TENANT, "support-kb", 2)

    assert client.window_asks == ("support-kb", 2)
    assert counted.count == 4


@pytest.mark.asyncio
async def test_a_benchmark_that_cannot_count_is_a_bad_gateway() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, _ = _handler(
        client=_Client(reachable=False), connections=[row], target=target
    )

    with pytest.raises(HTTPException) as refused:
        await handler.window(TENANT, "support-kb")
    assert refused.value.status_code == 502


# --- the mandatory web check ---------------------------------------------------

NO_WEB_CHECK = "Choose a web check model"


class _UnfilteredClient(_Client):
    """A benchmark that refuses a launch or a scheduled save without a web check model."""

    async def put_target(self, key: str, spec: dict) -> Reply:
        if spec.get("schedule") and not (spec.get("instrument") or {}).get(
            "filter_model"
        ):
            return Reply(ok=False, status=422, detail=NO_WEB_CHECK)
        return await super().put_target(key, spec)

    async def start_run(self, key: str, request: dict) -> Reply:
        return Reply(ok=False, status=422, detail=NO_WEB_CHECK)


@pytest.mark.asyncio
async def test_a_run_without_a_web_check_model_reaches_the_browser_as_422() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )
    handler, client = _handler(
        client=_UnfilteredClient(), connections=[row], target=target
    )
    with pytest.raises(HTTPException) as refused:
        await handler.start_run(TENANT, "support-kb", RunRequest())
    assert refused.value.status_code == 422
    assert refused.value.detail == NO_WEB_CHECK
    assert client.runs == []


@pytest.mark.asyncio
async def test_a_scheduled_save_without_a_web_check_model_reaches_the_browser() -> None:
    handler, client = _handler(client=_UnfilteredClient(), connections=[_connection()])
    with pytest.raises(HTTPException) as refused:
        await handler.save_target(TENANT, "support-kb", TargetRequest(schedule="24h"))
    assert refused.value.status_code == 422
    assert refused.value.detail == NO_WEB_CHECK
    assert client.targets == {}


@pytest.mark.asyncio
async def test_the_new_run_settings_reach_the_benchmark_untouched() -> None:
    handler, client = _handler(connections=[_connection()])
    instrument = {"concurrency": 24, "manual_status_priority": "manual"}
    await handler.save_target(
        TENANT, "support-kb", TargetRequest(instrument=instrument)
    )
    assert client.targets["support-kb"]["instrument"] == instrument


# --- locality of the Space's own addresses ----------------------------------


@pytest.mark.parametrize(
    ("url", "host", "local"),
    [
        ("http://localhost:8200", "localhost", True),
        ("http://LOCALHOST:8200", "localhost", True),
        ("http://127.0.0.1:8200", "127.0.0.1", True),
        ("http://[::1]:8200", "::1", True),
        ("http://[::ffff:127.0.0.1]:8200", "::ffff:127.0.0.1", True),
        ("http://0.0.0.0:8200", "0.0.0.0", False),
        ("http://host.docker.internal:8200", "host.docker.internal", True),
        ("http://benchmark:8200", "benchmark", True),
        ("http://10.0.0.5:8200", "10.0.0.5", False),
        ("http://192.168.1.20:8200", "192.168.1.20", False),
        ("http://[fd00::5]:8200", "fd00::5", False),
        ("http://[fe80::1]:8200", "fe80::1", False),
        ("https://bench.example.com", "bench.example.com", False),
        ("http://8.8.8.8:8200", "8.8.8.8", False),
        ("http://[2606:4700::1111]/v1", "2606:4700::1111", False),
        ("http://[::ffff:8.8.8.8]/", "::ffff:8.8.8.8", False),
        ("http://2130706433/", "2130706433", False),
        ("http://0x08080808/", "0x08080808", False),
        ("bench.example.com:443/v1", "", False),
        ("//benchmark:8200", "", False),
        ("//localhost:8200", "", False),
        ("ftp://localhost/", "", False),
        ("HTTPS://localhost:8200", "localhost", True),
        ("", "", False),
    ],
)
def test_locality_follows_the_benchmarks_perimeter_rule(
    url: str, host: str, local: bool
) -> None:
    from syft_space.components.benchmarks.locality import locality

    assert locality(url).model_dump() == {"host": host, "local": local}


def test_the_locality_route_answers_the_connection_form() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from syft_space.components.benchmarks.routes import build_benchmark_routes
    from syft_space.components.tenants.dependency import get_tenant_dependency

    handler, _ = _handler()
    app = FastAPI()
    app.include_router(build_benchmark_routes(handler))
    app.dependency_overrides[get_tenant_dependency] = lambda: TENANT

    answer = TestClient(app).get(
        "/benchmarks/locality", params={"url": "https://bench.example.com"}
    )

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"host": "bench.example.com", "local": False}


# --- document-scoped runs ---------------------------------------------------

ACTIVE_JOB = {
    "detail": "target support-kb has job job-0 running",
    "active_job_id": "job-0",
}


class _BusyClient(_Client):
    """A benchmark whose queue is taken: a run with documents is its 409."""

    async def start_run(self, key: str, request: dict) -> Reply:
        self.runs.append((key, request))
        return Reply(ok=False, status=409, detail=ACTIVE_JOB["detail"], body=ACTIVE_JOB)


def _measured() -> tuple[BenchmarkConnection, BenchmarkTarget]:
    row = _connection()
    return row, BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, connection_id=row.id
    )


@pytest.mark.asyncio
async def test_a_runs_documents_reach_the_benchmark() -> None:
    row, target = _measured()
    handler, client = _handler(connections=[row], target=target)
    paths = ["/root/documents/a.md", "/root/documents/b.md"]
    settings = {"passages_per_document": 2, "control_max_share": 0}
    await handler.start_run(
        TENANT,
        "support-kb",
        RunRequest(documents=paths, document_settings=settings),
    )
    assert client.runs[0][1]["documents"] == paths
    assert client.runs[0][1]["document_settings"] == settings


@pytest.mark.asyncio
async def test_a_runs_excluded_domains_reach_the_benchmark_as_its_instrument() -> None:
    row, target = _measured()
    handler, client = _handler(connections=[row], target=target)
    await handler.start_run(
        TENANT, "support-kb", RunRequest(web_search_excluded_domains=["bloomberg.com"])
    )
    await handler.start_run(TENANT, "support-kb", RunRequest())
    excluding, plain = (body for _, body in client.runs)
    assert excluding["instrument"] == {"web_search_excluded_domains": ["bloomberg.com"]}
    assert "web_search_excluded_domains" not in excluding
    assert "instrument" not in plain


def test_a_run_needs_at_least_one_document_when_it_names_them() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RunRequest(documents=[])


def test_document_settings_need_documents() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RunRequest(document_settings={"passages_per_document": 2})


def test_the_benchmarks_409_with_the_active_job_reaches_the_caller_unchanged() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from syft_space.components.benchmarks.routes import build_benchmark_routes
    from syft_space.components.tenants.dependency import get_tenant_dependency

    row, target = _measured()
    handler, _ = _handler(client=_BusyClient(), connections=[row], target=target)
    app = FastAPI()
    app.include_router(build_benchmark_routes(handler))
    app.dependency_overrides[get_tenant_dependency] = lambda: TENANT

    answer = TestClient(app).post(
        "/benchmarks/endpoints/support-kb/runs",
        json={"documents": ["/root/documents/a.md"]},
    )

    assert answer.status_code == 409
    assert answer.json() == ACTIVE_JOB
    handler.targets.remember_job.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_refusal_keeps_the_benchmarks_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from syft_space.components.benchmarks import client as client_module
    from syft_space.components.benchmarks.client import BenchmarkClient

    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json=ACTIVE_JOB)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        client_module.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(refuse), **kwargs),
    )

    reply = await BenchmarkClient("http://benchmark:8200").start_run(
        "support-kb", {"documents": ["/a.md"]}
    )

    assert reply.ok is False
    assert reply.status == 409
    assert reply.body == ACTIVE_JOB
    assert reply.detail == ACTIVE_JOB["detail"]


# --- combining runs per period ----------------------------------------------


@pytest.mark.asyncio
async def test_combine_periods_reach_the_benchmark_only_when_set() -> None:
    """Periods are pushed when set; omitted, the stored ones are kept."""
    handler, client = _handler(connections=[_connection()], endpoint=_endpoint())
    await handler.save_target(
        TENANT,
        "support-kb",
        TargetRequest(enabled=True, combine_periods=["24h", "4h"]),
    )
    assert client.targets["support-kb"]["combine_periods"] == ["24h", "4h"]
    await handler.save_target(
        TENANT, "support-kb", TargetRequest(enabled=True, combine_periods=[])
    )
    assert "combine_periods" not in client.targets["support-kb"]

    stored = BenchmarkTarget(
        tenant_id=TENANT.id, endpoint_id=ENDPOINT_ID, combine_periods=["24h"]
    )
    handler, client = _handler(
        connections=[_connection()], endpoint=_endpoint(), target=stored
    )
    await handler.save_target(TENANT, "support-kb", TargetRequest(enabled=True))
    assert client.targets["support-kb"]["combine_periods"] == ["24h"]
    assert stored.combine_periods == ["24h"]


@pytest.mark.asyncio
async def test_stored_combine_periods_are_shown() -> None:
    handler, _ = _handler(
        connections=[_connection()],
        endpoint=_endpoint(),
        target=BenchmarkTarget(
            tenant_id=TENANT.id,
            endpoint_id=ENDPOINT_ID,
            enabled=True,
            combine_periods=["24h"],
        ),
    )
    out = await handler.get_target(TENANT, "support-kb")
    assert out.combine_periods == ["24h"]


# --- re-asks -----------------------------------------------------------------

REASK_VIEW = {
    "id": "reask-1",
    "state": "queued",
    "phase": "pending",
    "kind": "reask",
    "reask": {"jobs": ["a", "b"], "label": "4h", "questions": 3},
}
ESTIMATE = {
    "questions": 3,
    "answers_planned": 5,
    "estimated_usd": 1.2,
    "max_job_usd": 100.0,
}
REASK_REFUSED = {"detail": "the runs asked no questions"}


class _ReaskClient(_Client):
    """A benchmark that takes a re-ask, estimates a dry run, or refuses."""

    def __init__(self, reply: Reply | None = None) -> None:
        super().__init__()
        self.reasks: list[tuple[str, dict]] = []
        self.reply = reply

    async def start_reask(self, key: str, request: dict) -> Reply:
        self.reasks.append((key, request))
        if self.reply is not None:
            return self.reply
        if request.get("dry_run"):
            return Reply(ok=True, status=200, data=ESTIMATE)
        return Reply(ok=True, status=202, data=REASK_VIEW)


def _reask_app(client: _Client) -> object:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from syft_space.components.benchmarks.routes import build_benchmark_routes
    from syft_space.components.tenants.dependency import get_tenant_dependency

    row, target = _measured()
    handler, _ = _handler(client=client, connections=[row], target=target)
    app = FastAPI()
    app.include_router(build_benchmark_routes(handler))
    app.dependency_overrides[get_tenant_dependency] = lambda: TENANT
    return TestClient(app)


def test_a_reask_passes_through_to_the_benchmark() -> None:
    client = _ReaskClient()
    body = {
        "jobs": ["a", "b"],
        "label": "4h",
        "arms": ["closed_book"],
        "models": ["vendor/model"],
        "judges": "primary",
    }

    answer = _reask_app(client).post(  # type: ignore[attr-defined]
        "/benchmarks/endpoints/support-kb/reasks", json=body
    )

    assert answer.status_code == 202, answer.text
    assert answer.json()["kind"] == "reask"
    assert answer.json()["reask"] == REASK_VIEW["reask"]
    assert client.reasks == [("support-kb", {**body, "dry_run": False})]


def test_a_reask_dry_run_answers_the_estimate() -> None:
    answer = _reask_app(_ReaskClient()).post(  # type: ignore[attr-defined]
        "/benchmarks/endpoints/support-kb/reasks",
        json={"jobs": ["a"], "dry_run": True},
    )

    assert answer.status_code == 200, answer.text
    assert answer.json() == ESTIMATE


@pytest.mark.parametrize(("status", "body"), [(409, ACTIVE_JOB), (422, REASK_REFUSED)])
def test_a_refused_reask_reaches_the_caller_unchanged(status: int, body: dict) -> None:
    refused = Reply(ok=False, status=status, detail=str(body["detail"]), body=body)

    answer = _reask_app(_ReaskClient(refused)).post(  # type: ignore[attr-defined]
        "/benchmarks/endpoints/support-kb/reasks", json={"jobs": ["a"]}
    )

    assert answer.status_code == status
    assert answer.json() == body


@pytest.mark.asyncio
async def test_a_job_carries_its_reask() -> None:
    row, target = _measured()
    handler, client = _handler(connections=[row], target=target)
    client.known_jobs = [REASK_VIEW, {"id": "plain", "state": "queued", "phase": "x"}]

    reasked, plain = await handler.list_jobs(TENANT, "support-kb")

    assert reasked.kind == "reask"
    assert reasked.reask == REASK_VIEW["reask"]
    assert plain.reask is None


# --- the preset a target started from ------------------------------------------


@pytest.mark.asyncio
async def test_the_preset_is_kept_when_a_save_does_not_name_one() -> None:
    row = _connection()
    target = BenchmarkTarget(
        tenant_id=TENANT.id,
        endpoint_id=ENDPOINT_ID,
        connection_id=row.id,
        preset="daily",
    )
    handler, client = _handler(connections=[row], target=target)
    await handler.save_target(TENANT, "support-kb", TargetRequest(enabled=False))
    assert target.preset == "daily"
    await handler.save_target(TENANT, "support-kb", TargetRequest(preset="full"))
    view = await handler.get_target(TENANT, "support-kb")
    assert view.preset == "full"
    # The Space's own field; the benchmark is not told.
    assert "preset" not in client.targets["support-kb"]
