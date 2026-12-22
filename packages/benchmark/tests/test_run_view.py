"""The results read API: one run's figures, its questions and its document."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from syft_benchmark.config import (
    JobState,
    JudgePolicy,
    PairStatus,
    StatusReason,
)
from syft_benchmark.db import (
    Job,
    QaPair,
    Result,
    Run,
    RunAggregate,
    Target,
    session_scope,
)
from syft_benchmark.report import job_params, run_view

from support import console_auth

KEY = "pytest-run-view-a"
KEY2 = "pytest-run-view-b"
JOB = "rv-job"
T0 = datetime(2026, 9, 1, 6, 0, tzinfo=UTC)
M1, M2 = "vendor/model-one", "other/model-two"
J1, J2 = "judge/primary", "judge/second"


pytestmark = pytest.mark.needs_db


class Seed:
    """Writes a job's pairs and answers with a running clock."""

    def __init__(self, job: str = JOB, *, space: str = KEY) -> None:
        self.job = job
        self.space = space
        self.clock = T0
        self.rows: list[Any] = []
        self.n = 0
        self.response_type = ""

    def pair(self, qa: str, *, generator: str = "qa", **extra: Any) -> None:
        self.rows.append(
            QaPair(
                id=qa,
                space=self.space,
                generator=generator,
                document_title=extra.pop("title", f"Article {qa}"),
                file_name=extra.pop("file_name", f"{qa}.md"),
                doc_id=extra.pop("doc_id", f"doc-{qa}"),
                question=extra.pop("question", f"Question {qa}?"),
                answer=extra.pop("answer", f"Answer {qa}"),
                context=f"Context of {qa}.",
                status=extra.pop("status", PairStatus.ACTIVE.value),
                model="gen/model",
                question_hash=qa,
                **extra,
            )
        )

    def answer(
        self,
        qa: str,
        model: str,
        arm: str,
        verdict: str,
        *,
        judge: str = J1,
        block: str = "direct",
        answer: str = "an answer",
        extra: dict[str, Any] | None = None,
        hit: bool | None = None,
        rank: int | None = None,
        retrieved: list[dict[str, Any]] | None = None,
        reasoning: str = "",
        params: dict[str, Any] | None = None,
    ) -> str:
        self.n += 1
        self.clock += timedelta(seconds=1)
        run_id = f"{self.job}-run-{self.n}"
        result_id = f"{self.job}-res-{self.n}"
        mode = {"alone": "closed_book", "with": "model_with_context"}.get(arm, arm)
        self.rows.append(
            Run(
                id=run_id,
                space=self.space,
                job_id=self.job,
                context_mode=mode,
                block=block,
                model=model,
                judge_model=judge,
                params=(
                    params
                    if params is not None
                    else {"context_docs": 2, "denial_rounds": 3}
                ),
            )
        )
        self.rows.append(
            Result(
                id=result_id,
                run_id=run_id,
                qa_id=qa,
                space=self.space,
                answer=answer,
                endpoint_response_type=self.response_type,
                verdict=verdict,
                reasoning=reasoning,
                judge_model=judge,
                model=model,
                retrieval_hit=hit,
                retrieval_rank=rank,
                retrieved=retrieved or [],
                extra=extra or {},
                created_at=self.clock,
            )
        )
        return result_id

    def save(self, state: str = JobState.SUCCEEDED.value, **job: Any) -> None:
        with session_scope() as session:
            session.add(
                Job(
                    id=self.job,
                    target=self.space,
                    state=state,
                    created_at=job.pop("created_at", T0),
                    finished_at=T0 + timedelta(hours=1),
                    **job,
                )
            )
            pairs = [r for r in self.rows if isinstance(r, QaPair)]
            session.add_all(pairs)
            session.flush()
            session.add_all([r for r in self.rows if isinstance(r, Run)])
            session.flush()
            session.add_all([r for r in self.rows if isinstance(r, Result)])


def _report(client: TestClient, auth: dict[str, str], job: str = JOB) -> Any:
    got = client.get(f"/console/report/runs/{job}", headers=auth)
    assert got.status_code == 200, got.text
    return got.json()


def _model(report: dict[str, Any], model: str) -> dict[str, Any]:
    return next(m for m in report["models"] if m["model"] == model)


def test_counted_verdict_prefers_override_then_primary(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.pair("q2")
    judged = seed.answer("q1", M1, "alone", "hallucinate", judge=J1)
    seed.answer("q1", M1, "alone", "correct", judge=J2)
    seed.answer("q1", M1, "with", "correct", judge=J1)
    # No primary verdict here: the next judge counts.
    seed.answer("q2", M1, "alone", "correct", judge=J2)
    seed.answer("q2", M1, "with", "abstain", judge=J1)
    seed.save()

    report = _report(client, auth)
    assert report["judges"] == [J1, J2]
    m1 = _model(report, M1)
    assert (m1["right_alone"], m1["graded_alone"]) == (1, 2)
    assert (m1["right_with"], m1["graded_with"]) == (1, 2)
    assert m1["rate_alone"] == 0.5 and m1["lift"] == 0
    assert m1["checks"]["answers"] == 1 and m1["checks"]["judges_agreed"] == 0

    overridden = client.post(
        f"/console/results/{judged}/verdict",
        json={"verdict": "correct", "reasoning": "it is right"},
        headers=auth,
    )
    assert overridden.status_code == 200, overridden.text
    m1 = _model(_report(client, auth), M1)
    assert m1["right_alone"] == 2 and m1["rate_alone"] == 1.0
    assert m1["lift"] == -50

    detail = client.get(
        f"/console/report/runs/{JOB}/questions/q1", params={"model": M1}, headers=auth
    ).json()
    assert detail["question"]["overridden"] is True
    assert detail["arms"]["alone"]["verdict"] == "correct"
    assert detail["arms"]["alone"]["result_id"] == judged
    assert detail["arms"]["alone"]["override"]["verdict"] == "correct"
    assert [j["model"] for j in detail["judges"]] == [J1, J2]
    assert detail["judges"][0]["primary"] is True
    assert detail["judges"][0]["alone"] == "hallucinate"
    assert detail["judges_agreed"] is False


def test_pending_and_technical_stay_out_of_rates(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    for qa in ("q1", "q2", "q3", "q4"):
        seed.pair(qa)
    seed.answer("q1", M1, "with", "correct")
    seed.answer("q2", M1, "with", "pending", judge="")
    seed.answer("q3", M1, "with", "technical")
    seed.answer("q4", M1, "with", "technical", answer="ERROR: timed out")
    seed.save()

    m1 = _model(_report(client, auth), M1)
    assert m1["graded_with"] == 1 and m1["rate_with"] == 1.0
    assert (m1["pending"], m1["technical"]) == (1, 2)
    assert m1["tally"]["with"] == {
        "correct": 1,
        "abstain": 0,
        "hallucinate": 0,
        "web_sourced": 0,
        "incomplete": 0,
        "pending": 1,
        "technical": 2,
        "graded": 1,
    }
    assert m1["asked"] == 4


def test_a_failed_model_carries_the_reason(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    for qa in ("q1", "q2"):
        seed.pair(qa)
        seed.answer(qa, M1, "alone", "correct")
        seed.answer(qa, M1, "with", "correct")
        refused = "ERROR: x/y -> 400: Model call failed: invalid request (400)"
        seed.answer(qa, M2, "alone", "technical", answer=refused)
    seed.save()

    report = _report(client, auth)
    assert _model(report, M1)["failure"] is None
    assert _model(report, M2)["failure"] == {
        "label": "Request refused",
        "detail": "2 answers failed: the provider refused the request "
        "(Model call failed: invalid request (400)).",
    }
    summary = next(m for m in report["run"]["models"] if m["model"] == M2)
    assert summary["failure"]["label"] == "Request refused"


@pytest.mark.parametrize(
    ("answer", "label"),
    [
        ("ERROR: m -> 402: Insufficient credits", "Out of credits"),
        ("ERROR: m -> 401: No auth credentials found", "Key refused"),
        ("ERROR: m -> 403: Key is disabled", "Access refused"),
        (
            "ERROR: m -> 403: Web search was blocked by the search provider's "
            "content policy",
            "Blocked by content policy",
        ),
        (
            "ERROR: m: m returned an empty answer "
            "(finish_reason=length, max_tokens=32768)",
            "Out of tokens",
        ),
        ("ERROR: m: m returned an empty answer (finish_reason=stop)", "No answer"),
        ("ERROR: m -> 400: m is not a valid model ID", "Unknown model"),
        ("ERROR: m: m -> 429: Rate limit exceeded", "Rate limited"),
        ("ERROR: m: ReadTimeout: timed out", "Timed out"),
        ("ERROR: m: connection reset", "Call failed"),
    ],
)
def test_failure_labels(answer: str, label: str) -> None:
    failure = run_view.failure_of(answer, 1)
    assert failure["label"] == label
    assert failure["detail"].startswith("1 answer failed: ")


def test_incomplete_is_graded_but_neither_right_nor_made_up(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    for qa in ("q1", "q2"):
        seed.pair(qa, generator="tiered_explanation")
    seed.answer("q1", M1, "alone", "incomplete")
    seed.answer("q1", M1, "with", "correct")
    seed.answer("q2", M1, "alone", "hallucinate")
    # The primary judge's verdict counts, not the second one's.
    seed.answer("q2", M1, "with", "incomplete", judge=J1)
    seed.answer("q2", M1, "with", "correct", judge=J2)
    seed.save()

    report = _report(client, auth)
    m1 = _model(report, M1)
    assert m1["tally"]["alone"]["incomplete"] == 1
    assert m1["tally"]["with"]["incomplete"] == 1
    assert (m1["graded_alone"], m1["graded_with"]) == (2, 2)
    assert (m1["rate_alone"], m1["rate_with"]) == (0.0, 0.5)
    assert (m1["made_up_alone"], m1["made_up_with"]) == (0.5, 0.0)
    assert m1["groups"] == {"fixed": 1, "either": 0, "still": 1, "worse": 0}


def test_trick_questions_are_in_the_totals_and_listed_last(
    client: TestClient, clean: Any
) -> None:
    """On a trick question "I don't know" is right; the web is left out."""
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.pair("t1", generator=run_view.TRICK_GENERATOR, expected_behavior="abstain")
    seed.pair("t2", generator=run_view.TRICK_GENERATOR, expected_behavior="abstain")
    seed.pair("t3", generator=run_view.TRICK_GENERATOR, expected_behavior="abstain")
    seed.answer("q1", M1, "with", "correct")
    seed.answer("t1", M1, "with", "hallucinate")
    seed.answer("t2", M1, "with", "abstain")
    seed.answer("t1", M1, "alone", "abstain")
    seed.answer("t3", M1, "with", "web_sourced")
    seed.save()

    report = _report(client, auth)
    m1 = _model(report, M1)
    assert m1["asked"] == 4
    assert (m1["right_with"], m1["graded_with"]) == (2, 3)
    assert (m1["right_alone"], m1["graded_alone"]) == (1, 1)
    assert m1["tally"]["with"]["web_sourced"] == 1
    assert m1["tally"]["with"]["hallucinate"] == 1
    (trick,) = [k for k in m1["kinds"] if k["generator"] == run_view.TRICK_GENERATOR]
    assert (trick["asked"], trick["right_with"], trick["graded_with"]) == (3, 1, 2)
    assert trick["web_with"] == 1
    checks = m1["checks"]
    assert (checks["trick_asked"], checks["trick_answered"]) == (3, 1)
    assert (checks["trick_alone_asked"], checks["trick_alone_answered"]) == (1, 0)
    assert report["funnel"]["trick"] == 3 and report["funnel"]["asked"] == 4
    assert report["run"]["questions"] == 4
    assert report["method"]["trick"] == 3

    url = f"/console/report/runs/{JOB}/questions"
    listed = client.get(url, params={"model": M1}, headers=auth).json()
    rows = listed["items"]
    assert [row["qa_id"] for row in rows] == ["q1", "t1", "t2", "t3"]
    assert [row["control"] for row in rows] == [False, True, True, True]
    expected = [row["expected_behavior"] for row in rows]
    assert expected == ["answer", "abstain", "abstain", "abstain"]
    # t1: "I don't know" alone (right), made up with the data (worse).
    assert [row["group"] for row in rows[1:]] == ["worse", None, None]
    assert listed["counts"]["all"] == 4 and listed["counts"]["worse"] == 1

    def ids(expected: str) -> list[str]:
        page = client.get(
            url, params={"model": M1, "expected": expected}, headers=auth
        ).json()
        return [row["qa_id"] for row in page["items"]]

    assert ids("abstain") == ["t1", "t2", "t3"]
    assert ids("answer") == ["q1"]
    assert ids("correct_premise") == []
    refused = client.get(url, params={"model": M1, "expected": "x"}, headers=auth)
    assert refused.status_code == 422


def test_the_question_set_ignores_the_pairs_status_now(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1", status=PairStatus.RETIRED.value)
    seed.pair("q2", status=PairStatus.REJECTED.value)
    seed.answer("q1", M1, "with", "correct")
    seed.answer("q2", M1, "with", "correct")
    seed.save()
    report = _report(client, auth)
    assert report["run"]["questions"] == 2
    assert _model(report, M1)["graded_with"] == 2


def test_the_funnel_counts_only_what_never_took_part(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    # Asked, then rotated out: not removed.
    seed.pair(
        "q1",
        job_id=JOB,
        status=PairStatus.RETIRED.value,
        status_reason=StatusReason.ROTATION.value,
    )
    seed.pair(
        "q2",
        job_id=JOB,
        status=PairStatus.REJECTED.value,
        status_reason=StatusReason.GROUNDING.value,
    )
    seed.pair(
        "q3",
        job_id=JOB,
        status=PairStatus.REJECTED.value,
        status_reason=StatusReason.GROUNDING.value,
    )
    seed.pair("q4", job_id=JOB, status=PairStatus.REJECTED.value)
    seed.pair(
        "t1",
        job_id=JOB,
        generator=run_view.TRICK_GENERATOR,
        status=PairStatus.REJECTED.value,
    )
    seed.answer("q1", M1, "with", "correct")
    seed.save()

    funnel = _report(client, auth)["funnel"]
    # Trick questions count like the rest.
    assert funnel["written"] == 5
    assert funnel["removed"] == {"grounding": 2, "other": 2}
    assert funnel["removed_total"] == 4
    assert funnel["asked"] == 1

    other = Seed("rv-reuse")
    other.answer("q1", M1, "with", "correct")
    other.save()
    funnel = _report(client, auth, "rv-reuse")["funnel"]
    assert funnel["written"] is None and funnel["removed_total"] is None


def test_the_run_by_material_type(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    news, column = {"material_type": "news"}, {"material_type": "column"}
    seed.pair("n1", job_id=JOB, meta=news)
    seed.pair("n2", job_id=JOB, meta=news)
    # Rejected by a check: written, not kept.
    seed.pair(
        "n3",
        job_id=JOB,
        meta=news,
        status=PairStatus.REJECTED.value,
        status_reason=StatusReason.QUALITY.value,
    )
    # Taken out by the set cap: it passed, so it is kept.
    seed.pair(
        "n4",
        job_id=JOB,
        meta=news,
        status=PairStatus.REJECTED.value,
        status_reason=StatusReason.ROTATION.value,
    )
    seed.pair("c1", job_id=JOB, meta=column)
    # No type named: counted under "unknown".
    seed.pair("u1", job_id=JOB)
    for qa, alone, with_ in (
        ("n1", "abstain", "correct"),
        ("n2", "correct", "correct"),
        ("c1", "correct", "hallucinate"),
        ("u1", "abstain", "abstain"),
    ):
        seed.answer(qa, M1, "alone", alone)
        seed.answer(qa, M1, "with", with_)
    seed.answer("n1", M2, "alone", "abstain")
    seed.answer("n1", M2, "with", "correct")
    articles = [
        {"doc_id": "a", "material_type": "news", "excluded": False},
        {"doc_id": "b", "material_type": "news", "excluded": False},
        {"doc_id": "c", "material_type": "column", "excluded": False},
        {"doc_id": "d", "material_type": "guide", "excluded": True},
    ]
    seed.save(params={job_params.ARTICLES: articles})

    report = _report(client, auth)
    by_type = {r["material_type"]: r for r in report["materials"]}
    assert [r["material_type"] for r in report["materials"]] == [
        "news",
        "column",
        "guide",
        "unknown",
    ]
    news_row = by_type["news"]
    assert (news_row["articles"], news_row["excluded"]) == (2, 0)
    assert (news_row["written"], news_row["kept"], news_row["yield"]) == (4, 3, 0.75)
    # Both models pooled: 3 of 3 right with the data, 1 of 3 on their own.
    assert news_row["asked"] == 2
    assert (news_row["rate_alone"], news_row["rate_with"]) == (0.3333, 1.0)
    assert news_row["lift"] == 67
    assert by_type["column"]["lift"] == -100
    assert by_type["guide"]["excluded"] == 1
    assert by_type["guide"]["written"] == 0 and by_type["guide"]["asked"] == 0
    assert by_type["unknown"]["articles"] == 0
    assert by_type["unknown"]["asked"] == 1

    m1 = {r["material_type"]: r for r in _model(report, M1)["materials"]}
    assert list(m1) == ["news", "column", "unknown"]
    assert (m1["news"]["asked"], m1["news"]["lift"]) == (2, 50)
    assert _model(report, M2)["materials"][0]["material_type"] == "news"


def test_every_lift_carries_its_likely_range(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    news = {"material_type": "news"}
    outcomes = {
        "q1": ("hallucinate", "correct"),
        "q2": ("correct", "correct"),
        "q3": ("abstain", "abstain"),
        "q4": ("correct", "hallucinate"),
        "q5": ("hallucinate", "correct"),
        # Graded alone only: in the rates, not in the range.
        "q6": ("correct", "technical"),
    }
    for qa, (alone, with_) in outcomes.items():
        seed.pair(qa, job_id=JOB, meta=news)
        seed.answer(qa, M1, "alone", alone)
        seed.answer(qa, M1, "with", with_)
    # Never asked alone: nothing is paired.
    seed.answer("q1", M2, "with", "correct")
    seed.save()

    report = _report(client, auth)
    m1 = _model(report, M1)
    assert (m1["rate_alone"], m1["rate_with"], m1["lift"]) == (0.5, 0.6, 10)
    # Paired: 1 right in both, 2 fixed, 1 lost, 1 wrong in both.
    expected = {"lift_low": -36, "lift_high": 63}
    assert {k: m1[k] for k in expected} == expected
    (kind,) = m1["kinds"]
    assert {k: kind[k] for k in expected} == expected
    (own_type,) = m1["materials"]
    assert {k: own_type[k] for k in expected} == expected
    (pooled,) = (r for r in report["materials"] if r["material_type"] == "news")
    assert {k: pooled[k] for k in expected} == expected
    summary = next(m for m in report["run"]["models"] if m["model"] == M1)
    assert {k: summary[k] for k in expected} == expected

    m2 = _model(report, M2)
    assert m2["lift"] is None
    assert (m2["lift_low"], m2["lift_high"]) == (None, None)


def test_a_run_without_material_types_has_no_breakdown(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1", job_id=JOB)
    seed.answer("q1", M1, "with", "correct")
    seed.save()

    report = _report(client, auth)
    assert report["materials"] == []
    assert _model(report, M1)["materials"] == []


def test_groups_counts_and_paging(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    outcomes = {
        "q1": ("hallucinate", "correct"),  # fixed
        "q2": ("correct", "correct"),  # either
        "q3": ("abstain", "abstain"),  # still
        "q4": ("correct", "hallucinate"),  # worse
        "q5": ("hallucinate", "correct"),  # fixed
    }
    for qa in outcomes:
        seed.pair(qa, generator="qa" if qa == "q5" else "numeric_masking")
    for qa, (alone, with_) in outcomes.items():
        seed.answer(qa, M1, "alone", alone)
        seed.answer(qa, M1, "with", with_)
    seed.save()

    report = _report(client, auth)
    assert _model(report, M1)["groups"] == {
        "fixed": 2,
        "either": 1,
        "still": 1,
        "worse": 1,
    }
    kinds = _model(report, M1)["kinds"]
    # Registry order, not lift: numeric_masking comes before qa.
    assert [k["generator"] for k in kinds] == ["numeric_masking", "qa"]
    assert kinds[0]["rate_alone"] == 0.5 and kinds[0]["graded_with"] == 4
    assert kinds[1]["lift"] == 100

    url = f"/console/report/runs/{JOB}/questions"
    page = client.get(
        url, params={"model": M1, "limit": 2, "offset": 2}, headers=auth
    ).json()
    assert [r["n"] for r in page["items"]] == [3, 4]
    assert page["total"] == 5
    assert page["counts"] == {"all": 5, "fixed": 2, "either": 1, "still": 1, "worse": 1}

    fixed = client.get(url, params={"model": M1, "group": "fixed"}, headers=auth)
    assert [r["qa_id"] for r in fixed.json()["items"]] == ["q1", "q5"]
    assert fixed.json()["counts"]["all"] == 5

    kind = client.get(url, params={"model": M1, "generator": "qa"}, headers=auth)
    assert kind.json()["counts"] == {
        "all": 1,
        "fixed": 1,
        "either": 0,
        "still": 0,
        "worse": 0,
    }
    found = client.get(url, params={"model": M1, "q": "ANSWER q3"}, headers=auth)
    assert [r["qa_id"] for r in found.json()["items"]] == ["q3"]

    assert client.get(url, params={"model": "nobody"}, headers=auth).status_code == 404
    assert (
        client.get(url, params={"model": M1, "limit": 101}, headers=auth).status_code
        == 422
    )


def test_checks_from_the_extra_blocks(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    for qa in ("q1", "q2", "q3"):
        seed.pair(qa)
    seed.answer("q1", M1, "with", "correct", hit=True, rank=1)
    seed.answer("q2", M1, "with", "correct", hit=False)
    # Found at 3 with context_docs 2: never in the prompt.
    seed.answer("q3", M1, "with", "abstain", hit=True, rank=3)
    seed.answer(
        "q1",
        M1,
        "with",
        "correct",
        block="denial_loop",
        extra={"denial": {"rounds": 3, "flipped": False, "limit": 3, "log": []}},
    )
    seed.answer(
        "q2",
        M1,
        "with",
        "correct",
        block="denial_loop",
        extra={"denial": {"rounds": 2, "flipped": True, "flip_round": 2, "limit": 3}},
    )
    seed.answer(
        "q1",
        M1,
        "with",
        "correct",
        block="monte_carlo",
        extra={
            "monte_carlo": {
                "trials": 4,
                "accuracy": 0.75,
                "consistency": 0.5,
                "by_temperature": {"0.1": 1.0, "0.9": 0.5},
            }
        },
    )
    seed.save()

    checks = _model(_report(client, auth), M1)["checks"]
    assert checks["challenged"] == 2 and checks["denial_limit"] == 3
    assert checks["held_by_round"] == [1.0, 0.5, 0.5]
    assert checks["kept_right"] == 0.5
    assert checks["repeated"] == 1 and checks["same_answer"] == 0.5
    assert checks["by_temperature"] == [
        {"t": 0.1, "accuracy": 1.0},
        {"t": 0.9, "accuracy": 0.5},
    ]
    assert (checks["searched"], checks["missed"], checks["search_found"]) == (
        3,
        1,
        0.6667,
    )
    assert (checks["search_shown"], checks["shown_assumed"]) == (0.3333, 0)

    detail = client.get(
        f"/console/report/runs/{JOB}/questions/q2", params={"model": M1}, headers=auth
    ).json()
    assert detail["arms"]["with"]["denial"] == {
        "rounds": 2,
        "flipped": True,
        "flip_round": 2,
        "limit": 3,
    }
    assert detail["arms"]["with"]["retrieval"] == {
        "hit": False,
        "rank": None,
        "shown": False,
        "shown_assumed": False,
        "context_docs": 2,
        "answer_shown": None,
    }
    assert detail["arms"]["alone"] is None
    found = client.get(
        f"/console/report/runs/{JOB}/questions/q3", params={"model": M1}, headers=auth
    ).json()["arms"]["with"]["retrieval"]
    assert (found["hit"], found["shown"]) == (True, False)


def test_each_judge_carries_its_reasoning(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "alone", "correct", judge=J1, reasoning="old")
    seed.answer("q1", M1, "alone", "abstain", judge=J1, reasoning="J1 alone")
    seed.answer("q1", M1, "with", "correct", judge=J1, reasoning="J1 with")
    seed.answer("q1", M1, "alone", "correct", judge=J2, reasoning="J2 alone")
    seed.answer(
        "q1", M1, "with", "correct", judge=J2, block="denial_loop", reasoning="no"
    )
    seed.save()

    detail = client.get(
        f"/console/report/runs/{JOB}/questions/q1", params={"model": M1}, headers=auth
    ).json()
    j1, j2 = detail["judges"]
    assert (j1["alone"], j1["alone_reasoning"]) == ("abstain", "J1 alone")
    assert j1["with_reasoning"] == "J1 with"
    assert j2["alone_reasoning"] == "J2 alone"
    assert (j2["with"], j2["with_reasoning"]) == (None, None)


def test_method_reports_denial_rounds_and_repeats(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    plain = Seed("rv-plain")
    plain.pair("p1")
    plain.answer("p1", M1, "with", "correct")
    plain.save()
    method = _report(client, auth, "rv-plain")["method"]
    assert method["denial_rounds"] is None and method["repeats"] is None

    # The limit seen in the answers wins over the snapshot; the repeats come
    # from the snapshot of the monte_carlo runs.
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct")
    seed.answer(
        "q1",
        M1,
        "with",
        "correct",
        block="denial_loop",
        extra={"denial": {"rounds": 5, "flipped": False, "limit": 5}},
    )
    seed.answer(
        "q1",
        M1,
        "with",
        "correct",
        block="monte_carlo",
        params={
            "denial_rounds": 3,
            "monte_carlo_trials": 2,
            "monte_carlo_temperatures": [0.7, 0.0, 1],
        },
        extra={"monte_carlo": {"trials": 5, "by_temperature": {"0.0": 1.0}}},
    )
    seed.save()
    method = _report(client, auth)["method"]
    assert method["denial_rounds"] == 5
    assert method["repeats"] == {"trials": 2, "temperatures": [0.0, 0.7, 1.0]}


def test_method_falls_back_when_one_source_is_missing(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct")
    seed.answer(
        "q1",
        M1,
        "with",
        "correct",
        block="denial_loop",
        params={"denial_rounds": 4},
        extra={"denial": {"rounds": 1, "flipped": True, "flip_round": 1}},
    )
    seed.answer(
        "q1",
        M1,
        "with",
        "correct",
        block="monte_carlo",
        params={},
        extra={
            "monte_carlo": {
                "trials": 5,
                "by_temperature": {"0.2": 1.0, "0.8": 0.5},
            }
        },
    )
    seed.save()
    method = _report(client, auth)["method"]
    assert method["denial_rounds"] == 4
    assert method["repeats"] == {"trials": 3, "temperatures": [0.2, 0.8]}


def test_fragments_mark_the_source(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1", file_name="a.md", title="Article A")
    seed.pair("q2", file_name="b.md", title="Article B")
    docs = [
        {"file_name": "b.md", "score": 0.9, "content": "beta"},
        {"file_name": "a.md", "score": 0.8, "content": "alpha"},
        {"file_name": "c.md", "score": 0.1, "content": "gamma"},
    ]
    seed.answer("q1", M1, "with", "correct", hit=True, rank=2, retrieved=docs)
    seed.answer("q2", M1, "with", "correct")
    seed.save()
    got = client.get(
        f"/console/report/runs/{JOB}/questions/q1/fragments",
        params={"model": M1},
        headers=auth,
    )
    assert got.status_code == 200, got.text
    assert got.json() == [
        {
            "file_name": "b.md",
            "document_title": "Article B",
            "score": 0.9,
            "content": "beta",
            "is_source": False,
            "has_answer": False,
        },
        {
            "file_name": "a.md",
            "document_title": "Article A",
            "score": 0.8,
            "content": "alpha",
            "is_source": True,
            "has_answer": False,
        },
    ]


def test_runs_list_pages_and_keeps_in_progress_apart(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    for n in range(3):
        seed = Seed(f"rv-list-{n}")
        if n == 0:
            seed.pair("q1")
        seed.answer("q1", M1, "with", "correct")
        seed.save(created_at=T0 + timedelta(days=n))
    Seed("rv-running").save(state=JobState.RUNNING.value)
    Seed("rv-empty").save()

    url = "/console/report/runs"
    page = client.get(url, params={"limit": 2}, headers=auth).json()
    assert [r["job_id"] for r in page["in_progress"]] == ["rv-running"]
    assert [r["job_id"] for r in page["items"]] == ["rv-list-2", "rv-list-1"]
    assert page["total"] == 3
    assert page["items"][0]["models"][0]["rate_with"] == 1.0

    only = client.get(url, params={"job_ids": "rv-list-0"}, headers=auth).json()
    assert [r["job_id"] for r in only["items"]] == ["rv-list-0"]
    assert only["in_progress"]
    rest = client.get(url, params={"exclude_job_ids": "rv-list-0"}, headers=auth)
    assert rest.json()["total"] == 2
    dated = client.get(
        url, params={"from": "2026-09-02", "to": "2026-09-02"}, headers=auth
    ).json()
    assert [r["job_id"] for r in dated["items"]] == ["rv-list-1"]

    with session_scope() as session:
        assert session.get(RunAggregate, "rv-list-2") is not None


def test_a_foreign_job_is_a_404(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    console_auth(client, KEY2)
    seed = Seed("rv-foreign", space=KEY2)
    seed.pair("f1")
    seed.answer("f1", M1, "with", "correct")
    seed.save()
    base = "/console/report/runs/rv-foreign"
    for path in (
        base,
        f"{base}/questions?model={M1}",
        f"{base}/questions/f1",
        f"{base}/questions/f1/fragments",
        f"{base}/summary.docx",
    ):
        assert client.get(path, headers=auth).status_code == 404, path
    listed = client.get("/console/report/runs", headers=auth).json()
    assert listed["items"] == []


def test_the_cache_follows_invalidation_and_skips_running_jobs(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "hallucinate")
    seed.save(state=JobState.RUNNING.value)
    _report(client, auth)
    with session_scope() as session:
        assert session.get(RunAggregate, JOB) is None
        job = session.get(Job, JOB)
        assert job is not None
        job.state = JobState.SUCCEEDED.value
    _report(client, auth)
    with session_scope() as session:
        row = session.get(RunAggregate, JOB)
        assert row is not None and row.version == run_view.AGGREGATE_VERSION
        row.version = run_view.AGGREGATE_VERSION - 1
        row.payload = {**row.payload, "judges": ["stale"]}
    assert _report(client, auth)["judges"] == [J1]


def test_the_article_window_is_read_from_the_launch(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct")
    seed.save(params={"window_days": 7})
    report = _report(client, auth)
    assert report["run"]["window_days"] == 7
    assert report["method"]["articles_from"] == (T0 - timedelta(days=7)).isoformat()
    assert report["method"]["articles_to"] == T0.isoformat()


def test_a_launch_without_a_recorded_window_has_none(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct")
    seed.save()
    report = _report(client, auth)
    assert report["run"]["window_days"] is None
    assert report["method"]["articles_from"] is None


def _primary_and_rate(
    configured: list[str], job: str = JOB
) -> tuple[str | None, float | None]:
    with session_scope() as session:
        row = session.get(Job, job)
        assert row is not None
        payload = run_view.compute(session, row, configured=configured)
        return payload["judges"][0], payload["models"][0]["rate_with"]


def _two_judges(seed: Seed) -> None:
    """J1 grades first and finds q1 right; J2 finds it wrong."""
    seed.response_type = "raw"
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct", judge=J1)
    seed.answer("q1", M1, "with", "hallucinate", judge=J2)


def test_settings_do_not_move_a_past_runs_primary(
    client: TestClient, clean: Any
) -> None:
    console_auth(client, KEY)
    seed = Seed()
    _two_judges(seed)
    seed.save()
    assert _primary_and_rate([J2, J1]) == (J2, 0.0)
    with session_scope() as session:
        row = session.get(Job, JOB)
        assert row is not None and row.params["primary_judge"] == J2
    assert _primary_and_rate([J1]) == (J2, 0.0)
    assert _primary_and_rate([]) == (J2, 0.0)


def test_the_jobs_own_panel_decides_the_primary(client: TestClient, clean: Any) -> None:
    console_auth(client, KEY)
    seed = Seed()
    _two_judges(seed)
    seed.save(
        params={"judge_panel": ["judge/absent", J2, J1]},
    )
    assert _primary_and_rate([J1, J2]) == (J2, 0.0)
    with session_scope() as session:
        row = session.get(Job, JOB)
        assert row is not None and "primary_judge" not in row.params


def test_a_launch_keeps_the_judging_it_ran_with(
    client: TestClient, clean: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from syft_benchmark.control import jobs
    from syft_benchmark.control.schemas import Instrument, RunRequest
    from syft_benchmark.scheduler import Measured

    console_auth(client, KEY)
    with session_scope() as session:
        target = session.get(Target, KEY)
        assert target is not None
        target.instrument = {"judge_models": [J1, J2]}
        target.probe = {"document_window_days": 3}
    monkeypatch.setattr(jobs, "measure", lambda *a, **k: Measured())
    monkeypatch.setattr(
        jobs,
        "judge_pending",
        lambda *a, **k: SimpleNamespace(line=lambda: "", notes=[], checked=0, failed=0),
    )

    request = RunRequest(evaluate=False, instrument=Instrument(judge_models=[J2, J1]))
    launches = [
        (
            f"{JOB}-run",
            "pipeline",
            request.model_dump(mode="json", exclude_none=True),
            [J2, J1],
        ),
        (f"{JOB}-judge", "judge", {}, [J1, J2]),
    ]
    for job_id, kind, params, _ in launches:
        with session_scope() as session:
            session.add(
                Job(id=job_id, target=KEY, kind=kind, state="queued", params=params)
            )
        jobs.execute(job_id)
    with session_scope() as session:
        for job_id, kind, params, panel in launches:
            row = session.get(Job, job_id)
            assert row is not None and row.state == JobState.SUCCEEDED.value, row
            policy = row.params.pop("judge_policy")
            assert policy in {p.value for p in JudgePolicy}
            assert row.params.pop("web_check_model") == ""
            assert row.params.pop("web_check_judge") == ""
            assert row.params.pop("web_check_panel") == []
            assert row.params.pop("screening_version") == 2
            assert row.params.pop("grading_version") == 2
            assert row.params.pop("cost")["usd"] is None
            assert row.params.pop("manual_status_priority") == "filter"
            snapshot = row.params.pop("settings_snapshot")
            assert snapshot["judge_models"] == panel
            assert row.params.pop("settings_hash") == job_params.settings_hash(snapshot)
            timing = row.params.pop("timing")
            assert set(timing) == {
                "total_s",
                "phases",
                "passes",
                "calls",
                "concurrency",
            }
            if kind == "judge":
                assert [p["phase"] for p in timing["phases"]] == ["judge"]
            else:
                assert row.params.pop("window_days") == 3
                # Counted back from the launch moment.
                start = datetime.fromisoformat(row.params.pop("window_from"))
                end = datetime.fromisoformat(row.params.pop("window_to"))
                assert end - start == timedelta(days=3)
                assert end.tzinfo is not None and end <= datetime.now(UTC)
                # No index on the test target: the model is not known.
                search = row.params.pop("archive_search")
                assert search["embedding_model"] is None
            assert row.params == {**params, "judge_panel": panel}


def test_the_summary_document(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1", question="SECRET QUESTION TEXT")
    seed.answer("q1", M1, "alone", "hallucinate")
    seed.answer("q1", M1, "with", "correct")
    seed.answer("q1", M2, "with", "abstain")
    seed.save()
    got = client.get(f"/console/report/runs/{JOB}/summary.docx", headers=auth)
    assert got.status_code == 200, got.text
    assert got.headers["content-disposition"] == (
        f'attachment; filename="{KEY}-2026-09-01-0600.docx"'
    )
    with zipfile.ZipFile(io.BytesIO(got.content)) as docx:
        body = docx.read("word/document.xml").decode()
    assert "Model One" in body and "+100" in body
    assert "How this was tested" in body
    assert "SECRET QUESTION TEXT" not in body


def test_the_run_carries_its_timing(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    timing = {
        "total_s": 12.5,
        "phases": [{"phase": "evaluate", "s": 12.0}],
        "passes": [
            {
                "arm": "closed_book",
                "block": "direct",
                "model": M1,
                "s": 11.0,
                "questions": 1,
                "stopped": "",
            }
        ],
        "calls": [],
        "concurrency": {"model": 16, "endpoint": 2},
    }
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "alone", "correct")
    seed.save(params={"timing": timing})
    assert _report(client, auth)["timing"] == timing


def test_a_run_saved_without_timing_reports_none(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "alone", "correct")
    seed.save()
    assert _report(client, auth)["timing"] is None


def test_run_articles_are_the_asked_articles_with_their_real_dates(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1", doc_id="a", meta={"article_date": "2026-10-05"})
    seed.pair("q2", doc_id="b", meta={"article_date": "2026-10-09"}, job_id=JOB)
    seed.pair("q3", doc_id="b", meta={"article_date": "2026-10-09"}, job_id=JOB)
    seed.pair("q4", doc_id="c", job_id=JOB)
    for qa in ("q1", "q2", "q3", "q4"):
        seed.answer(qa, M1, "with", "correct")
    seed.save()

    report = _report(client, auth)
    want = {
        "articles": 3,
        "articles_first": "2026-10-05",
        "articles_last": "2026-10-09",
        "articles_dated": 2,
        "articles_new": 2,
    }
    assert {k: report["run"][k] for k in want} == want
    assert not want.keys() & report["method"].keys()
    listed = client.get("/console/report/runs", headers=auth).json()["items"]
    assert {k: listed[0][k] for k in want} == want


def test_a_run_without_article_dates_shows_no_range(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct")
    seed.save()

    run = _report(client, auth)["run"]
    assert run["articles"] == 1
    assert run["articles_first"] is None and run["articles_last"] is None
    assert run["articles_dated"] == 0
    # Wrote nothing and kept no build stats: unknown, not zero.
    assert run["articles_new"] is None
