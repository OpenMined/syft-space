"""The endpoint's search quality over time (``retrieval_eval``), one point per
run that measured it. Figures, fingerprints and counts only: no question or
chunk text."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from syft_benchmark.control.auth import ConsoleGuard, Guard
from syft_benchmark.db.session import session_scope
from syft_benchmark.report import retrieval_view

router = APIRouter(tags=["retrieval"])

Limit = Annotated[
    int,
    Query(ge=1, le=retrieval_view.HISTORY_LIMIT, description="The newest points"),
]


@router.get("/targets/{key}/retrieval-history")
def retrieval_history(
    key: str, conf: Guard, limit: Limit = retrieval_view.HISTORY_LIMIT
) -> dict[str, Any]:
    """The target's points, oldest first; kept after the target is deleted."""
    with session_scope(conf) as session:
        return retrieval_view.history(session, key, limit=limit)


@router.get("/console/report/retrieval-history")
def console_retrieval_history(
    auth: ConsoleGuard, limit: Limit = retrieval_view.HISTORY_LIMIT
) -> dict[str, Any]:
    """The session's target's points, oldest first."""
    with session_scope(auth.settings) as session:
        return retrieval_view.history(session, auth.target_key, limit=limit)
