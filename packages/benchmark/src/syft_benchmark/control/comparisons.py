"""Search comparisons: creating one (and its job), reading it back, deleting it.

A comparison belongs to no single target, so its job has an empty ``target``
and never shows in a target's job list; it runs in the worker's main lane,
one measurement at a time, so no other job's load lands in its latencies.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from syft_benchmark.config import JobKind, JobPhase, JobState, Settings
from syft_benchmark.control.compose import settings_for
from syft_benchmark.db.models import (
    Job,
    SearchComparison,
    SearchComparisonResult,
    SearchComparisonTarget,
    Target,
    TestSet,
    TestSetItem,
)
from syft_benchmark.report import job_params
from syft_benchmark.retrieval import comparison as scoring
from syft_benchmark.retrieval.metrics import METRICS_VERSION
from syft_benchmark.retrieval.testset import Refused
from syft_benchmark.runs import comparison as runner
from syft_benchmark.runs.endpoint import RETRIEVAL_ONLY_TOKENS

# The job's params key naming its comparison.
COMPARISON_ID = "comparison_id"

MAX_TARGETS = 20


class Busy(Exception):
    """The comparison's job is queued or running."""


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def create(
    session: Session,
    *,
    test_set_id: str,
    targets: Sequence[str],
    name: str = "",
    notes: str = "",
    trigger: str = "manual",
) -> SearchComparison:
    """Store a comparison and queue its job.

    Raises:
        Refused: no such test set, no or repeated targets, an unknown target
    """
    test_set = session.get(TestSet, test_set_id)
    if test_set is None:
        raise Refused(f"no test set {test_set_id}")
    keys = [key.strip() for key in targets if key.strip()]
    if not keys:
        raise Refused("name at least one target")
    if len(set(keys)) != len(keys):
        raise Refused("a target is named twice")
    if len(keys) > MAX_TARGETS:
        raise Refused(f"at most {MAX_TARGETS} targets")
    rows = {
        row.key: row
        for row in session.scalars(select(Target).where(Target.key.in_(keys)))
    }
    unknown = [key for key in keys if key not in rows]
    if unknown:
        raise Refused(f"no such target: {', '.join(unknown)}")
    label = name.strip() or f"{test_set.name} v{test_set.version}"
    if len(label) > 200:
        raise Refused("a comparison name is at most 200 characters")

    comparison_id = uuid.uuid4().hex
    job = Job(
        id=uuid.uuid4().hex,
        target="",
        state=JobState.QUEUED.value,
        phase=JobPhase.PENDING.value,
        kind=JobKind.COMPARISON.value,
        trigger=trigger,
        params={COMPARISON_ID: comparison_id},
    )
    row = SearchComparison(
        id=comparison_id,
        name=label,
        notes=notes,
        test_set_id=test_set.id,
        targets=keys,
        depth=scoring.DEPTH,
        query={
            "messages": "the question text as stored",
            "limit": scoring.DEPTH,
            "similarity_threshold": 0.0,
            "max_tokens": RETRIEVAL_ONLY_TOKENS,
        },
        metrics_version=METRICS_VERSION,
        job_id=job.id,
    )
    session.add(job)
    session.add(row)
    session.flush()
    session.add_all(
        SearchComparisonTarget(
            comparison_id=comparison_id,
            position=position,
            target=key,
            title=rows[key].title or "",
            endpoint=rows[key].endpoint or "",
            settings={},
        )
        for position, key in enumerate(keys)
    )
    session.flush()
    return row


def endpoints(
    session: Session, row: SearchComparison, base: Settings
) -> list[runner.Endpoint]:
    """The comparison's targets resolved now; a deleted one has no space."""
    out: list[runner.Endpoint] = []
    for key in row.targets:
        target = session.get(Target, key)
        if target is None:
            out.append(runner.Endpoint(key=key))
            continue
        conf, space = settings_for(target, base)
        out.append(runner.Endpoint(key=key, settings=conf, space=space))
    return out


def of_job(session: Session, job_id: str) -> SearchComparison | None:
    return session.scalar(
        select(SearchComparison).where(SearchComparison.job_id == job_id)
    )


def all_comparisons(session: Session, *, target: str = "") -> list[SearchComparison]:
    """Newest first; ``target`` keeps those measuring it."""
    rows = list(
        session.scalars(
            select(SearchComparison).order_by(SearchComparison.created_at.desc())
        )
    )
    return [row for row in rows if not target or target in row.targets]


def _job_view(job: Job | None) -> dict[str, Any] | None:
    if job is None:
        return None
    return {
        "id": job.id,
        "state": job.state,
        "phase": job.phase,
        "done": job.done,
        "total": job.total,
        "model": job.model,
        "step_done": job.step_done,
        "step_total": job.step_total,
        "message": job.message,
        "error": job.error,
        **job_params.job_times(job),
    }


def _active(job: Job | None) -> bool:
    return job is not None and job.state in job_params.ACTIVE_STATES


def summary(session: Session, row: SearchComparison) -> dict[str, Any] | None:
    """The figures: the stored ones, recomputed when missing or of another
    metrics version; None while the job is queued or running."""
    job = session.get(Job, row.job_id) if row.job_id else None
    if _active(job):
        return None
    if row.summary is None or row.summary.get("version") != METRICS_VERSION:
        row.summary = runner.summary_of(session, row)
    return row.summary


def _headline(found: dict[str, Any], view: str) -> float | None:
    recall = (found.get(f"by_{view}") or {}).get("recall") or {}
    value = recall.get(str(scoring.COMPARE_K))
    return float(value) if value is not None else None


def view(
    session: Session, row: SearchComparison, *, with_summary: bool = True
) -> dict[str, Any]:
    """The comparison as the API gives it."""
    test_set = session.get(TestSet, row.test_set_id)
    job = session.get(Job, row.job_id) if row.job_id else None
    targets = list(
        session.scalars(
            select(SearchComparisonTarget)
            .where(SearchComparisonTarget.comparison_id == row.id)
            .order_by(SearchComparisonTarget.position)
        )
    )
    out: dict[str, Any] = {
        "id": row.id,
        "name": row.name,
        "notes": row.notes,
        "test_set": (
            {
                "id": test_set.id,
                "name": test_set.name,
                "version": test_set.version,
                "corpus": test_set.corpus,
                "item_count": test_set.item_count,
                "digest": test_set.digest,
            }
            if test_set is not None
            else None
        ),
        "targets": [
            {
                "target": t.target,
                "title": t.title,
                "endpoint": t.endpoint,
                "endpoint_mode": t.endpoint_mode,
                "profile": t.profile,
                "profile_fingerprint": t.profile_fingerprint,
                "settings_fingerprint": t.settings_fingerprint,
                "profile_error": t.profile_error,
                "settings": t.settings,
                "error": t.error,
                "started_at": _iso(t.started_at),
                "finished_at": _iso(t.finished_at),
            }
            for t in targets
        ],
        "depth": row.depth,
        "query": row.query,
        "metrics_version": row.metrics_version,
        "created_at": _iso(row.created_at),
        "finished_at": _iso(row.finished_at),
        "job": _job_view(job),
    }
    if with_summary:
        out["summary"] = summary(session, row)
    else:
        figures = row.summary or {}
        out["headline"] = [
            {
                "target": t.get("target"),
                f"recall@{scoring.COMPARE_K}": {
                    v: _headline(t.get("found") or {}, v) for v in scoring.VIEWS
                },
            }
            for t in figures.get("targets") or []
        ]
    return out


def profiles(session: Session, row: SearchComparison) -> list[SearchComparisonTarget]:
    return list(
        session.scalars(
            select(SearchComparisonTarget)
            .where(SearchComparisonTarget.comparison_id == row.id)
            .order_by(SearchComparisonTarget.position)
        )
    )


def results_of(
    session: Session, row: SearchComparison
) -> dict[tuple[int, str], SearchComparisonResult]:
    return {
        (r.position, r.target): r
        for r in session.scalars(
            select(SearchComparisonResult).where(
                SearchComparisonResult.comparison_id == row.id
            )
        )
    }


def items_of(session: Session, row: SearchComparison) -> list[TestSetItem]:
    return list(
        session.scalars(
            select(TestSetItem)
            .where(TestSetItem.test_set_id == row.test_set_id)
            .order_by(TestSetItem.position)
        )
    )


def _cell(
    result: SearchComparisonResult | None, *, texts: bool, returned: bool
) -> dict[str, Any] | None:
    if result is None:
        return None
    cell: dict[str, Any] = {
        "status": result.status,
        "first_article": result.first_article,
        "first_answer": result.first_answer,
        "latency_ms": result.latency_ms,
        "error": result.error,
    }
    if returned or texts:
        cell["returned"] = [
            {
                key: value
                for key, value in found.items()
                if texts or key not in ("text", "chars")
            }
            for found in result.results
        ]
    return cell


def matrix(
    session: Session, row: SearchComparison, *, texts: bool, returned: bool = False
) -> dict[str, Any]:
    """Question × target: status and first ranks; ``returned`` adds what the
    search returned (file, chunk id, score), ``texts`` the question and chunk
    texts too."""
    found = results_of(session, row)
    items = []
    for item in items_of(session, row):
        entry: dict[str, Any] = {
            "position": item.position,
            "qa_id": item.qa_id,
            "kind": item.kind,
            "control": item.control,
            "gold_level": item.gold_level,
            "gold_files": [name for name, _ in scoring.gold_articles(item.gold)],
            "has_passage": bool(scoring.gold_of(item.gold).passages),
        }
        if texts:
            entry["question"] = item.question
            entry["answer"] = item.answer
        entry["targets"] = {
            key: _cell(found.get((item.position, key)), texts=texts, returned=returned)
            for key in row.targets
        }
        items.append(entry)
    return {
        "id": row.id,
        "targets": list(row.targets),
        "depth": row.depth,
        "items": items,
    }


def delete(session: Session, row: SearchComparison) -> None:
    """Delete the comparison, its rows and its job.

    Raises:
        Busy: its job is queued or running
    """
    job = session.get(Job, row.job_id) if row.job_id else None
    if _active(job):
        raise Busy(f"comparison {row.id} is still running")
    session.delete(row)
    session.flush()
    if job is not None:
        session.execute(sa_delete(Job).where(Job.id == job.id))
