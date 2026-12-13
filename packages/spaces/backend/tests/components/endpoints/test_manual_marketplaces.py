"""Manual marketplaces (SYFT_MANUAL_MARKETPLACES): reached only by a deliberate publish.

"Publish to all", which every publish button in the UI sends, must not put an
endpoint on such a marketplace, and the heartbeat must not tell it about
endpoints that are not published there. Naming it in marketplace_ids is the
way on; an endpoint already there keeps being refreshed by "publish to all".
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

import syft_space.components.endpoints.endpoint_heartbeat_manager as hb_module
from syft_space.components.endpoints.endpoint_heartbeat_manager import (
    EndpointHeartbeatManager,
)
from syft_space.components.endpoints.publish_handler import PublishEndpointHandler
from syft_space.components.endpoints.schemas import PublishResult
from syft_space.components.marketplaces.manual import (
    health_for,
    is_manual,
    reached_by_publish_all,
)
from syft_space.config import app_settings

LOCAL = "http://proxy/"
OUTSIDE = "https://syfthub.openmined.org/"


@pytest.fixture(autouse=True)
def manual(monkeypatch):
    monkeypatch.setattr(
        app_settings, "manual_marketplaces", "https://syfthub.openmined.org"
    )


def marketplace(url: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        name=url,
        url=url,
        email="space@example.com",
        password="pw",
        is_active=True,
        satellite_id=str(uuid4()),
    )


# ── matching ──────────────────────────────────────────────────────────────


def test_urls_match_by_place(monkeypatch):
    monkeypatch.setattr(
        app_settings,
        "manual_marketplaces",
        " HTTPS://SyftHub.OpenMined.org/ , http://proxy:80",
    )
    assert is_manual("https://syfthub.openmined.org")
    assert is_manual("https://syfthub.openmined.org:443/")
    assert is_manual("http://proxy/")
    assert not is_manual("https://syfthub.openmined.org:8443")
    assert not is_manual("http://proxy:8080")


def test_nothing_is_manual_by_default(monkeypatch):
    monkeypatch.setattr(app_settings, "manual_marketplaces", "")
    assert not is_manual(OUTSIDE)
    assert reached_by_publish_all(marketplace(OUTSIDE), [])


# ── publish to all ──────────────────────────────────────────────────────────


def make_handler(
    marketplaces: list, endpoint: SimpleNamespace
) -> PublishEndpointHandler:
    async def get_active(tenant_id):
        return marketplaces

    async def get_by_ids(ids, tenant_id):
        return [m for m in marketplaces if m.id in set(ids)]

    async def get_by_slug(slug, tenant_id):
        return endpoint

    handler = PublishEndpointHandler(
        endpoint_repository=SimpleNamespace(get_by_slug=get_by_slug),
        marketplace_repository=SimpleNamespace(
            get_active=get_active, get_by_ids=get_by_ids
        ),
        dataset_repository=SimpleNamespace(),
        model_repository=SimpleNamespace(),
        dataset_registry=SimpleNamespace(),
        model_registry=SimpleNamespace(),
    )
    handler.reached = []

    async def publish_to(ep, m):
        handler.reached.append(m.url)
        return PublishResult(marketplace_id=m.id, marketplace_name=m.name, success=True)

    handler._publish_to_marketplace = publish_to  # type: ignore[method-assign]
    return handler


def endpoint(published_to: list[str]) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), slug="ep", published_to=published_to)


TENANT = SimpleNamespace(id=uuid4())


async def test_publish_to_all_skips_a_manual_marketplace():
    local, outside = marketplace(LOCAL), marketplace(OUTSIDE)
    handler = make_handler([local, outside], endpoint(published_to=[]))

    await handler.publish_endpoint("ep", None, True, TENANT)

    assert handler.reached == [LOCAL]


async def test_publish_to_all_refreshes_an_endpoint_already_there():
    local, outside = marketplace(LOCAL), marketplace(OUTSIDE)
    handler = make_handler([local, outside], endpoint(published_to=[str(outside.id)]))

    await handler.publish_endpoint("ep", None, True, TENANT)

    assert handler.reached == [LOCAL, OUTSIDE]


async def test_naming_a_manual_marketplace_publishes_there():
    local, outside = marketplace(LOCAL), marketplace(OUTSIDE)
    handler = make_handler([local, outside], endpoint(published_to=[]))

    await handler.publish_endpoint("ep", [outside.id], False, TENANT)

    assert handler.reached == [OUTSIDE]


async def test_publish_to_all_with_only_manual_marketplaces_is_refused():
    handler = make_handler([marketplace(OUTSIDE)], endpoint(published_to=[]))

    with pytest.raises(HTTPException) as err:
        await handler.publish_endpoint("ep", None, True, TENANT)

    assert err.value.status_code == 400
    assert handler.reached == []


# ── heartbeat ─────────────────────────────────────────────────────────────


def test_health_for_a_manual_marketplace_lists_only_its_endpoints():
    local, outside = marketplace(LOCAL), marketplace(OUTSIDE)
    health = [
        {
            "slug": "ladiaria",
            "status": "healthy",
            "checked_at": "t",
            "published_to": [str(local.id), str(outside.id)],
        },
        {
            "slug": "lx-e5l",
            "status": "healthy",
            "checked_at": "t",
            "published_to": [str(local.id)],
        },
    ]

    assert health_for(outside, health) == [
        {"slug": "ladiaria", "status": "healthy", "checked_at": "t"}
    ]
    assert [h["slug"] for h in health_for(local, health)] == ["ladiaria", "lx-e5l"]
    assert all("published_to" not in h for h in health_for(local, health))


class RecordingClient:
    sent: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def login(self, *args, **kwargs):
        return None

    async def update_endpoint_health(self, endpoint_health, **kwargs):
        RecordingClient.sent.append(endpoint_health)
        return {}


def make_manager(marketplaces: list) -> EndpointHeartbeatManager:
    async def get_public_url():
        return "https://space.test"

    async def get_active(tenant_id):
        return marketplaces

    async def get_published_endpoint_health(tenant, health_timeout=5.0):
        return []

    manager = EndpointHeartbeatManager(
        health_checker=SimpleNamespace(
            get_published_endpoint_health=get_published_endpoint_health
        ),
        marketplace_repository=SimpleNamespace(get_active=get_active),
        settings_repository=SimpleNamespace(get_public_url=get_public_url),
    )
    manager.set_tenant(SimpleNamespace(id=uuid4()))

    async def resolve_id(client, m, public_url, tenant_id):
        return m.satellite_id

    manager._satellites = SimpleNamespace(resolve_id=resolve_id)
    return manager


async def test_heartbeat_tells_a_manual_marketplace_nothing_it_does_not_list(
    monkeypatch,
):
    monkeypatch.setattr(hb_module, "SyftHubClient", RecordingClient)
    RecordingClient.sent = []
    local, outside = marketplace(LOCAL), marketplace(OUTSIDE)
    manager = make_manager([local, outside])
    health = [
        {
            "slug": "lx-e5l",
            "status": "healthy",
            "checked_at": "t",
            "published_to": [str(local.id)],
        }
    ]

    await manager._send_endpoint_heartbeat_to_marketplace(
        outside, "https://space.test", health, uuid4()
    )
    assert RecordingClient.sent == []

    await manager._send_endpoint_heartbeat_to_marketplace(
        local, "https://space.test", health, uuid4()
    )
    assert RecordingClient.sent == [
        [{"slug": "lx-e5l", "status": "healthy", "checked_at": "t"}]
    ]
