"""The ``retrieval_eval`` figures as the report shows them: a run's compact
block and an endpoint's history, one point per eval."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from syft_benchmark.db.models import RetrievalEval
from syft_benchmark.retrieval.metrics import METRICS_VERSION
from syft_benchmark.runs import retrieval_eval

# The most points one history read returns, the newest kept.
HISTORY_LIMIT = 500


def summary(session: Session, row: RetrievalEval) -> dict[str, Any]:
    """The stored figures, recomputed when another metrics version or none."""
    stored = row.summary
    if stored and stored.get("version") == METRICS_VERSION:
        return stored
    return retrieval_eval.summary_of(session, row)


def job_block(session: Session, job_id: str) -> dict[str, Any] | None:
    """The run's compact block; None — the run measured no search."""
    row = session.scalar(select(RetrievalEval).where(RetrievalEval.job_id == job_id))
    if row is None:
        return None
    return retrieval_eval.block(row, summary(session, row))


def history(
    session: Session, target: str, *, limit: int = HISTORY_LIMIT
) -> dict[str, Any]:
    """The target's finished evals, oldest first: the figures with the
    settings and corpus fingerprints, so a change of search settings tells
    apart from a grown corpus."""
    rows = list(
        session.scalars(
            select(RetrievalEval)
            .where(
                RetrievalEval.target == target,
                RetrievalEval.finished_at.is_not(None),
            )
            .order_by(RetrievalEval.started_at.desc())
            .limit(limit)
        )
    )
    rows.reverse()
    points = []
    for row in rows:
        point = retrieval_eval.block(row, summary(session, row))
        corpus = (row.profile or {}).get("corpus") or {}
        point["corpus_documents"] = corpus.get("documents")
        points.append(point)
    return {"target": target, "metrics_version": METRICS_VERSION, "points": points}
