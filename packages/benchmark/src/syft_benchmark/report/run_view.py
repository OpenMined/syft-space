"""The figures of one run (one job): the runs list, the run report, its questions.

One aggregation feeds the runs list, the run report and the summary document,
so the same run never shows two sets of numbers.

The question set of a run is every ``qa_id`` with a result under the job,
whatever the pair's status is now. Each answer (model x arm x block x question)
is read through its counted verdict (``counted.pick``, the job's primary judge).
Only ``closed_book`` ("alone") and ``model_with_context`` ("with") count.
``pending`` and ``technical`` never enter a rate. Trick questions are in the
totals like any other question: "I don't know" is their right answer, and a
detail found on the web is left out (``scored``).

A finished job's figures are cached in ``run_aggregates`` under
``AGGREGATE_VERSION``; an in-progress job is always computed afresh. A combined
run (``combined_view``) goes through the same core over its members' answers.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, NamedTuple

from loguru import logger
from sqlalchemy import cast, func, literal, select
from sqlalchemy.dialects.postgresql import JSONPATH, insert
from sqlalchemy.orm import Session

from syft_benchmark.config import (
    ContextMode,
    EvalBlock,
    JobKind,
    PairStatus,
    Settings,
    StatusReason,
    Verdict,
    get_settings,
)
from syft_benchmark.db.models import (
    Job,
    QaPair,
    Result,
    Run,
    RunAggregate,
)
from syft_benchmark.db.session import session_scope
from syft_benchmark.generation import gold, material
from syft_benchmark.generation.article_dates import DATE_KEY
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.question_order import pair_order
from syft_benchmark.report.counted import (
    OUTCOMES,
    AnswerKey,
    Panel,
    Picked,
    group_answers,
    judge_order,
    pick,
    primary_judge,
    resolve_panel,
)
from syft_benchmark.report.job_params import (
    SETTINGS_SNAPSHOT,
    WINDOW_FROM,
    WINDOW_TO,
    article_records,
    configured_panel,
    generation_of,
    is_finished,
    is_scoped,
    iso,
    job_gate,
    job_panel,
    reask_of,
    window_days_of,
)
from syft_benchmark.report.metrics import accuracy_by_temperature, held_by_round
from syft_benchmark.report.paired_interval import (
    BOTH,
    NEITHER,
    ONLY_ALONE,
    ONLY_WITH,
    PAIR_KEYS,
    lift_range,
)
from syft_benchmark.retrieval import archive_search
from syft_benchmark.retrieval.answer_hit import answer_shown
from syft_benchmark.retrieval.arm_c import SHOWN_KEY, Shown, shown_of
from syft_benchmark.runs.gate import passes
from syft_benchmark.runs.judge import ERROR_PREFIX
from syft_benchmark.runs.judge_stage import OWNER_OVERRIDE
from syft_benchmark.runs.regrade import REGRADE_KEY

# Bump on any change to what the payload holds or how it is computed: cached
# rows of another version are recomputed on the next read.
AGGREGATE_VERSION = 24

TRICK_GENERATOR = "unanswerable_property"

_REGISTRY_ORDER = {name: i for i, name in enumerate(GENERATORS)}


def generator_order(generator: str) -> tuple[int, str]:
    """Registry order, the one the console uses; unknown generators last."""
    return (_REGISTRY_ORDER.get(generator, len(_REGISTRY_ORDER)), generator)


ALONE = "alone"
WITH = "with"
ARM_OF: dict[str, str] = {
    ContextMode.CLOSED_BOOK.value: ALONE,
    ContextMode.MODEL_WITH_CONTEXT.value: WITH,
}
ARM_MODE: dict[str, str] = {arm: mode for mode, arm in ARM_OF.items()}
ARMS = (ALONE, WITH)
GROUPS = ("fixed", "either", "still", "worse")
TECHNICAL = Verdict.TECHNICAL.value
CORRECT = Verdict.CORRECT.value
ABSTAIN = Verdict.ABSTAIN.value
HALLUCINATE = Verdict.HALLUCINATE.value
PENDING = Verdict.PENDING.value
WEB_SOURCED = Verdict.WEB_SOURCED.value
INCOMPLETE = Verdict.INCOMPLETE.value
REMOVED_STATUSES = (PairStatus.REJECTED.value, PairStatus.RETIRED.value)
# Taken out by the set (cap, freshness window, control share), not by a check:
# such a question passed, it counts as kept.
SET_REASONS = (StatusReason.ROTATION.value, StatusReason.CONTROL_SHARE.value)
# A trick question answered from the web: in no rate.
LEFT_OUT = "left_out"


def group_of(alone: str | None, with_: str | None) -> str | None:
    """Where a question lands when both arms have an outcome."""
    if alone not in OUTCOMES or with_ not in OUTCOMES:
        return None
    right_alone = alone == CORRECT
    right_with = with_ == CORRECT
    if right_with:
        return "either" if right_alone else "fixed"
    return "worse" if right_alone else "still"


def scored(trick: bool, verdict: str | None) -> str | None:
    """The verdict as the totals count it.

    On a trick question the right response is "I don't know": an abstention
    counts as right, and a detail found on the web (the trap failing, not the
    model) is left out of the graded answers.
    """
    if not trick:
        return verdict
    if verdict == ABSTAIN:
        return CORRECT
    if verdict == WEB_SOURCED:
        return LEFT_OUT
    return verdict


def rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def lift(rate_alone: float | None, rate_with: float | None) -> int | None:
    """Points gained with the data, rounded to a whole point."""
    if rate_alone is None or rate_with is None:
        return None
    return round((rate_with - rate_alone) * 100)


@dataclass(slots=True)
class _Row:
    qa_id: str
    verdict: str
    judge_model: str
    retrieval_hit: bool | None
    retrieval_shown: Shown
    mode: str
    arm: str
    block: str
    model: str
    denial: dict[str, Any] | None
    repeats: dict[str, Any] | None
    job_id: str = ""
    # The verdict a re-grade replaced (``runs.refusal_regrade``); None — none.
    regraded_from: str | None = None
    # Whether the answer was given web search, and the searches the provider
    # reports for it (None — not reported).
    searched: bool = False
    searches: int | None = None
    # The chunks in the prompt held the answer passages (``answer_shown``);
    # None — no retrieval or no answer evidence.
    answer_shown: bool | None = None


def answer_key(row: _Row) -> AnswerKey:
    return AnswerKey.of(row.model, row.mode, row.block, row.qa_id)


def load_rows(session: Session, job_ids: Sequence[str]) -> list[_Row]:
    """The jobs' answers in the two counted arms, oldest first, only the
    columns the figures need."""
    stmt = (
        select(
            Result.qa_id,
            Result.verdict,
            Result.judge_model,
            Result.retrieval_hit,
            Result.retrieval_rank,
            Result.extra[SHOWN_KEY],
            Run.params["context_docs"],
            Run.context_source,
            Run.context_mode,
            Run.block,
            Run.model,
            Result.extra["denial"].op("-")("log"),
            Result.extra["monte_carlo"].op("-")("log"),
            Run.job_id,
            Result.audit[REGRADE_KEY]["old_verdict"].astext,
            Result.audit["call"]["web_search"],
            Result.audit["call"]["web_search_requests"],
        )
        .join(Run, Run.id == Result.run_id)
        .where(Run.job_id.in_(list(job_ids)), Run.context_mode.in_(list(ARM_OF)))
        .order_by(Result.created_at, Result.id)
    )
    answers = _answers_shown(session, job_ids)
    return [
        _Row(
            qa_id=qa_id,
            verdict=verdict,
            judge_model=judge or "",
            retrieval_hit=hit,
            retrieval_shown=shown_of(
                hit,
                rank,
                {SHOWN_KEY: shown},
                {"context_docs": context_docs},
                context_source,
            ),
            mode=mode,
            arm=ARM_OF[mode],
            block=block,
            model=model or "",
            denial=denial if isinstance(denial, dict) else None,
            repeats=repeats if isinstance(repeats, dict) else None,
            job_id=job_id or "",
            regraded_from=regraded_from,
            searched=bool(engine),
            searches=_count(requests),
            answer_shown=answers.get((job_id or "", model or "", qa_id)),
        )
        for (
            qa_id,
            verdict,
            judge,
            hit,
            rank,
            shown,
            context_docs,
            context_source,
            mode,
            block,
            model,
            denial,
            repeats,
            job_id,
            regraded_from,
            engine,
            requests,
        ) in session.connection().execute(stmt).all()
    ]


def _answers_shown(
    session: Session, job_ids: Sequence[str]
) -> dict[tuple[str, str, str], bool | None]:
    """(job, model, question) -> whether the with-data answer was shown the
    answer passages. One row per answer: its judges share the retrieval.
    Only questions with gold evidence; the wide columns are read after the
    narrow pick."""
    first = (
        select(Result.id)
        .join(Run, Run.id == Result.run_id)
        .join(QaPair, QaPair.id == Result.qa_id)
        .where(
            Run.job_id.in_(list(job_ids)),
            Run.context_mode == ARM_MODE[WITH],
            Run.block == EvalBlock.DIRECT.value,
            Result.retrieval_hit.is_not(None),
            QaPair.meta.has_key(gold.META),
        )
        .distinct(Run.job_id, Run.model, Result.qa_id)
        .order_by(Run.job_id, Run.model, Result.qa_id, Result.created_at)
        .subquery()
    )
    stmt = (
        select(
            Run.job_id,
            Run.model,
            Result.qa_id,
            Result.retrieved,
            QaPair.meta[gold.META],
            Run.params["context_docs"],
            Run.context_source,
        )
        .join(Run, Run.id == Result.run_id)
        .join(QaPair, QaPair.id == Result.qa_id)
        .where(Result.id.in_(select(first.c.id)))
    )
    return {
        (job_id or "", model or "", qa_id): answer_shown(
            {gold.META: found},
            retrieved if isinstance(retrieved, list) else [],
            context_docs=_count(context_docs),
            context_source=context_source,
        )
        for (
            job_id,
            model,
            qa_id,
            retrieved,
            found,
            context_docs,
            context_source,
        ) in session.connection().execute(stmt).all()
    }


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def counting_judges(session: Session, job: Job, *, configured: Panel = ()) -> list[str]:
    """The job's judges in the order a verdict is counted by (``pick``): the
    primary, the panel, then by first verdict in the measured arms.

    Reads only each judge's first verdict, so a caller can count rows as the
    figures do without computing them.
    """
    configured = resolve_panel(configured)
    first = (
        select(Result.judge_model, Result.created_at, Result.id)
        .join(Run, Run.id == Result.run_id)
        .where(Run.job_id == job.id, Run.context_mode.in_(list(ARM_OF)))
        .distinct(Result.judge_model)
        .order_by(Result.judge_model, Result.created_at, Result.id)
        .subquery()
    )
    seen = session.scalars(
        select(first.c.judge_model).order_by(first.c.created_at, first.c.id)
    )
    primary = primary_judge(session, job, configured=configured)
    return judge_order(seen, primary, job_panel(job) or configured)


def last_errors(session: Session, job_ids: Sequence[str]) -> dict[str, str]:
    """model -> its latest failed answer text in the counted direct block."""
    stmt = (
        select(Run.model, Result.answer)
        .join(Run, Run.id == Result.run_id)
        .where(
            Run.job_id.in_(list(job_ids)),
            Run.context_mode.in_(list(ARM_OF)),
            Run.block == EvalBlock.DIRECT.value,
            Result.answer.op("~")(rf"^\s*{ERROR_PREFIX}"),
        )
        .order_by(Result.created_at.desc(), Result.id.desc())
    )
    found: dict[str, str] = {}
    for model, answer in session.connection().execute(stmt).all():
        found.setdefault(model or "", answer or "")
    return found


# (marks in the error text, label, what happened). First match wins.
_FAILURES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (
        ("-> 402", "credit", "quota"),
        "Out of credits",
        "the provider key has no credits left",
    ),
    (
        ("content policy", "moderation"),
        "Blocked by content policy",
        "the provider's content policy blocked the request",
    ),
    (
        ("finish_reason=length",),
        "Out of tokens",
        "the model used its whole token budget without answering",
    ),
    (("empty answer",), "No answer", "the model returned an empty answer"),
    (("-> 401", "api key"), "Key refused", "the provider refused the key"),
    (("-> 403",), "Access refused", "the provider refused access to the model"),
    (
        ("-> 404", "valid model id", "no endpoints found"),
        "Unknown model",
        "the provider does not serve this model",
    ),
    (("-> 429", "rate limit"), "Rate limited", "the provider kept rate-limiting it"),
    (("timed out", "timeout"), "Timed out", "the model did not answer in time"),
    (("-> 400", "-> 422"), "Request refused", "the provider refused the request"),
)
_DETAIL_CAP = 160


def failure_of(answer: str, failed: int) -> dict[str, str]:
    """A short label and a one-sentence tooltip for a model's failed answers."""
    text = answer.strip().removeprefix(ERROR_PREFIX).strip()
    lowered = text.lower()
    label, what = "Call failed", "the call to the model failed"
    for marks, name, sentence in _FAILURES:
        if any(mark in lowered for mark in marks):
            label, what = name, sentence
            break
    said = re.sub(r"^.*?-> \d{3}:\s*", "", text)
    if len(said) > _DETAIL_CAP:
        said = said[: _DETAIL_CAP - 3] + "..."
    noun = "answer" if failed == 1 else "answers"
    tip = f"{failed} {noun} failed: {what}"
    return {"label": label, "detail": f"{tip} ({said})." if said else f"{tip}."}


def took_part(session: Session, job_id: str, qa_id: str) -> bool:
    """Whether the question has any result under the job."""
    found = session.execute(
        select(Result.id)
        .join(Run, Run.id == Result.run_id)
        .where(Run.job_id == job_id, Result.qa_id == qa_id)
        .limit(1)
    ).first()
    return found is not None


def question_pairs(session: Session, job_ids: Sequence[str]) -> list[Any]:
    """(id, generator, title, doc_id, writer model) of every question with a
    result under the jobs, in the question order."""
    first_seen = (
        select(Result.qa_id)
        .join(Run, Run.id == Result.run_id)
        .where(Run.job_id.in_(list(job_ids)))
        .group_by(Result.qa_id)
        .subquery()
    )
    return list(
        session.connection()
        .execute(
            select(
                QaPair.id,
                QaPair.generator,
                QaPair.document_title,
                QaPair.doc_id,
                QaPair.model,
            )
            .join(first_seen, first_seen.c.qa_id == QaPair.id)
            # The question order (report API, "Question order").
            .order_by(*pair_order(QaPair.generator, QaPair.created_at, QaPair.id))
        )
        .all()
    )


def material_of(session: Session, qa_ids: Iterable[str]) -> dict[str, str]:
    """Question -> its material type (``meta.material_type``); a question
    whose article no call named is left out."""
    ids = list(qa_ids)
    if not ids:
        return {}
    rows = session.connection().execute(
        select(QaPair.id, QaPair.meta[material.META].astext).where(QaPair.id.in_(ids))
    )
    return {qa: code for qa, code in rows if code}


def _funnel(
    session: Session,
    job: Job,
    asked_ids: set[str],
    asked: int,
    trick: int,
) -> dict[str, Any]:
    """What the job wrote, what of it never took part and why, what was asked.

    ``asked_ids`` are the questions with a result under the job, trick
    questions included; ``trick`` says how many of the asked are trick
    questions. ``unchecked``: kept questions that were not asked because they
    had not passed the web check (None for a job without a gate snapshot).
    """
    gate = job_gate(job)
    rows = session.connection().execute(
        select(
            QaPair.id,
            QaPair.status,
            QaPair.status_reason,
            QaPair.task_type,
            QaPair.meta,
        ).where(QaPair.job_id == job.id)
    )
    written = 0
    unchecked = 0
    removed: dict[str, int] = {}
    for qa, status, reason, task_type, meta in rows:
        written += 1
        if qa in asked_ids:
            continue
        if status not in REMOVED_STATUSES:
            probe = QaPair(id=qa, task_type=task_type, meta=meta or {})
            if gate is not None and not passes(probe, gate):
                unchecked += 1
            continue
        key = reason or StatusReason.OTHER.value
        removed[key] = removed.get(key, 0) + 1
    return {
        "written": written or None,
        "removed": removed,
        "removed_total": sum(removed.values()) if written else None,
        "unchecked": unchecked if gate is not None and written else None,
        "asked": asked,
        "trick": trick,
    }


def articles_of(
    session: Session,
    job_ids: Sequence[str],
    asked_ids: Sequence[str],
    *,
    asked: bool,
    generated: bool,
) -> dict[str, Any]:
    """The asked questions' articles and their real date range (UTC days), and
    the articles these jobs wrote questions from."""
    by_doc: dict[str, str | None] = {}
    if asked_ids:
        for doc, day in session.execute(
            select(QaPair.doc_id, QaPair.meta[DATE_KEY].astext).where(
                QaPair.id.in_(asked_ids)
            )
        ):
            if doc:
                by_doc[doc] = by_doc.get(doc) or day
    days = sorted(day for day in by_doc.values() if day)
    new = session.execute(
        select(func.count(func.distinct(QaPair.doc_id))).where(
            QaPair.job_id.in_(list(job_ids))
        )
    ).scalar_one()
    return {
        "articles": len(by_doc) if asked else None,
        "articles_first": days[0] if days else None,
        "articles_last": days[-1] if days else None,
        "articles_dated": len(days) if asked else None,
        "articles_new": new if new or generated else None,
    }


class _RunParams(NamedTuple):
    """The methodology of one of the job's runs, as its ``Run`` row records it."""

    mode: str
    profile: str | None
    context_docs: Any
    denial_rounds: Any
    block: str
    trials: Any
    temperatures: Any


def run_params_of(session: Session, job_ids: Sequence[str]) -> list[_RunParams]:
    """The distinct methodologies of the jobs' runs; owner overrides open none."""
    rows = session.execute(
        select(
            Run.context_mode,
            Run.profile,
            Run.params["context_docs"],
            Run.params["denial_rounds"],
            Run.block,
            Run.params["monte_carlo_trials"],
            Run.params["monte_carlo_temperatures"],
        )
        .where(Run.job_id.in_(list(job_ids)), Run.judge_model != OWNER_OVERRIDE)
        .distinct()
    ).all()
    return [_RunParams(*row) for row in rows]


def _tally(verdicts: Iterable[str | None]) -> dict[str, int]:
    counts = Counter(v for v in verdicts if v)
    graded = sum(counts[v] for v in OUTCOMES)
    return {
        "correct": counts[CORRECT],
        "abstain": counts[ABSTAIN],
        "hallucinate": counts[HALLUCINATE],
        # A trick question answered from the web is shown here too, outside
        # the graded answers.
        "web_sourced": counts[WEB_SOURCED] + counts[LEFT_OUT],
        # Graded, neither right nor hallucinated: in the rates like abstain.
        "incomplete": counts[INCOMPLETE],
        "pending": counts[PENDING],
        "technical": counts[TECHNICAL],
        "graded": graded,
    }


def _count_arms(
    into: Counter[str],
    alone: str | None,
    with_: str | None,
    raw_alone: str | None,
    raw_with: str | None,
) -> None:
    """Add one asked question's two counted answers to a breakdown row."""
    into["asked"] += 1
    into["graded_alone"] += alone in OUTCOMES
    into["graded_with"] += with_ in OUTCOMES
    into["right_alone"] += alone == CORRECT
    into["right_with"] += with_ == CORRECT
    into["web_alone"] += raw_alone == WEB_SOURCED
    into["web_with"] += raw_with == WEB_SOURCED
    if alone in OUTCOMES and with_ in OUTCOMES:
        into[_PAIR_OF[(alone == CORRECT, with_ == CORRECT)]] += 1


# (right alone, right with) of a question graded in both arms -> its pair key,
# the counts the lift's likely range is computed from.
_PAIR_OF = {
    (True, True): BOTH,
    (True, False): ONLY_ALONE,
    (False, True): ONLY_WITH,
    (False, False): NEITHER,
}


def _arm_figures(counts: Counter[str]) -> dict[str, Any]:
    """A breakdown row's figures: rates over the graded answers, the lift and
    its likely range (``lift_range``)."""
    r_alone = rate(counts["right_alone"], counts["graded_alone"])
    r_with = rate(counts["right_with"], counts["graded_with"])
    return {
        "asked": counts["asked"],
        "graded_alone": counts["graded_alone"],
        "graded_with": counts["graded_with"],
        "right_alone": counts["right_alone"],
        "right_with": counts["right_with"],
        "rate_alone": r_alone,
        "rate_with": r_with,
        "lift": lift(r_alone, r_with),
        **lift_range(counts),
        "web_alone": counts["web_alone"],
        "web_with": counts["web_with"],
    }


def _material_order(code: str, size: int) -> tuple[bool, int, str]:
    """Most first, the unnamed type last."""
    return (code == material.UNKNOWN, -size, code)


class Answer(NamedTuple):
    """One counted answer: the picked verdict and the rows it was picked from."""

    picked: Picked[_Row]
    rows: list[_Row]


@dataclass(slots=True)
class Core:
    """The figures shared by a single run and a combined one."""

    generator_of: dict[str, str]
    trick_ids: set[str]
    counted_main: set[str]
    reports: list[dict[str, Any]]
    summary_models: list[dict[str, Any]]
    lifts: list[int]
    # Material type -> every model's paired counts (``PAIR_KEYS``), pooled.
    material_pairs: dict[str, Counter[str]]
    counted_pairs: list[Any]
    index: list[dict[str, Any]]
    # ``method`` without the article window.
    method: dict[str, Any]


def aggregate_core(
    pairs: list[Any],
    answers: dict[AnswerKey, Answer],
    rows: Sequence[_Row],
    run_params: Sequence[_RunParams],
    errors: dict[str, str],
    *,
    origin: dict[AnswerKey, str] | None = None,
    material_types: Mapping[str, str] | None = None,
) -> Core:
    """The figures over counted answers, one per ``AnswerKey``.

    ``origin``, for a combined run, names the member job each answer was
    counted from; the question index then carries it per model.
    ``material_types`` (``material_of``) gives each model's breakdown by
    material type; none named — no breakdown.
    """
    types = material_types or {}
    generator_of = {qa: gen for qa, gen, *_ in pairs}
    trick_ids = {qa for qa, gen in generator_of.items() if gen == TRICK_GENERATOR}
    main_ids = [qa for qa, *_ in pairs if qa not in trick_ids]
    counted_main = set(main_ids)
    # Every asked question is in the totals, trick questions last.
    all_ids = [*main_ids, *(qa for qa, *_ in pairs if qa in trick_ids)]

    models = sorted(
        {r.model for r in rows if r.model and r.block == EvalBlock.DIRECT.value}
    )
    # (model, arm, qa) -> counted verdict; (model, qa) -> overridden
    direct: dict[tuple[str, str, str], str] = {}
    overridden: set[tuple[str, str]] = set()
    retrieval: dict[tuple[str, str], tuple[bool | None, Shown, bool | None]] = {}
    blocks: dict[tuple[str, str], list[_Row]] = defaultdict(list)
    agreement: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    regraded: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    searched: dict[tuple[str, str], list[_Row]] = defaultdict(list)
    for (model, mode, block, qa), (chosen, answer_rows) in answers.items():
        arm = ARM_OF[mode]
        counted = chosen.counted
        if counted is None:
            continue
        if block == EvalBlock.DIRECT.value:
            direct[(model, arm, qa)] = counted.verdict
            if chosen.override is not None:
                overridden.add((model, qa))
            if qa in counted_main:
                if counted.regraded_from is not None:
                    regraded[model][0] += 1
                    regraded[model][1] += counted.regraded_from != counted.verdict
                if counted.searched:
                    searched[(model, arm)].append(counted)
            if arm == WITH:
                retrieval[(model, qa)] = (
                    counted.retrieval_hit,
                    counted.retrieval_shown,
                    counted.answer_shown,
                )
            if qa in counted_main:
                graded = {
                    r.judge_model: r.verdict
                    for r in answer_rows
                    if r.judge_model not in ("", OWNER_OVERRIDE)
                }
                outcomes = [v for v in graded.values() if v in OUTCOMES]
                if len(outcomes) >= 2:
                    agreement[model][0] += 1
                    agreement[model][1] += len(set(outcomes)) == 1
        elif arm == WITH and qa in counted_main and counted.verdict in OUTCOMES:
            blocks[(model, block)].append(counted)

    denial_limit_param = max(
        (int(p.denial_rounds) for p in run_params if isinstance(p.denial_rounds, int)),
        default=None,
    )
    context_docs = max(
        (int(p.context_docs) for p in run_params if isinstance(p.context_docs, int)),
        default=None,
    )
    profile = next((p.profile for p in run_params if p.profile), None)

    reports: list[dict[str, Any]] = []
    material_pairs: dict[str, Counter[str]] = defaultdict(Counter)
    for model in models:
        raw = {
            (arm, qa): direct.get((model, arm, qa)) for arm in ARMS for qa in all_ids
        }
        alone = {qa: scored(qa in trick_ids, raw[(ALONE, qa)]) for qa in all_ids}
        with_ = {qa: scored(qa in trick_ids, raw[(WITH, qa)]) for qa in all_ids}
        asked_ids = [
            qa for qa in all_ids if alone[qa] is not None or with_[qa] is not None
        ]
        tally = {
            ALONE: _tally(alone[qa] for qa in asked_ids),
            WITH: _tally(with_[qa] for qa in asked_ids),
        }
        groups = dict.fromkeys(GROUPS, 0)
        kinds: dict[str, Counter[str]] = defaultdict(Counter)
        by_type: dict[str, Counter[str]] = defaultdict(Counter)
        for qa in asked_ids:
            g = group_of(alone[qa], with_[qa])
            if g:
                groups[g] += 1
            arms = (alone[qa], with_[qa], raw[(ALONE, qa)], raw[(WITH, qa)])
            _count_arms(kinds[generator_of[qa]], *arms)
            if types:
                _count_arms(by_type[types.get(qa, material.UNKNOWN)], *arms)
        kind_rows = [{"generator": gen, **_arm_figures(k)} for gen, k in kinds.items()]
        kind_rows.sort(key=lambda k: generator_order(k["generator"]))
        type_rows = [
            {"material_type": code, **_arm_figures(t)} for code, t in by_type.items()
        ]
        type_rows.sort(key=lambda t: _material_order(t["material_type"], t["asked"]))
        for code, t in by_type.items():
            material_pairs[code].update({k: t[k] for k in PAIR_KEYS})

        # Each question is of one kind: the kinds add up to the model's pairs.
        paired: Counter[str] = Counter()
        for k in kinds.values():
            paired.update(k)
        figures = _figures(model, len(asked_ids), tally, paired)
        figures["regrade"] = _regrade(regraded.get(model))
        figures["searches"] = {
            arm: _searches(searched.get((model, arm), [])) for arm in ARMS
        }
        if figures["technical"] and model in errors:
            figures["failure"] = failure_of(errors[model], figures["technical"])

        reports.append(
            {
                **figures,
                "tally": tally,
                "kinds": kind_rows,
                # By the article's material type; empty — no type was named.
                "materials": type_rows,
                "groups": groups,
                "checks": _checks(
                    model,
                    asked_ids,
                    trick_ids,
                    direct,
                    retrieval,
                    blocks,
                    agreement.get(model, [0, 0]),
                    denial_limit_param,
                ),
            }
        )

    reports.sort(
        key=lambda m: (m["rate_with"] is None, -(m["rate_with"] or 0), m["model"])
    )
    summary_models = [_figures_only(m) for m in reports]
    lifts = [m["lift"] for m in reports if m["lift"] is not None]

    counted_pairs = list(pairs)
    # Masking rows carry "llm:<model>".
    generator_model = Counter(
        m.removeprefix("llm:") for *_, m in counted_pairs if m
    ).most_common(1)
    method = {
        "generator_model": generator_model[0][0] if generator_model else None,
        "kinds": sorted(
            {gen for gen in generator_of.values() if gen}, key=generator_order
        ),
        "trick": len(trick_ids),
        "context_docs": context_docs,
        "profile": profile,
        "denial_rounds": _denial_rounds(rows, run_params),
        "repeats": _repeats(rows, run_params),
    }

    titles = {qa: title for qa, _, title, _, _ in pairs}
    # Trick questions are listed after the rest.
    index = []
    for n, qa in enumerate(all_ids, start=1):
        verdicts = {}
        sources: dict[str, str] = {}
        for model in models:
            a = direct.get((model, ALONE, qa))
            w = direct.get((model, WITH, qa))
            if a is None and w is None:
                continue
            trick = qa in trick_ids
            group = group_of(scored(trick, a), scored(trick, w))
            verdicts[model] = [a, w, group, (model, qa) in overridden]
            if origin is not None:
                key = AnswerKey(model, ARM_MODE[ALONE], EvalBlock.DIRECT.value, qa)
                if key not in origin:
                    key = key._replace(context_mode=ARM_MODE[WITH])
                sources[model] = origin.get(key, "")
        entry = {
            "qa_id": qa,
            "n": n,
            "generator": generator_of[qa],
            "title": titles[qa] or "",
            "models": verdicts,
        }
        if origin is not None:
            entry["job_ids"] = sources
        index.append(entry)

    return Core(
        generator_of=generator_of,
        trick_ids=trick_ids,
        counted_main=counted_main,
        reports=reports,
        summary_models=summary_models,
        lifts=lifts,
        material_pairs=dict(material_pairs),
        counted_pairs=counted_pairs,
        index=index,
        method=method,
    )


_POOLED = ("graded_alone", "graded_with", "right_alone", "right_with")


def material_breakdown(
    session: Session,
    jobs: Sequence[Job],
    core: Core,
    material_types: Mapping[str, str],
) -> list[dict[str, Any]]:
    """The run by material type: what the build made of each type and what
    the data added on it, all models pooled.

    Per type: ``articles`` in play and ``excluded`` of them (the jobs' article
    records; None — none kept), questions ``written`` and ``kept`` — not
    rejected by a check — with ``yield`` = kept / written (None — the jobs
    wrote none), and the figures over the asked questions (``asked``, rates
    and ``lift`` over every model's counted answers). The lift's likely range
    treats each model's answer to a question as its own pair. Empty when no
    type was named anywhere.
    """
    records = [r for job in jobs for r in article_records(job)]
    articles = Counter(str(r.get(material.META) or material.UNKNOWN) for r in records)
    excluded = Counter(
        str(r.get(material.META) or material.UNKNOWN)
        for r in records
        if r.get("excluded")
    )
    written: Counter[str] = Counter()
    kept: Counter[str] = Counter()
    for status, reason, code in session.connection().execute(
        select(
            QaPair.status, QaPair.status_reason, QaPair.meta[material.META].astext
        ).where(QaPair.job_id.in_([job.id for job in jobs]))
    ):
        key = code or material.UNKNOWN
        written[key] += 1
        kept[key] += status not in REMOVED_STATUSES or reason in SET_REASONS
    named = {*articles, *written, *material_types.values()} - {material.UNKNOWN}
    if not named:
        return []

    pooled: dict[str, Counter[str]] = defaultdict(Counter)
    for report in core.reports:
        for row in report.get("materials") or []:
            pooled[row["material_type"]].update({k: row[k] for k in _POOLED})
    asked = Counter(
        material_types.get(qa, material.UNKNOWN) for qa in core.generator_of
    )
    rows: list[dict[str, Any]] = []
    for code in {*articles, *written, *asked}:
        p = pooled[code]
        r_alone = rate(p["right_alone"], p["graded_alone"])
        r_with = rate(p["right_with"], p["graded_with"])
        rows.append(
            {
                "material_type": code,
                "articles": articles[code] if records else None,
                "excluded": excluded[code] if records else None,
                "written": written[code] if written else None,
                "kept": kept[code] if written else None,
                "yield": rate(kept[code], written[code]) if written else None,
                "asked": asked[code],
                "graded_alone": p["graded_alone"],
                "graded_with": p["graded_with"],
                "right_alone": p["right_alone"],
                "right_with": p["right_with"],
                "rate_alone": r_alone,
                "rate_with": r_with,
                "lift": lift(r_alone, r_with),
                **lift_range(core.material_pairs.get(code, {})),
            }
        )
    rows.sort(
        key=lambda r: _material_order(
            r["material_type"], r["articles"] or r["written"] or r["asked"]
        )
    )
    return rows


def run_entry(
    job: Job,
    core: Core,
    articles: dict[str, Any],
    *,
    asked: bool,
    window_days: int | None,
) -> dict[str, Any]:
    """The ``run`` part of a payload."""
    return {
        "job_id": job.id,
        "created_at": iso(job.created_at),
        "finished_at": iso(job.finished_at),
        "trigger": job.trigger,
        "window_days": window_days,
        **articles,
        "questions": len(core.generator_of) if asked else None,
        "models": core.summary_models,
        "lift_lo": min(core.lifts) if core.lifts else None,
        "lift_hi": max(core.lifts) if core.lifts else None,
    }


def compute(session: Session, job: Job, *, configured: Panel = ()) -> dict[str, Any]:
    """The whole payload of one job: summary, report and the question index."""
    if job.kind == JobKind.COMBINED.value:
        from syft_benchmark.report import combined_view

        return combined_view.compute(session, job, configured=configured)
    configured = resolve_panel(configured)
    ids = [job.id]
    pairs = question_pairs(session, ids)
    run_params = run_params_of(session, ids)
    rows = load_rows(session, ids)
    errors = last_errors(session, ids)

    judges = counting_judges(session, job, configured=configured)
    panel = [*judges, ""]
    answers = {
        key: Answer(pick(answer_rows, panel), answer_rows)
        for key, answer_rows in group_answers(rows, answer_key).items()
    }
    types = material_of(session, [qa for qa, *_ in pairs])
    core = aggregate_core(
        pairs, answers, rows, run_params, errors, material_types=types
    )

    window_days = window_days_of(job)
    articles = articles_of(
        session,
        ids,
        [qa for qa, *_ in core.counted_pairs],
        asked=bool(pairs),
        generated=bool(generation_of(job)),
    )
    run = run_entry(job, core, articles, asked=bool(pairs), window_days=window_days)
    since = (
        job.created_at - timedelta(days=window_days)
        if window_days and job.created_at
        else None
    )
    if is_scoped(job) or reask_of(job) is not None:
        # A document-scoped run's or a re-ask's period is its documents'
        # articles.
        period = (articles["articles_first"], articles["articles_last"])
    else:
        period = window_of(job) or (
            iso(since),
            iso(job.created_at) if since else None,
        )
    method = {
        "articles_from": period[0],
        "articles_to": period[1],
        **core.method,
        "archive_search": archive_search_of(session, job, core.method),
    }

    return {
        "run": run,
        "funnel": _funnel(
            session,
            job,
            set(core.generator_of),
            len(core.generator_of),
            len(core.trick_ids),
        ),
        "models": core.reports,
        "materials": material_breakdown(session, [job], core, types),
        "judges": judges,
        "method": method,
        "questions": core.index,
    }


def window_of(job: Job) -> tuple[str, str] | None:
    """The article window the launch recorded (``window_from``,
    ``window_to``); None for a launch from before it was recorded."""
    params = job.params or {}
    start, end = params.get(WINDOW_FROM), params.get(WINDOW_TO)
    if isinstance(start, str) and isinstance(end, str) and start and end:
        return start, end
    return None


def _path_exists(path: str) -> Any:
    return func.jsonb_path_exists(Result.retrieved, cast(literal(path), JSONPATH))


def archive_search_of(
    session: Session, job: Job, method: dict[str, Any]
) -> dict[str, Any]:
    """How the job's archive was searched: the launch's record
    (``archive_search.snapshot``), else the settings it kept, and whether its
    searches were hybrid, read from the chunks its answers recorded."""
    params = job.params or {}
    launch = params.get(archive_search.ARCHIVE_SEARCH)
    launch = launch if isinstance(launch, dict) else {}
    settings = params.get(SETTINGS_SNAPSHOT)
    settings = settings if isinstance(settings, dict) else {}
    recorded = _path_exists(f"$[*].{archive_search.CHUNK_ID}")
    hybrid = _path_exists(f"$[*].{archive_search.LEXICAL_RANK}")
    searches, hybrids = session.execute(
        select(
            func.count().filter(recorded),
            func.count().filter(recorded & hybrid),
        )
        .join(Run, Run.id == Result.run_id)
        .where(
            Run.job_id == job.id,
            Run.context_mode == ARM_MODE[WITH],
            Run.block == EvalBlock.DIRECT.value,
            Result.retrieval_hit.is_not(None),
        )
    ).one()
    return {
        "embedding_model": launch.get("embedding_model"),
        "chunks_asked": launch.get("chunks_asked", settings.get("retrieval_top_k")),
        "chunks_in_prompt": launch.get("chunks_in_prompt", method.get("context_docs")),
        "chunk_max_chars": launch.get(
            "chunk_max_chars", settings.get("fragment_max_chars")
        ),
        **archive_search.hybrid_summary(
            [True] * hybrids + [False] * (searches - hybrids)
        ),
    }


def _denial_rounds(
    rows: Sequence[_Row], run_params: Sequence[_RunParams]
) -> int | None:
    """The challenge limit of the run's denial_loop block; None — it did not run."""
    seen = [
        int(r.denial.get("limit") or 0)
        for r in rows
        if r.block == EvalBlock.DENIAL_LOOP.value and r.denial
    ]
    if max(seen, default=0):
        return max(seen)
    params = [
        int(p.denial_rounds)
        for p in run_params
        if p.block == EvalBlock.DENIAL_LOOP.value and isinstance(p.denial_rounds, int)
    ]
    return max(params, default=None)


def _repeats(
    rows: Sequence[_Row], run_params: Sequence[_RunParams]
) -> dict[str, Any] | None:
    """Repeats per temperature and the temperatures of the run's monte_carlo
    block; None — it did not run."""
    mc = [p for p in run_params if p.block == EvalBlock.MONTE_CARLO.value]
    trials = max((int(p.trials) for p in mc if isinstance(p.trials, int)), default=0)
    temps = {
        float(t)
        for p in mc
        if isinstance(p.temperatures, list)
        for t in p.temperatures
        if isinstance(t, int | float)
    }
    if trials and temps:
        return {"trials": trials, "temperatures": sorted(temps)}
    seen = [
        r.repeats
        for r in rows
        if r.block == EvalBlock.MONTE_CARLO.value
        and r.repeats
        and r.repeats.get("trials")
    ]
    if not seen:
        return None
    by_temp = [m.get("by_temperature") or {} for m in seen]
    temps = {float(t) for bt in by_temp if isinstance(bt, dict) for t in bt}
    if not temps:
        return None
    per_temp = max(-(-int(m["trials"]) // len(temps)) for m in seen)
    return {"trials": per_temp, "temperatures": sorted(temps)}


def _figures(
    model: str,
    asked: int,
    tally: dict[str, dict[str, int]],
    pairs: Counter[str],
) -> dict[str, Any]:
    """A model's figures; ``pairs`` holds its paired counts (``_count_arms``)
    for the lift's likely range."""
    alone, with_ = tally[ALONE], tally[WITH]
    rate_alone = rate(alone["correct"], alone["graded"])
    rate_with = rate(with_["correct"], with_["graded"])
    return {
        "model": model,
        "asked": asked,
        "graded_alone": alone["graded"],
        "graded_with": with_["graded"],
        "right_alone": alone["correct"],
        "right_with": with_["correct"],
        "rate_alone": rate_alone,
        "rate_with": rate_with,
        "lift": lift(rate_alone, rate_with),
        **lift_range(pairs),
        "made_up_alone": rate(alone["hallucinate"], alone["graded"]),
        "made_up_with": rate(with_["hallucinate"], with_["graded"]),
        "pending": alone["pending"] + with_["pending"],
        "technical": alone["technical"] + with_["technical"],
        "failure": None,
        "regrade": None,
        "searches": {ALONE: None, WITH: None},
    }


def _regrade(counts: list[int] | None) -> dict[str, int] | None:
    """Counted answers whose verdict is a re-grade, and how many changed."""
    if not counts or not counts[0]:
        return None
    return {"answers": counts[0], "changed": counts[1]}


def _searches(rows: Sequence[_Row]) -> dict[str, Any] | None:
    """How an arm's answers searched: the answers given search, how many of
    them have a provider-reported count, its total and the largest. None — no
    answer was given search."""
    if not rows:
        return None
    counts = [r.searches for r in rows if r.searches is not None]
    return {
        "answers": len(rows),
        "reported": len(counts),
        "total": sum(counts),
        "max": max(counts) if counts else None,
    }


FIGURE_KEYS = (
    "model",
    "asked",
    "graded_alone",
    "graded_with",
    "right_alone",
    "right_with",
    "rate_alone",
    "rate_with",
    "lift",
    "lift_low",
    "lift_high",
    "made_up_alone",
    "made_up_with",
    "pending",
    "technical",
    "failure",
    "regrade",
    "searches",
)


def _figures_only(report: dict[str, Any]) -> dict[str, Any]:
    return {key: report[key] for key in FIGURE_KEYS}


def _checks(
    model: str,
    asked_ids: Sequence[str],
    trick_ids: set[str],
    direct: dict[tuple[str, str, str], str],
    retrieval: dict[tuple[str, str], tuple[bool | None, Shown, bool | None]],
    blocks: dict[tuple[str, str], list[_Row]],
    agreement: Sequence[int],
    denial_limit_param: int | None,
) -> dict[str, Any]:
    pressed = [
        r.denial
        for r in blocks.get((model, EvalBlock.DENIAL_LOOP.value), [])
        if r.denial
    ]
    limit = max((int(d.get("limit") or 0) for d in pressed), default=0) or (
        denial_limit_param or 0
    )
    held = held_by_round(pressed, limit) if pressed else []
    kept = sum(1 for d in pressed if not d.get("flipped"))

    repeats = [
        r.repeats
        for r in blocks.get((model, EvalBlock.MONTE_CARLO.value), [])
        if r.repeats and r.repeats.get("trials")
    ]
    same = (
        round(sum(float(m.get("consistency") or 0) for m in repeats) / len(repeats), 4)
        if repeats
        else None
    )
    temperatures = accuracy_by_temperature(
        m.get("by_temperature") or {} for m in repeats
    )

    def trick(arm: str) -> tuple[int, int, int]:
        """Graded, made up (anything but abstaining or the web), from the web."""
        graded = [direct.get((model, arm, qa)) for qa in trick_ids]
        graded = [v for v in graded if v in OUTCOMES]
        web = sum(1 for v in graded if v == WEB_SOURCED)
        made_up = sum(1 for v in graded if v not in (ABSTAIN, WEB_SOURCED, INCOMPLETE))
        return len(graded), made_up, web

    trick_asked, trick_answered, trick_web = trick(WITH)
    trick_alone_asked, trick_alone_answered, trick_alone_web = trick(ALONE)

    searched = [
        r
        for r in (retrieval.get((model, qa)) for qa in asked_ids)
        if r and r[0] is not None
    ]
    found = sum(1 for hit, *_ in searched if hit)
    shown = sum(1 for _, s, _ in searched if s.value)
    # Only questions with answer evidence: trick questions have none.
    with_answer = [a for *_, a in searched if a is not None]
    answers, agreed = int(agreement[0]), int(agreement[1])
    return {
        "challenged": len(pressed),
        "denial_limit": (limit or None) if pressed else None,
        "held_by_round": held,
        "kept_right": rate(kept, len(pressed)),
        "repeated": len(repeats),
        "same_answer": same,
        "by_temperature": [
            {"t": float(t), "accuracy": acc} for t, acc in temperatures.items()
        ],
        "trick_asked": trick_asked,
        "trick_answered": trick_answered,
        "trick_alone_asked": trick_alone_asked,
        "trick_alone_answered": trick_alone_answered,
        "trick_web": trick_web,
        "trick_alone_web": trick_alone_web,
        "searched": len(searched),
        "search_found": rate(found, len(searched)),
        "missed": len(searched) - found,
        # A passage found past context_docs never reached the prompt.
        "search_shown": rate(shown, len(searched)),
        "shown_assumed": sum(1 for _, s, _ in searched if s.assumed),
        # The passages holding the answer were in the prompt, not only some
        # passage of the article.
        "answer_checked": len(with_answer),
        "answer_shown": rate(sum(with_answer), len(with_answer)),
        "answers": answers,
        "judges_agreed": agreed,
        "agreement": rate(agreed, answers),
    }


# --- the cache ------------------------------------------------------------


def _store(session: Session, job_id: str, payload: dict[str, Any]) -> None:
    session.execute(
        insert(RunAggregate)
        .values(job_id=job_id, version=AGGREGATE_VERSION, payload=payload)
        .on_conflict_do_update(
            index_elements=[RunAggregate.job_id],
            set_={
                "version": AGGREGATE_VERSION,
                "payload": payload,
                "computed_at": func.now(),
            },
        )
    )


def aggregate(session: Session, job: Job, *, configured: Panel = ()) -> dict[str, Any]:
    """The job's full payload: cached for a finished job, else computed."""
    if is_finished(job):
        row = session.execute(
            select(RunAggregate.payload).where(
                RunAggregate.job_id == job.id,
                RunAggregate.version == AGGREGATE_VERSION,
            )
        ).scalar_one_or_none()
        if row is not None:
            return dict(row)
    payload = compute(session, job, configured=configured)
    if is_finished(job):
        _store(session, job.id, payload)
    return payload


def warm(job_id: str, settings: Settings | None = None) -> None:
    """Compute and cache a finished job's figures, so the first read is fast."""
    try:
        with session_scope(settings) as session:
            job = session.get(Job, job_id)
            if job is None or not is_finished(job):
                return
            if session.execute(
                select(Run.id).where(Run.job_id == job_id).limit(1)
            ).first():
                aggregate(
                    session,
                    job,
                    configured=configured_panel(settings or get_settings()),
                )
    except Exception:  # noqa: BLE001 - a cold cache is only slower, never wrong
        logger.exception(f"job {job_id}: its figures were not precomputed")


def aggregate_parts(
    session: Session, job: Job, *parts: str, configured: Panel = ()
) -> list[Any]:
    """Top-level keys of the payload, without loading the rest when cached."""
    if is_finished(job):
        found = session.execute(
            select(*(RunAggregate.payload[part] for part in parts)).where(
                RunAggregate.job_id == job.id,
                RunAggregate.version == AGGREGATE_VERSION,
            )
        ).first()
        if found is not None:
            return list(found)
    payload = aggregate(session, job, configured=configured)
    return [payload[part] for part in parts]


def report_part(
    session: Session, job: Job, *, configured: Panel = ()
) -> dict[str, Any]:
    """The payload without the question index."""
    if is_finished(job):
        found = session.execute(
            select(RunAggregate.payload.op("-")("questions")).where(
                RunAggregate.job_id == job.id,
                RunAggregate.version == AGGREGATE_VERSION,
            )
        ).first()
        if found is not None:
            return dict(found[0])
    payload = dict(aggregate(session, job, configured=configured))
    payload.pop("questions", None)
    return payload


def summaries(
    session: Session, jobs: Sequence[Job], *, configured: Panel = ()
) -> dict[str, dict[str, Any]]:
    """The run summary of each job, computing the ones not cached."""
    ids = [job.id for job in jobs if is_finished(job)]
    cached: dict[str, dict[str, Any]] = {}
    if ids:
        cached = {
            job_id: run
            for job_id, run in session.execute(
                select(RunAggregate.job_id, RunAggregate.payload["run"]).where(
                    RunAggregate.job_id.in_(ids),
                    RunAggregate.version == AGGREGATE_VERSION,
                )
            )
        }
    out: dict[str, dict[str, Any]] = {}
    for job in jobs:
        out[job.id] = (
            cached.get(job.id) or aggregate(session, job, configured=configured)["run"]
        )
    return out
