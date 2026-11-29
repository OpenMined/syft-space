"""The retrieval_eval stage: the endpoint's search measured inside a run.

After grounding and before the archive check each ordinary question with gold
is searched on the endpoint; its ranks, latency and status are stored in the
columns of a search comparison's rows. Control questions are skipped, a failed
search is an error rather than a miss, and a question the archive check
rejects is still measured. The run's report carries a compact block and the
endpoint has a history, one point per run.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from syft_benchmark import scheduler
from syft_benchmark.config import JobState, PairStatus, Settings, SpaceConfig
from syft_benchmark.db import QaPair, session_scope
from syft_benchmark.db.models import Job, RetrievalEval, RetrievalEvalResult
from syft_benchmark.generation import control, filter_stage
from syft_benchmark.generation.filter_stage import FilterSummary
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.generation.pipeline import GenerationReport
from syft_benchmark.report import job_params
from syft_benchmark.retrieval.metrics import Status
from syft_benchmark.runs import endpoint, retrieval_eval, space_profile

from fakes import OPENROUTER, openrouter_settings
from support import AUTH, add_rows, console_auth

SPACE = "pytest-retrieval-eval"
KEY = SPACE
JOB = "pytest-retrieval-eval-job"
OTHER_JOB = "pytest-retrieval-eval-job-2"

FOUND = "Harbourton council restored the lighthouse in March."
ANSWERABLE = "Who restored the lighthouse?"
NONSENSE = "Fill in the blank: he's still worth ______."

PROFILE = {
    "fingerprint": "profile-1",
    "settings_fingerprint": "settings-1",
    "corpus": {"documents": 40, "fingerprint": "corpus-1"},
}


def _space() -> SpaceConfig:
    return SpaceConfig(key=SPACE, url="http://space:8080", endpoint="ep")


def _settings(**kwargs: Any) -> Settings:
    base: dict[str, Any] = {
        "filter_model": "",
        "judge_url": OPENROUTER,
        "judge_key": "sk-test",
        "judge_model": "anthropic/claude-opus-5",
        "judge_models": ["anthropic/claude-opus-5"],
        "concurrency": 2,
        "retrieval_eval": True,
    }
    return openrouter_settings(**{**base, **kwargs})


def _gold(file_name: str, sha: str | None, passage: str = "") -> dict[str, Any]:
    return {
        "version": 1,
        "control": False,
        "articles": [
            {
                "file_name": file_name,
                "fingerprint": {"scheme": "sha256-nfkc-nows", "sha256": sha}
                if sha
                else None,
            }
        ],
        "evidence": (
            [{"role": "answer", "match": "exact", "passages": [{"text": passage}]}]
            if passage
            else []
        ),
    }


def _pair(
    pair_id: str,
    question: str,
    *,
    answer: str = "Harbourton council",
    generator: str = "qa",
    gold: dict[str, Any] | None = None,
    grounded: bool = True,
) -> QaPair:
    context = f"Only in the archive. {answer}. {FOUND}" if grounded else "Unrelated."
    meta: dict[str, Any] = {"grading": GENERATORS[generator].grading}
    if gold is not None:
        meta["gold"] = gold
    return QaPair(
        id=pair_id,
        space=SPACE,
        generator=generator,
        task_type=GENERATORS[generator].task_type,
        doc_id="d1",
        file_name="a.md",
        question=question,
        answer=answer,
        context=context,
        meta=meta,
        status=PairStatus.PENDING.value,
        model="gen/model",
        question_hash=uuid.uuid4().hex,
    )


def _doc(file_name: str, text: str, score: float) -> dict[str, Any]:
    return {
        "document_id": f"{file_name}_0",
        "content": text,
        "metadata": {"file_name": file_name},
        "similarity_score": score,
    }


class _Space:
    """The endpoint: its search, its file check and its mode, with a log of
    which call came when."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, str]] = []
        self.files: dict[str, dict[str, Any]] = {
            "a.md": {"present": True, "documents": [{"content_sha256": "aa"}]},
            "b.md": {"present": True, "documents": [{"content_sha256": "new"}]},
        }
        self.file_check_down = False
        self.failing: set[str] = set()
        monkeypatch.setattr(endpoint, "search_endpoint", self.search)
        monkeypatch.setattr(endpoint, "endpoint_mode", lambda _space: "raw")
        monkeypatch.setattr(space_profile, "check_files", self.check_files)
        monkeypatch.setattr(control, "chat", self.judge)

    def search(self, _space: Any, query: str, **_: Any) -> endpoint.SearchReply:
        self.calls.append(("search", query))
        if query in self.failing:
            return endpoint.SearchReply([], 0.2, "HTTP 500: the index is down")
        return endpoint.SearchReply(
            [_doc("x.md", "noise", 0.9), _doc("a.md", FOUND, 0.8)], 0.05
        )

    def check_files(self, _space: Any, files: list[str]) -> dict[str, Any]:
        if self.file_check_down:
            raise space_profile.SpaceProfileError("HTTP 404: no file check")
        return {name: self.files.get(name, {"present": False}) for name in files}

    def archive(self, question: str) -> list[str]:
        self.calls.append(("archive", question))
        return [FOUND] if "lighthouse" in question else []

    def judge(self, _system: str, user: str, **_: Any) -> tuple[str, dict[str, Any]]:
        found = FOUND in user
        return f'{{"answered": {str(found).lower()}, "where": "x"}}', {}


def _screen(space: _Space, evaluator: retrieval_eval.Evaluator) -> FilterSummary:
    return filter_stage.filter_pending(
        _space(),
        settings=_settings(),
        retrieve=space.archive,
        job_id=JOB,
        measure=evaluator,
    )


def _measured() -> dict[str, RetrievalEvalResult]:
    with session_scope() as session:
        rows = list(session.scalars(select(RetrievalEvalResult)))
        evals = {
            row.id
            for row in session.scalars(
                select(RetrievalEval).where(RetrievalEval.target == SPACE)
            )
        }
        session.expunge_all()
    return {row.qa_id: row for row in rows if row.eval_id in evals}


def _pair_status(pair_id: str) -> str:
    with session_scope() as session:
        row = session.get(QaPair, pair_id)
        assert row is not None
        return row.status


@pytest.mark.needs_db
def test_the_search_is_measured_after_grounding_and_before_the_archive_check(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(monkeypatch)
    add_rows(
        _pair("ok", ANSWERABLE, gold=_gold("a.md", "aa", FOUND)),
        _pair("ungrounded", "Who?", gold=_gold("a.md", "aa"), grounded=False),
    )

    _screen(space, retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB))

    assert space.calls == [("search", ANSWERABLE), ("archive", ANSWERABLE)]
    measured = _measured()
    assert set(measured) == {"ok"}
    row = measured["ok"]
    assert row.status == Status.MEASURED.value
    assert (row.first_article, row.first_answer) == (2, 2)
    assert row.article_ranks == [2] and row.answer_ranks == [2]
    assert row.latency_ms == 50.0
    assert [r["file_name"] for r in row.results] == ["x.md", "a.md"]
    assert _pair_status("ungrounded") == PairStatus.REJECTED.value


@pytest.mark.needs_db
def test_a_question_the_archive_check_rejects_is_still_measured(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(monkeypatch)
    add_rows(
        _pair("nonsense", NONSENSE, answer="$40 million", gold=_gold("a.md", "aa"))
    )

    _screen(space, retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB))

    assert _pair_status("nonsense") == PairStatus.REJECTED.value
    assert _measured()["nonsense"].status == Status.MEASURED.value


@pytest.mark.needs_db
def test_control_questions_and_questions_without_gold_are_not_searched(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(monkeypatch)
    add_rows(
        _pair(
            "control",
            "What colour is the lighthouse's passport?",
            generator="unanswerable_property",
            gold={**_gold("a.md", "aa"), "control": True},
        ),
        _pair("old", ANSWERABLE),
    )
    evaluator = retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB)

    _screen(space, evaluator)

    assert [call for call in space.calls if call[0] == "search"] == []
    assert _measured() == {}
    # Nothing measured: no eval, no point in the history.
    assert evaluator.finish() is None


@pytest.mark.needs_db
def test_a_failed_search_is_an_error_not_a_miss(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(monkeypatch)
    space.failing = {NONSENSE}
    add_rows(
        _pair("ok", ANSWERABLE, gold=_gold("a.md", "aa", FOUND)),
        _pair("down", NONSENSE, answer="$40 million", gold=_gold("a.md", "aa")),
    )
    evaluator = retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB)

    _screen(space, evaluator)
    figures = evaluator.finish()

    row = _measured()["down"]
    assert row.status == Status.SEARCH_ERROR.value
    assert row.error == "HTTP 500: the index is down"
    assert row.first_article is None
    assert figures is not None
    assert (figures["measured"], figures["search_errors"]) == (1, 1)
    assert figures["by_article"]["questions"] == 1
    assert figures["by_article"]["recall"] == 1.0


@pytest.mark.needs_db
def test_the_file_check_excludes_missing_and_changed_articles(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(monkeypatch)
    add_rows(
        _pair("same", ANSWERABLE, gold=_gold("a.md", "aa")),
        _pair("changed", "Who lit the lighthouse?", gold=_gold("b.md", "bb")),
        _pair("missing", "Who painted the lighthouse?", gold=_gold("c.md", "cc")),
    )
    evaluator = retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB)

    _screen(space, evaluator)
    figures = evaluator.finish()

    statuses = {qa: row.status for qa, row in _measured().items()}
    assert statuses == {
        "same": Status.MEASURED.value,
        "changed": Status.ARTICLE_CHANGED.value,
        "missing": Status.ARTICLE_MISSING.value,
    }
    assert [q for kind, q in space.calls if kind == "search"] == [ANSWERABLE]
    assert figures is not None
    assert figures["excluded"] == {"article_missing": 1, "article_changed": 1}
    assert figures["files_checked"] is True


@pytest.mark.needs_db
def test_without_the_file_check_every_question_is_searched(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(monkeypatch)
    space.file_check_down = True
    add_rows(_pair("missing", ANSWERABLE, gold=_gold("c.md", "cc")))
    evaluator = retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB)

    _screen(space, evaluator)
    figures = evaluator.finish()

    assert _measured()["missing"].status == Status.MEASURED.value
    assert figures is not None and figures["files_checked"] is False


@pytest.mark.needs_db
def test_a_question_screened_twice_in_a_run_is_measured_once(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(monkeypatch)
    pair = _pair("ok", ANSWERABLE, gold=_gold("a.md", "aa"))
    evaluator = retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB)

    evaluator(pair)
    evaluator(pair)

    assert len([c for c in space.calls if c[0] == "search"]) == 1
    assert list(_measured()) == ["ok"]


def _job(job_id: str, created: datetime, **params: Any) -> Job:
    return Job(
        id=job_id,
        target=KEY,
        state=JobState.SUCCEEDED.value,
        params=params,
        created_at=created,
        finished_at=created,
    )


@pytest.mark.needs_db
def test_the_eval_takes_the_profile_from_the_job_snapshot(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _Space(monkeypatch)
    add_rows(_job(JOB, datetime.now(UTC), **{job_params.SEARCH_PROFILE: PROFILE}))
    pair = _pair("ok", ANSWERABLE, gold=_gold("a.md", "aa"))
    evaluator = retrieval_eval.Evaluator(_space(), _settings(), job_id=JOB)

    evaluator(pair)
    figures = evaluator.finish()

    assert figures is not None
    assert figures["job_id"] == JOB
    assert figures["settings_fingerprint"] == "settings-1"
    assert figures["corpus_fingerprint"] == "corpus-1"
    with session_scope() as session:
        row = session.scalar(select(RetrievalEval).where(RetrievalEval.job_id == JOB))
        assert row is not None
        assert row.profile == PROFILE
        assert row.settings["similarity_threshold"] == _settings().similarity_threshold
        assert row.summary is not None and row.summary["statuses"]["measured"] == 1


def _measure_job(
    monkeypatch: pytest.MonkeyPatch, job_id: str, profile: dict[str, Any], hits: bool
) -> None:
    """One run that measured one question: a hit at rank 1, or a miss."""
    space = _Space(monkeypatch)
    if not hits:
        space.files["z.md"] = space.files["a.md"]
    monkeypatch.setattr(space_profile, "search_profile", lambda _s, **_k: profile)
    gold = _gold("a.md" if hits else "z.md", "aa")
    evaluator = retrieval_eval.Evaluator(_space(), _settings(), job_id=job_id)
    evaluator(_pair(f"q-{job_id}", ANSWERABLE, gold=gold))
    assert evaluator.finish() is not None


@pytest.mark.needs_db
def test_the_run_report_carries_the_block_and_the_history_has_a_point_per_run(
    clean: None, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = console_auth(client, KEY)
    now = datetime.now(UTC)
    add_rows(_job(JOB, now - timedelta(days=1)), _job(OTHER_JOB, now))
    _measure_job(monkeypatch, JOB, PROFILE, hits=True)
    grown = {**PROFILE, "fingerprint": "profile-2", "corpus": {"fingerprint": "c2"}}
    _measure_job(monkeypatch, OTHER_JOB, grown, hits=False)

    report = client.get(f"/console/report/runs/{JOB}", headers=headers)
    assert report.status_code == 200, report.text
    block = report.json()["retrieval"]
    assert block["k"] == 5 and block["metrics_version"] == 1
    assert block["by_article"]["recall"] == 1.0
    assert block["by_article"]["recall_ci"] == [1.0, 1.0]
    assert block["by_article"]["mrr"] == 0.5
    assert block["by_answer"]["questions"] == 0

    history = client.get(f"/targets/{KEY}/retrieval-history", headers=AUTH)
    assert history.status_code == 200, history.text
    points = history.json()["points"]
    assert [p["job_id"] for p in points] == [JOB, OTHER_JOB]
    assert [p["by_article"]["recall"] for p in points] == [1.0, 0.0]
    # The same search settings on a grown corpus: the corpus moved, not search.
    assert [p["settings_fingerprint"] for p in points] == ["settings-1"] * 2
    assert [p["corpus_fingerprint"] for p in points] == ["corpus-1", "c2"]
    assert points[0]["corpus_documents"] == 40

    console = client.get("/console/report/retrieval-history", headers=headers)
    assert console.status_code == 200
    assert [p["job_id"] for p in console.json()["points"]] == [JOB, OTHER_JOB]


def test_measure_hands_the_stage_to_the_build_and_the_filter_only_when_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def build(*_a: Any, **kw: Any) -> GenerationReport:
        seen["build"] = kw.get("measure")
        return GenerationReport(space=SPACE)

    def screen(*_a: Any, **kw: Any) -> FilterSummary:
        seen["filter"] = kw.get("measure")
        return FilterSummary(space=SPACE)

    monkeypatch.setattr(scheduler, "generate_for_space", build)
    monkeypatch.setattr(scheduler, "filter_and_rotate", screen)
    monkeypatch.setattr(scheduler, "check_perimeter", lambda _c: None)
    monkeypatch.setattr(scheduler, "subject_providers", lambda _c: [])
    monkeypatch.setattr(scheduler, "judge_providers", lambda _c: [])
    monkeypatch.setattr(scheduler, "record_generation", lambda *_a: None)

    scheduler.measure(_space(), _settings(), generate=True, evaluate=False)
    assert isinstance(seen["build"], retrieval_eval.Evaluator)
    assert seen["filter"] is seen["build"]

    scheduler.measure(
        _space(), _settings(retrieval_eval=False), generate=True, evaluate=False
    )
    assert seen["build"] is None and seen["filter"] is None
