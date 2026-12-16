"""The web check by a panel of models, and "contradicts the web".

With ``web_check_panel`` the models are asked one after another, each with its
own search, and the first that answers rejects the question; a tested model
never sits on the panel. A model that gives another value for the asked fact
with sources marks the question "contradicts the web": kept and flagged, or
rejected (``web_check_disagreement``). Models stubbed.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from syft_benchmark.config import PairStatus, Settings, SpaceConfig, StatusReason
from syft_benchmark.control import refusals
from syft_benchmark.db import QaPair, session_scope
from syft_benchmark.db.models import Job
from syft_benchmark.generation import filter_stage, web_check
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.llm import LLMError, cost
from syft_benchmark.llm.roles import panel_models, panel_refusal
from syft_benchmark.report import export_xlsx, job_params
from syft_benchmark.runs import judge as run_judge

from fakes import OPENROUTER, openrouter_settings

SPACE = "pytest-web-check-panel"
FIRST = "openai/gpt-5.1"
SECOND = "google/gemini-3-flash"
THIRD = "x-ai/grok-5"
TESTED = "mistralai/mistral-large"


def _settings(**kwargs: Any) -> Settings:
    base: dict[str, Any] = {
        "filter_model": FIRST,
        "judge_url": OPENROUTER,
        "judge_key": "sk-test",
        "judge_model": "anthropic/claude-opus-5",
        "subject_models": [TESTED],
        "concurrency": 2,
    }
    return openrouter_settings(**{**base, **kwargs})


def _pair(pair_id: str, generator: str = "qa") -> QaPair:
    return QaPair(
        id=pair_id,
        space=SPACE,
        generator=generator,
        task_type=GENERATORS[generator].task_type,
        doc_id="d1",
        question=f"Question {pair_id}: how many visitors came in 2025?",
        answer="12,000 visitors",
        context="The museum had 12,000 visitors in 2025.",
        meta={"grading": GENERATORS[generator].grading},
        status=PairStatus.PENDING.value,
        model="test-model",
        question_hash=uuid.uuid4().hex,
    )


class _Panel:
    """Each web check model answers; the judge reads which model it was from
    the answer. ``right``: models that answer right; ``disagree``: models
    that give another, sourced value; ``down``: models whose call fails."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        right: set[str] = frozenset(),  # type: ignore[assignment]
        disagree: set[str] = frozenset(),  # type: ignore[assignment]
        down: set[str] = frozenset(),  # type: ignore[assignment]
        citations: list[dict[str, str]] | None = None,
    ) -> None:
        self.right, self.disagree, self.down = right, disagree, down
        self.citations = (
            citations
            if citations is not None
            else [{"url": "https://stats.example.gov/visitors", "title": "Stats"}]
        )
        self.asked: list[str] = []
        self.judged: list[tuple[str, str]] = []
        monkeypatch.setattr(web_check, "chat", self.web_chat)
        monkeypatch.setattr(run_judge, "chat", self.judge_chat)

    def web_chat(
        self, system: str, user: str, **kwargs: Any
    ) -> tuple[str, dict[str, Any]]:
        model = kwargs["provider"].model
        self.asked.append(model)
        if model in self.down:
            raise LLMError("the provider is down")
        usage = {
            "web_search": True,
            "citations": self.citations,
            "cost_usd": 0.01,
        }
        return f"answer by {model}", usage

    def judge_chat(
        self, system: str, user: str, **_: Any
    ) -> tuple[str, dict[str, Any]]:
        self.judged.append((system, user))
        model = next(
            m for m in (FIRST, SECOND, THIRD, TESTED) if f"answer by {m}" in user
        )
        right = "true" if model in self.right else "false"
        disagrees = "true" if model in self.disagree else "false"
        return (
            f'{{"correct": {right}, "false_claims": {disagrees}, '
            f'"contradicts_with_source": {disagrees}, "reasoning": "stub {model}"}}',
            {"cost_usd": 0.002},
        )


# --- who sits on the panel ---------------------------------------------------


def test_the_panel_is_the_filter_model_alone_by_default() -> None:
    assert panel_models(_settings()) == [FIRST]
    assert panel_models(_settings(filter_model=None, web_check_panel=[SECOND])) == []
    assert panel_models(_settings(web_check_panel=[SECOND, FIRST, SECOND])) == [
        FIRST,
        SECOND,
    ]


def test_a_tested_model_is_refused_and_never_asked() -> None:
    conf = _settings(web_check_panel=[SECOND, TESTED])
    reason = panel_refusal(conf)
    assert reason is not None and TESTED in reason
    assert panel_models(conf) == [FIRST, SECOND]
    assert panel_refusal(_settings(web_check_panel=[SECOND])) is None
    with pytest.raises(HTTPException) as refused:
        refusals.refuse_tested_in_panel(conf)
    assert refused.value.status_code == 422


# --- one pair through the panel ----------------------------------------------


def test_one_model_keeps_the_old_record(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _Panel(monkeypatch)
    checker = web_check.WebChecker(_settings())

    verdict = checker.check(_pair("p1"))

    assert verdict is not None and verdict.answerable is False
    assert stub.asked == [FIRST]
    record = verdict.meta["web_check"]
    assert record["model"] == FIRST
    assert "panel" not in record and "panel_verdicts" not in record
    # The main run's prompt with the web check's one extra question.
    system, user = stub.judged[0]
    assert "contradicts_with_source" in system
    assert "https://stats.example.gov/visitors" in user


def test_a_later_model_that_answers_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _Panel(monkeypatch, right={SECOND})
    checker = web_check.WebChecker(_settings(web_check_panel=[SECOND, THIRD]))

    verdict = checker.check(_pair("p1"))

    assert verdict is not None and verdict.answerable is True
    assert verdict.note == web_check.WEB_ANSWERABLE
    # The first that answers ends the check: the third is not asked.
    assert stub.asked == [FIRST, SECOND]
    record = verdict.meta["web_check"]
    assert record["model"] == SECOND
    assert record["panel"] == [FIRST, SECOND, THIRD]
    assert [(v["model"], v["rejects"]) for v in record["panel_verdicts"]] == [
        (FIRST, False),
        (SECOND, True),
    ]
    # Each model's cost: its answer and its grading.
    assert checker.summary.cost_by_model == {FIRST: 0.012, SECOND: 0.012}
    assert checker.summary.removed == 1


def test_a_failed_model_leaves_the_pair_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Panel(monkeypatch, down={SECOND})
    checker = web_check.WebChecker(_settings(web_check_panel=[SECOND, THIRD]))

    verdict = checker.check(_pair("p1"))

    assert verdict is not None and verdict.answerable is None
    record = verdict.meta["web_check"]
    assert record["model"] == SECOND and record["error"]
    assert checker.summary.failed == 1


def test_a_failed_model_does_not_save_a_pair_another_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Panel(monkeypatch, right={THIRD}, down={SECOND})
    checker = web_check.WebChecker(_settings(web_check_panel=[SECOND, THIRD]))

    verdict = checker.check(_pair("p1"))

    assert verdict is not None and verdict.answerable is True
    assert verdict.meta["web_check"]["model"] == THIRD


def test_the_whole_panel_must_have_passed_a_pair() -> None:
    conf = _settings(web_check_panel=[SECOND])
    alone = _pair("p1")
    alone.meta = {"web_check": {"model": FIRST, "verdict": "abstain"}}
    both = _pair("p2")
    both.meta = {
        "web_check": {
            "model": FIRST,
            "verdict": "abstain",
            "panel": [FIRST, SECOND],
        }
    }

    assert web_check.web_checked(alone, FIRST)
    assert not web_check.web_checked(alone, panel_models(conf))
    assert not web_check.passed_filter(alone, conf)
    assert web_check.passed_filter(both, conf)
    assert web_check.passed_filter(alone, _settings())


def test_a_panel_check_is_due_again_after_the_recheck_days() -> None:
    conf = _settings(web_check_panel=[SECOND], web_check_recheck_days=7)
    row = _pair("p1")
    row.meta = {
        "web_check": {
            "model": FIRST,
            "verdict": "abstain",
            "panel": [FIRST, SECOND],
            "checked_at": "2026-01-01T00:00:00+00:00",
        }
    }
    assert web_check.recheck_due(row, conf)


# --- contradicts the web -----------------------------------------------------


def test_a_sourced_other_value_is_flagged_and_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Panel(monkeypatch, disagree={SECOND})
    checker = web_check.WebChecker(_settings(web_check_panel=[SECOND]))

    verdict = checker.check(_pair("p1"))

    assert verdict is not None
    assert verdict.answerable is False and verdict.disagrees is True
    record = verdict.meta["web_check"]
    # The record shown is the model that disagrees.
    assert record["model"] == SECOND
    assert record["disagrees"] is True and record["disagreement"].startswith("stub")
    assert checker.summary.flagged == 1 and checker.summary.kept == 1


def test_a_sourced_other_value_is_rejected_when_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Panel(monkeypatch, disagree={FIRST})
    checker = web_check.WebChecker(_settings(web_check_disagreement="reject"))

    verdict = checker.check(_pair("p1"))

    assert verdict is not None and verdict.answerable is True
    assert verdict.note == web_check.WEB_DISAGREES
    assert filter_stage._removal(_pair("p1"), verdict) == (
        StatusReason.WEB_DISAGREES,
        web_check.WEB_DISAGREES,
    )


def test_an_other_value_from_mirrors_only_is_not_flagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Panel(
        monkeypatch,
        disagree={FIRST},
        citations=[{"url": "https://mirror.example/story", "title": "Reprint"}],
    )
    checker = web_check.WebChecker(
        _settings(web_check_mirror_domains=["mirror.example"])
    )

    verdict = checker.check(_pair("p1"))

    assert verdict is not None and verdict.answerable is False
    assert verdict.disagrees is False
    assert "disagrees" not in verdict.meta["web_check"]


def test_the_main_run_judge_is_not_asked_about_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _Panel(monkeypatch)
    graded = run_judge.grade(
        "How many visitors?",
        "12,000 visitors",
        f"answer by {FIRST}",
        settings=_settings(),
        judge=web_check.WebChecker(_settings()).judge,
    )
    assert graded.disagrees is None
    system, user = stub.judged[0]
    assert "contradicts_with_source" not in system
    assert "Sources the answer cites" not in user


def test_the_meter_keeps_each_web_check_models_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Panel(monkeypatch)
    checker = web_check.WebChecker(_settings(web_check_panel=[SECOND]))
    with cost.cost_meter("job") as meter:
        checker.check(_pair("p1"))
    assert meter.web_check_by_model == {
        FIRST: pytest.approx(0.012),
        SECOND: pytest.approx(0.012),
    }


# --- the job's params --------------------------------------------------------


def test_the_launch_keeps_the_panel_and_the_screening_version() -> None:
    conf = _settings(web_check_panel=[SECOND, TESTED])
    snapshot = job_params.judging_snapshot(conf)
    assert snapshot[job_params.WEB_CHECK_PANEL] == [FIRST, SECOND]
    assert snapshot[job_params.SCREENING_VERSION] == 2

    job = Job(id="j1", target=SPACE, kind="pipeline", params=snapshot)
    gate = job_params.job_gate(job)
    assert gate is not None and panel_models(gate) == [FIRST, SECOND]


def test_the_hash_moves_with_the_panel_and_a_rejecting_disagreement() -> None:
    def hashed(**kwargs: Any) -> str:
        return job_params.fingerprint(_settings(**kwargs))[job_params.SETTINGS_HASH]

    base = hashed()
    # The defaults hash like a snapshot without the fields.
    bare = job_params.settings_snapshot(_settings())
    for key in ("web_check_panel", "web_check_disagreement"):
        bare.pop(key)
    assert job_params.settings_hash(bare) == base
    assert hashed(web_check_panel=[SECOND]) != base
    assert hashed(web_check_disagreement="reject") != base


def test_the_export_lists_each_panel_verdict() -> None:
    text = export_xlsx._panel_verdicts(
        [
            {"model": FIRST, "verdict": "abstain", "rejects": False},
            {"model": SECOND, "verdict": "hallucinate", "disagrees": True},
            {"model": THIRD, "error": "down"},
        ]
    )
    assert text.splitlines() == [
        f"{FIRST}: abstain",
        f"{SECOND}: hallucinate, contradicts the web",
        f"{THIRD}: down",
    ]


# --- end to end --------------------------------------------------------------


def _space() -> SpaceConfig:
    return SpaceConfig(key=SPACE, url="http://space:8080", endpoint="ep")


def _rows() -> dict[str, QaPair]:
    with session_scope() as session:
        rows = list(
            session.execute(select(QaPair).where(QaPair.space == SPACE)).scalars()
        )
        for row in rows:
            session.expunge(row)
    return {row.id: row for row in rows}


@pytest.mark.needs_db
def test_the_filter_pass_rejects_by_panel_and_flags_disagreement(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    with session_scope() as session:
        session.add_all([_pair("answered"), _pair("disputed"), _pair("kept")])
    stub = _Panel(monkeypatch)

    def judge_chat(system: str, user: str, **_: Any) -> tuple[str, dict[str, Any]]:
        right = "Question answered:" in user and f"answer by {SECOND}" in user
        disputed = "Question disputed:" in user and f"answer by {FIRST}" in user
        return (
            f'{{"correct": {str(right).lower()}, '
            f'"contradicts_with_source": {str(disputed).lower()}}}',
            {},
        )

    monkeypatch.setattr(run_judge, "chat", judge_chat)
    conf = _settings(web_check_panel=[SECOND])

    report = filter_stage.filter_pending(_space(), settings=conf)
    rows = _rows()

    answered = rows["answered"]
    assert answered.status == PairStatus.REJECTED.value
    assert answered.status_reason == StatusReason.WEB_ANSWERABLE.value
    assert answered.meta["web_check"]["model"] == SECOND

    disputed = rows["disputed"]
    assert disputed.status == PairStatus.ACTIVE.value
    assert disputed.status_note == web_check.FLAGGED_NOTE
    assert disputed.meta["web_check"]["disagrees"] is True
    assert web_check.passed_filter(disputed, conf)

    assert rows["kept"].status == PairStatus.ACTIVE.value
    assert web_check.passed_filter(rows["kept"], conf)
    assert report.web is not None and report.web.flagged == 1
    assert sorted(stub.asked) == sorted([FIRST, SECOND] * 3)
