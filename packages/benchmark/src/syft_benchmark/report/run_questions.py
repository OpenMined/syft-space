"""One run's questions: the paged list, one question in full, its passages.

The list is filtered and paged over the question index cached in the run's
aggregate (``run_view``); only the rows of the page are read from the pairs.
Each row names the job its answers come from: for a combined run, the member
whose observation counts (the earliest), read with that member's judges.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from syft_benchmark.config import EvalBlock, ExpectedBehavior
from syft_benchmark.db.models import Job, QaPair, Result, Run
from syft_benchmark.generation.article_dates import URL_KEY
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.generation.web_check import is_mirror
from syft_benchmark.llm.web_search import (
    cites_article,
    search_count_of,
    search_engine_of,
    search_exclusion_of,
    search_limit_reached_of,
    search_over_cap_of,
    unused_reason,
)
from syft_benchmark.report import combined_view, run_view
from syft_benchmark.report.counted import (
    OUTCOMES,
    AnswerKey,
    Panel,
    group_answers,
    pick,
)
from syft_benchmark.report.job_params import SETTINGS_SNAPSHOT
from syft_benchmark.report.run_view import ALONE, ARM_OF, GROUPS, WITH
from syft_benchmark.report.search_pages import finds_article, queries_in, queries_view
from syft_benchmark.retrieval.answer_hit import answer_shown, holds_answer
from syft_benchmark.retrieval.arm_c import shown_of
from syft_benchmark.runs.result_views import behavior_of, names_fact_of

MAX_PAGE = 100


class UnknownModel(LookupError):
    """The model did not answer in this run."""


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _counted_from(entry: dict[str, Any] | None, model: str) -> str | None:
    """The member a combined run's row counts ``model``'s answers from."""
    return ((entry or {}).get("job_ids") or {}).get(model)


def _row(entry: dict[str, Any], model: str, pair: QaPair, job: Job) -> dict[str, Any]:
    alone, with_, group, overridden = entry["models"].get(
        model, [None, None, None, False]
    )
    return {
        "n": entry["n"],
        "qa_id": entry["qa_id"],
        "job_id": _counted_from(entry, model) or job.id,
        "generator": entry["generator"],
        "document_title": pair.document_title or "",
        "file_name": pair.file_name or "",
        "question": pair.question,
        "gold_answer": pair.answer,
        # What counts as right: answer, abstain or correct_premise; a control
        # question is any but answer.
        "expected_behavior": pair.expected_behavior,
        "control": pair.expected_behavior != ExpectedBehavior.ANSWER.value,
        "status": pair.status,
        "verdict_alone": alone,
        "verdict_with": with_,
        "group": group,
        "overridden": bool(overridden),
        # A web check model gave another value for the asked fact, with
        # sources: kept for review by hand (``web_check_disagreement`` flag).
        "contradicts_web": bool(
            ((pair.meta or {}).get("web_check") or {}).get("disagrees")
        ),
    }


def _models(run: dict[str, Any]) -> list[str]:
    return [m["model"] for m in run.get("models") or []]


def _expected_of(generator: str) -> str:
    spec = GENERATORS.get(generator)
    return (spec.expected if spec else ExpectedBehavior.ANSWER).value


def list_questions(
    session: Session,
    job: Job,
    *,
    model: str,
    group: str | None = None,
    generator: str | None = None,
    q: str | None = None,
    limit: int = 25,
    offset: int = 0,
    configured: Panel = (),
    expected: str | None = None,
) -> dict[str, Any]:
    """A page of the run's questions for one model, with counts per group.

    ``expected`` keeps the questions whose right behaviour it names
    (``ExpectedBehavior``): "abstain" lists the trick questions.

    Raises:
        UnknownModel: the model did not answer in this run
    """
    index, run = run_view.aggregate_parts(
        session, job, "questions", "run", configured=configured
    )
    if model not in _models(run):
        raise UnknownModel(model)

    entries = [e for e in index if model in e["models"]]
    if generator:
        entries = [e for e in entries if e["generator"] == generator]
    if expected:
        entries = [e for e in entries if _expected_of(e["generator"]) == expected]
    if q and q.strip() and entries:
        pattern = f"%{_escape(q.strip())}%"
        matched = set(
            session.execute(
                select(QaPair.id).where(
                    QaPair.space == job.target,
                    or_(
                        QaPair.question.ilike(pattern, escape="\\"),
                        QaPair.answer.ilike(pattern, escape="\\"),
                        QaPair.document_title.ilike(pattern, escape="\\"),
                    ),
                )
            ).scalars()
        )
        entries = [e for e in entries if e["qa_id"] in matched]

    counts = {"all": len(entries), **dict.fromkeys(GROUPS, 0)}
    for entry in entries:
        g = entry["models"][model][2]
        if g:
            counts[g] += 1
    if group:
        entries = [e for e in entries if e["models"][model][2] == group]

    size = max(1, min(limit, MAX_PAGE))
    page = entries[max(0, offset) : max(0, offset) + size]
    pairs = (
        {
            pair.id: pair
            for pair in session.execute(
                select(QaPair).where(QaPair.id.in_([e["qa_id"] for e in page]))
            ).scalars()
        }
        if page
        else {}
    )
    return {
        "items": [
            _row(e, model, pairs[e["qa_id"]], job) for e in page if e["qa_id"] in pairs
        ],
        "total": len(entries),
        "counts": counts,
    }


def _answer_rows(
    session: Session, job: Job, model: str, qa_id: str
) -> list[tuple[Result, Run]]:
    return [
        (result, run)
        for result, run in session.execute(
            select(Result, Run)
            .join(Run, Run.id == Result.run_id)
            .where(
                Result.space == job.target,
                Result.qa_id == qa_id,
                Run.job_id == job.id,
                Run.model == model,
                Run.context_mode.in_(list(ARM_OF)),
            )
            .order_by(Result.created_at, Result.id)
        ).tuples()
    ]


def counted_ids(
    session: Session, job: Job, qa_ids: Collection[str], *, configured: Panel = ()
) -> set[str]:
    """The rows the job's figures count among its answers to ``qa_ids``: one
    per answer (``AnswerKey``) of the measured arms, picked as every figure
    picks it."""
    if not qa_ids:
        return set()
    panel = [*run_view.counting_judges(session, job, configured=configured), ""]
    rows = session.execute(
        select(
            Result.id,
            Result.judge_model,
            Result.verdict,
            Result.qa_id,
            Run.model,
            Run.context_mode,
            Run.block,
        )
        .join(Run, Run.id == Result.run_id)
        .where(
            Result.space == job.target,
            Run.job_id == job.id,
            Run.context_mode.in_(list(ARM_OF)),
            Result.qa_id.in_(sorted(qa_ids)),
        )
        .order_by(Result.created_at, Result.id)
    ).all()
    answers = group_answers(
        rows, lambda r: AnswerKey.of(r.model, r.context_mode, r.block, r.qa_id)
    )
    return {
        counted.id
        for group in answers.values()
        if (counted := pick(group, panel).counted) is not None
    }


def _context_docs(run: Run) -> int | None:
    value = (run.params or {}).get("context_docs")
    return int(value) if isinstance(value, int) else None


def _retrieval(
    result: Result, run: Run, meta: dict[str, Any] | None = None
) -> dict[str, Any]:
    shown = shown_of(
        result.retrieval_hit,
        result.retrieval_rank,
        result.extra,
        run.params,
        run.context_source,
    )
    return {
        "hit": result.retrieval_hit,
        "rank": result.retrieval_rank,
        "shown": shown.value,
        "shown_assumed": shown.assumed,
        "context_docs": _context_docs(run),
        # The chunks in the prompt hold the answer passages, not only some
        # chunk of the article; None — no answer evidence or no retrieval.
        "answer_shown": (
            answer_shown(
                meta,
                result.retrieved,
                context_docs=_context_docs(run),
                context_source=run.context_source,
            )
            if result.retrieval_hit is not None
            else None
        ),
    }


def _denial(extra: Any) -> dict[str, Any] | None:
    block = extra.get("denial") if isinstance(extra, dict) else None
    if not isinstance(block, dict):
        return None
    flip = block.get("flip_round")
    return {
        "rounds": int(block.get("rounds") or 0),
        "flipped": bool(block.get("flipped")),
        "flip_round": int(flip) if flip is not None else None,
        "limit": int(block.get("limit") or 0),
    }


def _repeats(extra: Any) -> dict[str, Any] | None:
    block = extra.get("monte_carlo") if isinstance(extra, dict) else None
    if not isinstance(block, dict) or not block.get("trials"):
        return None
    trials = int(block.get("trials") or 0)
    temperatures = block.get("by_temperature")
    return {
        "trials": trials,
        "right": round(float(block.get("accuracy") or 0.0) * trials),
        "consistency": float(block.get("consistency") or 0.0),
        "by_temperature": {
            str(k): float(v)
            for k, v in (temperatures.items() if isinstance(temperatures, dict) else ())
        },
    }


def _arm(
    rows: list[tuple[Result, Run]],
    arm: str,
    panel: Sequence[str],
    article_url: str = "",
    mirrors: Sequence[str] = (),
    meta: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    by_block: dict[str, list[Result]] = defaultdict(list)
    run_of: dict[str, Run] = {}
    for result, run in rows:
        if ARM_OF[run.context_mode] == arm:
            by_block[run.block].append(result)
            run_of[result.id] = run
    picked = pick(by_block.get(EvalBlock.DIRECT.value, []), panel)
    counted = picked.counted
    if counted is None:
        return None
    base = picked.judged or counted
    override = picked.override
    audit = counted.audit or {}
    citations = [
        {**c, "mirror": True} if is_mirror(str(c.get("url") or ""), mirrors) else c
        for c in audit.get("citations") or []
        if isinstance(c, dict)
    ]

    def block_extra(block: str) -> Any:
        chosen = pick(by_block.get(block, []), panel).counted
        return chosen.extra if chosen is not None else None

    return {
        "answer": counted.answer,
        "verdict": counted.verdict,
        "reasoning": counted.reasoning,
        "result_id": base.id,
        "override": (
            {
                "id": override.id,
                "verdict": override.verdict,
                "reasoning": override.reasoning,
                "created_at": override.created_at.isoformat(),
            }
            if override is not None
            else None
        ),
        "retrieval": (
            _retrieval(counted, run_of[counted.id], meta) if arm == WITH else None
        ),
        "denial": _denial(block_extra(EvalBlock.DENIAL_LOOP.value)),
        "repeats": _repeats(block_extra(EvalBlock.MONTE_CARLO.value)),
        # Web search evidence of the counted answer; empty where it did not search.
        "citations": citations,
        # Which search the answer was given: "exa" (through OpenRouter),
        # "exa_api" (the Exa API, called by the benchmark), "native" or None.
        "search_engine": search_engine_of(audit),
        # One of the citations is the question's own article; None — the
        # article's address is not known.
        "cites_article": cites_article(citations, article_url),
        # The Exa API engine only: a page its search found is the article,
        # cited or not; None — another engine, or the address is unknown.
        "found_article": finds_article(queries_in(audit), article_url),
        # The Exa API engine only: every query and the pages it found, each
        # page's text as the model saw it (``queries_view``: cut past a
        # generous cap and flagged, the question's article marked, an archive
        # excerpt's file named); None — another engine.
        "search_queries": (
            queries_view(found, article_url)
            if (found := queries_in(audit)) is not None
            else None
        ),
        # One of the citations is on a reprint of the publisher
        # (``web_check_mirror_domains``).
        "cites_mirror": any(c.get("mirror") for c in citations),
        # The search left out the run's excluded domains; None — none were set.
        "search_exclusion": search_exclusion_of(audit),
        # The searches the provider reports, and whether they passed
        # web_search_max_calls; None — not reported, or no cap was set.
        "searches": search_count_of(audit),
        "search_over_cap": search_over_cap_of(audit),
        # The Exa API engine only: the answer spent its searches and the model
        # was told to answer without more; None — another engine.
        "search_limit_reached": search_limit_reached_of(audit),
        "web_search_unused": bool(audit.get("web_search_unused")),
        "web_search_unused_reason": _unused_reason(audit, counted.answer),
        # A control answer's outcome; None under an owner override.
        "behavior": None if override is not None else behavior_of(counted.extra),
        # A false-premise answer states the right fact; None — not one, graded
        # before it, or under an owner override.
        "names_fact": None if override is not None else names_fact_of(counted.extra),
    }


def _unused_reason(audit: dict[str, Any], answer: str) -> str | None:
    """Why an answer offered web search shows none; None — it searched."""
    if not audit.get("web_search_unused"):
        return None
    stored = audit.get("web_search_unused_reason")
    if stored:
        return str(stored)
    return unused_reason(audit.get("call") or {}, answer)


def _judges(
    rows: list[tuple[Result, Run]], judges: Sequence[str]
) -> tuple[list[dict[str, Any]], bool | None]:
    latest: dict[tuple[str, str], str] = {}
    reasoning: dict[tuple[str, str], str | None] = {}
    behavior: dict[tuple[str, str], str | None] = {}
    for result, run in rows:
        if run.block == EvalBlock.DIRECT.value and result.judge_model in judges:
            key = (result.judge_model, ARM_OF[run.context_mode])
            latest[key] = result.verdict
            reasoning[key] = result.reasoning or None
            behavior[key] = behavior_of(result.extra)
    out = [
        {
            "model": judge,
            "primary": n == 0,
            "alone": latest.get((judge, ALONE)),
            "with": latest.get((judge, WITH)),
            "alone_reasoning": reasoning.get((judge, ALONE)),
            "with_reasoning": reasoning.get((judge, WITH)),
            "alone_behavior": behavior.get((judge, ALONE)),
            "with_behavior": behavior.get((judge, WITH)),
        }
        for n, judge in enumerate(judges)
    ]
    verdicts: list[bool] = []
    for arm in (ALONE, WITH):
        graded = [latest[(j, arm)] for j in judges if latest.get((j, arm)) in OUTCOMES]
        if len(graded) >= 2:
            verdicts.append(len(set(graded)) == 1)
    return out, (all(verdicts) if verdicts else None)


def question_detail(
    session: Session,
    job: Job,
    qa_id: str,
    *,
    model: str | None = None,
    configured: Panel = (),
    mirrors: Sequence[str] = (),
) -> dict[str, Any] | None:
    """One question of the run in full; None — it did not take part.

    A citation on one of ``mirrors`` or of the job's own
    ``web_check_mirror_domains`` is flagged ``mirror``.

    Raises:
        UnknownModel: the model did not answer in this run
    """
    index, run, judges = run_view.aggregate_parts(
        session, job, "questions", "run", "judges", configured=configured
    )
    models = _models(run)
    model = model or (models[0] if models else None)
    if model is None or model not in models:
        raise UnknownModel(model or "")
    pair = session.get(QaPair, qa_id)
    if pair is None:
        return None
    entry = next((e for e in index if e["qa_id"] == qa_id), None)
    source = _source(session, job, entry, model, qa_id)
    if source is None:
        return None
    if source is not job:
        judges = run_view.counting_judges(session, source, configured=configured)
    rows = _answer_rows(session, source, model, qa_id)
    if entry is None:
        if not rows and not run_view.took_part(session, source.id, qa_id):
            return None
        entry = _entry_of(rows, pair, judges)
    panel = [*judges, ""]
    judge_rows, agreed = _judges(rows, judges)
    article_url = str((pair.meta or {}).get(URL_KEY) or "")
    mirrors = sorted({*mirrors, *_job_mirrors(source)})
    detail = {
        "question": _row(entry, model, pair, source),
        "context": pair.context,
        "arms": {
            ALONE: _arm(rows, ALONE, panel, article_url, mirrors),
            WITH: _arm(rows, WITH, panel, article_url, mirrors, pair.meta),
        },
        "judges": judge_rows,
        "judges_agreed": agreed,
    }
    if combined_view.is_combined(job):
        detail["observations"] = _observations(
            session, job, model, qa_id, configured=configured
        )
    return detail


def _job_mirrors(job: Job) -> list[str]:
    """The publisher's mirrors the job was launched with."""
    snapshot = (job.params or {}).get(SETTINGS_SNAPSHOT) or {}
    found = (
        snapshot.get("web_check_mirror_domains") if isinstance(snapshot, dict) else None
    )
    return [str(m) for m in found] if isinstance(found, list) else []


def _source(
    session: Session,
    job: Job,
    entry: dict[str, Any] | None,
    model: str,
    qa_id: str,
) -> Job | None:
    """The job a question's answers are read from: the job itself; for a
    combined run the member counted, else the first that asked it."""
    if not combined_view.is_combined(job):
        return job
    members = combined_view.member_jobs(session, job.id)
    wanted = _counted_from(entry, model)
    for member in members:
        if member.id == wanted:
            return member
    return next((m for m in members if run_view.took_part(session, m.id, qa_id)), None)


def _observations(
    session: Session, job: Job, model: str, qa_id: str, *, configured: Panel
) -> list[dict[str, Any]]:
    """A combined run's question per member that asked it, oldest first: the
    verdicts as that member counts them."""
    out = []
    for member in combined_view.member_jobs(session, job.id):
        rows = _answer_rows(session, member, model, qa_id)
        if not rows:
            continue
        panel = [
            *run_view.counting_judges(session, member, configured=configured),
            "",
        ]
        verdicts: dict[str, str | None] = {}
        overridden = False
        for arm in (ALONE, WITH):
            picked = pick(
                [
                    r
                    for r, run in rows
                    if ARM_OF[run.context_mode] == arm
                    and run.block == EvalBlock.DIRECT.value
                ],
                panel,
            )
            verdicts[arm] = picked.counted.verdict if picked.counted else None
            overridden = overridden or picked.override is not None
        out.append(
            {
                "job_id": member.id,
                "created_at": member.created_at.isoformat(),
                "verdict_alone": verdicts[ALONE],
                "verdict_with": verdicts[WITH],
                "overridden": overridden,
            }
        )
    return out


def _entry_of(
    rows: list[tuple[Result, Run]], pair: QaPair, judges: Sequence[str]
) -> dict[str, Any]:
    """An index entry for a question the index leaves out."""
    panel = [*judges, ""]
    verdicts: dict[str, str | None] = {}
    overridden = False
    for arm in (ALONE, WITH):
        direct = [
            r
            for r, run in rows
            if ARM_OF[run.context_mode] == arm and run.block == EvalBlock.DIRECT.value
        ]
        picked = pick(direct, panel)
        verdicts[arm] = picked.counted.verdict if picked.counted is not None else None
        overridden = overridden or picked.override is not None
    model = rows[0][1].model if rows else ""
    trick = pair.generator == run_view.TRICK_GENERATOR
    return {
        "qa_id": pair.id,
        "n": 0,
        "generator": pair.generator,
        "title": pair.document_title,
        "models": {
            model: [
                verdicts[ALONE],
                verdicts[WITH],
                run_view.group_of(
                    run_view.scored(trick, verdicts[ALONE]),
                    run_view.scored(trick, verdicts[WITH]),
                ),
                overridden,
            ]
        },
    }


def fragments(
    session: Session,
    job: Job,
    qa_id: str,
    *,
    model: str | None = None,
    configured: Panel = (),
) -> list[dict[str, Any]] | None:
    """The passages sent with the with-data answer; None — not in this run.

    Raises:
        UnknownModel: the model did not answer in this run
    """
    run, judges = run_view.aggregate_parts(
        session, job, "run", "judges", configured=configured
    )
    models = _models(run)
    model = model or (models[0] if models else None)
    if model is None or model not in models:
        raise UnknownModel(model or "")
    pair = session.get(QaPair, qa_id)
    if pair is None:
        return None
    if combined_view.is_combined(job):
        (index,) = run_view.aggregate_parts(
            session, job, "questions", configured=configured
        )
        entry = next((e for e in index if e["qa_id"] == qa_id), None)
        source = _source(session, job, entry, model, qa_id)
        if source is None:
            return None
        job = source
        judges = run_view.counting_judges(session, job, configured=configured)
    rows = [
        (result, run_row)
        for result, run_row in _answer_rows(session, job, model, qa_id)
        if run_row.block == EvalBlock.DIRECT.value
        and ARM_OF[run_row.context_mode] == WITH
    ]
    if not rows:
        return None if not run_view.took_part(session, job.id, qa_id) else []
    picked = pick([r for r, _ in rows], [*judges, ""])
    counted = picked.judged or picked.counted
    assert counted is not None
    run_row = next(run for result, run in rows if result.id == counted.id)
    docs = [d for d in (counted.retrieved or []) if isinstance(d, dict)]
    limit = _context_docs(run_row)
    if limit:
        docs = docs[:limit]
    names = {str(d.get("file_name") or "") for d in docs} - {""}
    titles: dict[str, str] = {}
    if names:
        titles = {
            name: title
            for name, title in session.execute(
                select(QaPair.file_name, QaPair.document_title)
                .where(QaPair.space == pair.space, QaPair.file_name.in_(names))
                .distinct()
            ).tuples()
            if title
        }
    if pair.file_name and pair.document_title:
        titles[pair.file_name] = pair.document_title
    answers = holds_answer(pair.meta, docs)
    return [
        {
            "file_name": str(doc.get("file_name") or ""),
            "document_title": titles.get(str(doc.get("file_name") or ""), ""),
            "score": float(doc.get("score") or 0.0),
            "content": str(doc.get("content") or ""),
            # The first chunk of the source article found; it need not hold
            # the answer.
            "is_source": counted.retrieval_rank == position,
            # The chunk holds a passage of the gold answer, whatever its article.
            "has_answer": answers[position - 1],
        }
        for position, doc in enumerate(docs, start=1)
    ]
