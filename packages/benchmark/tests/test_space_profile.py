"""The Space's search profile and file check, as the benchmark reads them.

The content fingerprint vectors in ``tests/fixtures`` are shared with the
Space, which writes the same fingerprint into chunk metadata at ingest and
returns it from the file check; both packages must reproduce every vector.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from syft_benchmark.config import JobState, Settings, SpaceConfig
from syft_benchmark.control import jobs
from syft_benchmark.db import Job, session_scope
from syft_benchmark.report import job_params
from syft_benchmark.runs import space_profile
from syft_benchmark.scheduler import Measured
from syft_benchmark.sources import Chunk, load_documents
from syft_benchmark.sources.chroma import FINGERPRINT_SCHEME, _doc_meta

from support import add_rows, register_target

KEY = "pytest-space-profile"
JOB = "pytest-space-profile-job"

FIXTURE = Path(__file__).parent / "fixtures" / "content_fingerprint_vectors.json"
SPACE_FIXTURE = (
    Path(__file__).parents[2]
    / "spaces"
    / "backend"
    / "tests"
    / "fixtures"
    / "content_fingerprint_vectors.json"
)
VECTORS = json.loads(FIXTURE.read_text(encoding="utf-8"))
SPACE = SpaceConfig(
    key=KEY, url="http://space:8081", endpoint="news", token="admin-key"
)
PROFILE = {"endpoint": "news", "fingerprint": "f" * 64, "corpus": {"documents": 2}}


# --- the shared fingerprint ------------------------------------------------------


class _Client:
    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks

    def iter_chunks(self, _collection_id: str) -> Any:
        yield from self.chunks


def test_the_fixture_names_the_benchmark_scheme() -> None:
    assert VECTORS["scheme"] == FINGERPRINT_SCHEME


@pytest.mark.skipif(not SPACE_FIXTURE.exists(), reason="the Space is not alongside")
def test_the_fixture_is_the_spaces_copy() -> None:
    assert FIXTURE.read_bytes() == SPACE_FIXTURE.read_bytes()


@pytest.mark.parametrize(
    "vector", VECTORS["vectors"], ids=[v["name"] for v in VECTORS["vectors"]]
)
def test_loaded_documents_hash_like_the_space(vector: dict[str, Any]) -> None:
    chunks = []
    for position, chunk in enumerate(vector["chunks"]):
        index = chunk["metadata"].get("chunk_index", position)
        chunks.append(
            Chunk(
                chunk_id=f"d1_{index}",
                doc_id="d1",
                chunk_index=index,
                text=chunk["text"],
                file_name="a.md",
                headings="",
                doc_meta=_doc_meta(chunk["metadata"]),
            )
        )

    (doc,) = load_documents(_Client(chunks), "c", min_chars=0)  # type: ignore[arg-type]

    assert doc.fingerprint == vector["expected"]


# --- the client ------------------------------------------------------------------


def _reply(status: int, body: Any) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("GET", "http://x"))


def test_the_profile_is_asked_with_the_space_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        seen.update(kwargs, method=method, url=url)
        return _reply(200, PROFILE)

    monkeypatch.setattr(httpx, "request", request)

    assert space_profile._call(SPACE, "GET", "/search-profile", timeout=5) == PROFILE
    assert seen["url"] == "http://space:8081/api/v1/endpoints/news/search-profile"
    assert seen["headers"] == {"Authorization": "Bearer admin-key"}


def test_the_file_check_goes_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(space_profile, "CHECK_BATCH", 2)
    batches: list[list[str]] = []

    def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        files = kwargs["json"]["files"]
        batches.append(files)
        return _reply(200, {"files": [{"file": f, "present": True} for f in files]})

    monkeypatch.setattr(httpx, "request", request)

    found = space_profile.check_files(SPACE, ["a.md", "b.md", "a.md", "/c.md"])

    assert batches == [["a.md", "b.md"], ["/c.md"]]
    assert set(found) == {"a.md", "b.md", "/c.md"}


def test_a_refusal_is_an_error_naming_the_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        httpx,
        "request",
        lambda *_, **__: _reply(401, {"detail": "Admin API key required"}),
    )

    with pytest.raises(space_profile.SpaceProfileError, match="HTTP 401"):
        space_profile.check_files(SPACE, ["a.md"])


def test_the_article_status_reads_presence_and_fingerprint() -> None:
    present = {"present": True, "documents": [{"content_sha256": "aa"}]}

    assert space_profile.article_status(present, "aa") == "present"
    assert space_profile.article_status(present, "bb") == "changed"
    assert space_profile.article_status({"present": False}, "aa") == "missing"
    assert space_profile.article_status(None, "aa") == "missing"


def test_the_snapshot_keeps_the_error_when_the_space_gives_none() -> None:
    snapshot = space_profile.profile_snapshot(SPACE)

    assert set(snapshot) == {job_params.SEARCH_PROFILE_ERROR}
    assert "not called in tests" in snapshot[job_params.SEARCH_PROFILE_ERROR]


# --- the job snapshot ------------------------------------------------------------


def _run(monkeypatch: pytest.MonkeyPatch, params: dict[str, Any]) -> dict[str, Any]:
    add_rows(Job(id=JOB, target=KEY, state="queued", params=params))
    monkeypatch.setattr(jobs, "openrouter_spend", lambda conf: None)
    monkeypatch.setattr(
        space_profile, "search_profile", lambda space, **_: dict(PROFILE)
    )

    def measured(space: Any, conf: Settings, **kwargs: Any) -> Measured:
        return Measured()

    monkeypatch.setattr(jobs, "measure", measured)
    jobs.execute(JOB)
    with session_scope() as session:
        job = session.get(Job, JOB)
        assert job is not None
        assert job.state == JobState.SUCCEEDED.value, job.error
        return dict(job.params)


@pytest.mark.needs_db
def test_a_measuring_job_keeps_the_search_profile(
    client: TestClient, clean: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_target(client, KEY)

    params = _run(monkeypatch, {"generate": False})

    assert params[job_params.SEARCH_PROFILE] == PROFILE
    assert params[job_params.SEARCH_PROFILE_FINGERPRINT] == PROFILE["fingerprint"]


@pytest.mark.needs_db
def test_a_job_that_does_not_evaluate_asks_for_no_profile(
    client: TestClient, clean: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_target(client, KEY)

    params = _run(monkeypatch, {"generate": False, "evaluate": False})

    assert job_params.SEARCH_PROFILE not in params
    assert job_params.SEARCH_PROFILE_ERROR not in params
