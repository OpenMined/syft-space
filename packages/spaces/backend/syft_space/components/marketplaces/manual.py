"""Marketplaces an endpoint reaches only by a deliberate publish.

``SYFT_MANUAL_MARKETPLACES`` lists marketplace base URLs. "Publish to all",
which every publish button in the UI sends, skips such a marketplace unless
the endpoint is already published there (so editing that endpoint still
refreshes its listing). The heartbeat reports to it only the endpoints
published there, so it never learns the other slugs. Publishing with the
marketplace's id named is the only way onto it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from syft_space.config import app_settings

_DEFAULT_PORTS = {"http": 80, "https": 443}


def _key(url: str) -> tuple[str, str, int | None, str]:
    """A base URL compared by place: `http://proxy/` is `http://proxy:80`."""
    parts = urlsplit(str(url).strip())
    scheme = parts.scheme.lower()
    port = parts.port or _DEFAULT_PORTS.get(scheme)
    return scheme, (parts.hostname or "").lower(), port, parts.path.rstrip("/")


def manual_marketplace_keys() -> set[tuple[str, str, int | None, str]]:
    return {
        _key(url) for url in app_settings.manual_marketplaces.split(",") if url.strip()
    }


def is_manual(url: str) -> bool:
    """Whether the marketplace at ``url`` takes only deliberate publishes."""
    return _key(url) in manual_marketplace_keys()


def reached_by_publish_all(marketplace: Any, published_to: Iterable[str]) -> bool:
    """Whether "publish to all" includes this marketplace for this endpoint."""
    return not is_manual(marketplace.url) or str(marketplace.id) in set(published_to)


def health_for(
    marketplace: Any, endpoint_health: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The health entries this marketplace is told about, as the hub expects them.

    Entries carry ``published_to`` for this choice only; it is not sent.
    """
    manual = is_manual(marketplace.url)
    mine = str(marketplace.id)
    return [
        {k: v for k, v in entry.items() if k != "published_to"}
        for entry in endpoint_health
        if not manual or mine in entry.get("published_to", ())
    ]
