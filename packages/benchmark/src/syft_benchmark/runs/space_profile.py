"""The Space's search profile of the endpoint under test, and its file check.

The profile says how the endpoint's dataset is chunked, embedded and searched
and which corpus it holds; its fingerprint makes two measurements comparable
(rule 1 of the system measurement). The file check says, per article, whether
the dataset holds it and whether its text still hashes as the question's gold
recorded (``sha256-nfkc-nows``, the scheme of ``sources.text_fingerprint``).

Both routes are admin routes of the Space: they are called with the target's
Space token, as the preview the questions are asked through.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from syft_benchmark.config import SpaceConfig
from syft_benchmark.report import job_params

# The Space accepts up to 2000 names per check.
CHECK_BATCH = 1000


class SpaceProfileError(RuntimeError):
    """The Space did not return the profile or the check."""


def _headers(space: SpaceConfig) -> dict[str, str] | None:
    return {"Authorization": f"Bearer {space.token}"} if space.token else None


def _call(
    space: SpaceConfig,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    timeout: float,
) -> dict[str, Any]:
    url = f"{space.url}/api/v1/endpoints/{space.endpoint}{path}"
    try:
        resp = httpx.request(
            method, url, json=body, headers=_headers(space), timeout=timeout
        )
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise SpaceProfileError(f"{space.key}: {type(exc).__name__}: {exc}") from exc
    if resp.status_code >= 400:
        raise SpaceProfileError(
            f"{space.key}: {method} {path} -> HTTP {resp.status_code}: "
            f"{resp.text[:300]}"
        )
    data = resp.json()
    if not isinstance(data, dict):
        raise SpaceProfileError(f"{space.key}: {path} returned no object")
    return data


def search_profile(space: SpaceConfig, *, timeout: float = 300.0) -> dict[str, Any]:
    """The endpoint's search profile, as the Space returns it.

    The Space reads the whole collection to fingerprint the corpus, so the
    call takes longer on a large dataset.
    """
    return _call(space, "GET", "/search-profile", timeout=timeout)


def check_files(
    space: SpaceConfig, files: Sequence[str], *, timeout: float = 300.0
) -> dict[str, dict[str, Any]]:
    """Per file name or absolute path: ``present``, ``chunks``,
    ``content_sha256`` (null unless exactly one document matches) and
    ``documents``, as the Space returns them."""
    wanted = list(dict.fromkeys(files))
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(wanted), CHECK_BATCH):
        reply = _call(
            space,
            "POST",
            "/files/check",
            body={"files": wanted[start : start + CHECK_BATCH]},
            timeout=timeout,
        )
        for item in reply.get("files") or []:
            found[str(item.get("file"))] = item
    return found


def article_status(checked: dict[str, Any] | None, fingerprint: str) -> str:
    """``present``, ``missing`` or ``changed``: the gold article against the
    file check. Changed: no matching document hashes as the gold recorded."""
    if not checked or not checked.get("present"):
        return "missing"
    hashes = {d.get("content_sha256") for d in checked.get("documents") or []}
    return "present" if fingerprint in hashes else "changed"


def profile_snapshot(space: SpaceConfig) -> dict[str, Any]:
    """The search profile and its fingerprint for ``jobs.params``; the error
    instead when the Space did not give it, so a launch is never held up by it."""
    try:
        profile = search_profile(space)
    except SpaceProfileError as exc:
        return {job_params.SEARCH_PROFILE_ERROR: str(exc)}
    return {
        job_params.SEARCH_PROFILE: profile,
        job_params.SEARCH_PROFILE_FINGERPRINT: profile.get("fingerprint"),
    }
