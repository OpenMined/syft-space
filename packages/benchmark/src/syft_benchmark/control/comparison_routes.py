"""Search comparisons (``control/comparisons.py``) over the control API.

The service routes carry no question or chunk text: ranks, statuses, file
names and scores only. The texts, the Excel export and the report document
are on the console routes, for comparisons that measured the session's target.
"""

from __future__ import annotations

import os
import tempfile
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from syft_benchmark.control import comparisons
from syft_benchmark.control import jobs as job_queue
from syft_benchmark.control.auth import ConsoleGuard, Guard
from syft_benchmark.db.models import SearchComparison
from syft_benchmark.db.session import session_scope
from syft_benchmark.report import comparison_document, comparison_xlsx
from syft_benchmark.retrieval.testset import Refused

router = APIRouter(tags=["search comparisons"])


class ComparisonRequest(BaseModel):
    """A test set and the targets to search it on, the baseline first."""

    model_config = ConfigDict(extra="forbid")

    test_set_id: str = Field(min_length=1)
    targets: list[str] = Field(
        min_length=1,
        max_length=comparisons.MAX_TARGETS,
        description="Target keys in order; the first is the baseline",
    )
    name: str = Field(default="", description="Empty — the test set's name and version")
    notes: str = ""


def _comparison_or_404(
    session: Session, comparison_id: str, target: str = ""
) -> SearchComparison:
    row = session.get(SearchComparison, comparison_id)
    if row is None or (target and target not in row.targets):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"no search comparison {comparison_id}"
        )
    return row


# --- service routes --------------------------------------------------------


@router.get("/comparisons")
def list_comparisons(conf: Guard) -> list[dict[str, Any]]:
    with session_scope(conf) as session:
        return [
            comparisons.view(session, row, with_summary=False)
            for row in comparisons.all_comparisons(session)
        ]


@router.post("/comparisons", status_code=status.HTTP_202_ACCEPTED)
def create_comparison(body: ComparisonRequest, conf: Guard) -> dict[str, Any]:
    """Store a comparison and queue its job."""
    with session_scope(conf) as session:
        try:
            row = comparisons.create(
                session,
                test_set_id=body.test_set_id,
                targets=body.targets,
                name=body.name,
                notes=body.notes,
            )
        except Refused as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)
            ) from exc
        session.refresh(row)
        return comparisons.view(session, row, with_summary=False)


@router.get("/comparisons/{comparison_id}")
def get_comparison(comparison_id: str, conf: Guard) -> dict[str, Any]:
    """The comparison, its targets' profiles, its job and its figures."""
    with session_scope(conf) as session:
        return comparisons.view(session, _comparison_or_404(session, comparison_id))


@router.get("/comparisons/{comparison_id}/questions")
def comparison_questions(
    comparison_id: str,
    conf: Guard,
    returned: Annotated[
        bool, Query(description="Add what each search returned, without texts")
    ] = False,
) -> dict[str, Any]:
    """Question × target: status, first rank by article and by answer."""
    with session_scope(conf) as session:
        row = _comparison_or_404(session, comparison_id)
        return comparisons.matrix(session, row, texts=False, returned=returned)


@router.post("/comparisons/{comparison_id}/cancel")
def cancel_comparison(comparison_id: str, conf: Guard) -> dict[str, Any]:
    """Ask the comparison's job to stop; what was searched stays."""
    with session_scope(conf) as session:
        row = _comparison_or_404(session, comparison_id)
        if not row.job_id or not job_queue.cancel(session, row.job_id):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"comparison {comparison_id} has already finished",
            )
        session.flush()
        return comparisons.view(session, row, with_summary=False)


@router.delete(
    "/comparisons/{comparison_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={409: {"description": "Its job is queued or running"}},
)
def delete_comparison(comparison_id: str, conf: Guard) -> None:
    with session_scope(conf) as session:
        row = _comparison_or_404(session, comparison_id)
        try:
            comparisons.delete(session, row)
        except comparisons.Busy as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


# --- console routes: comparisons that measured the session's target --------


@router.get("/console/comparisons")
def console_list_comparisons(auth: ConsoleGuard) -> list[dict[str, Any]]:
    with session_scope(auth.settings) as session:
        return [
            comparisons.view(session, row, with_summary=False)
            for row in comparisons.all_comparisons(session, target=auth.target_key)
        ]


@router.get("/console/comparisons/{comparison_id}/questions")
def console_comparison_questions(
    comparison_id: str, auth: ConsoleGuard
) -> dict[str, Any]:
    """The matrix with the question texts and the returned chunks' texts."""
    with session_scope(auth.settings) as session:
        row = _comparison_or_404(session, comparison_id, auth.target_key)
        return comparisons.matrix(session, row, texts=True)


@router.get("/console/comparisons/{comparison_id}/report.docx")
def console_comparison_document(comparison_id: str, auth: ConsoleGuard) -> Response:
    """The comparison's report document: figures and profiles, no texts."""
    with session_scope(auth.settings) as session:
        row = _comparison_or_404(session, comparison_id, auth.target_key)
        content = comparison_document.write(session, row)
        name = comparison_document.filename(row.name, row.created_at)
    return Response(
        content=content,
        media_type=comparison_document.MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/console/comparisons/{comparison_id}/export.xlsx")
def console_export_comparison(comparison_id: str, auth: ConsoleGuard) -> FileResponse:
    handle, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(handle)
    try:
        with session_scope(auth.settings) as session:
            row = _comparison_or_404(session, comparison_id, auth.target_key)
            comparison_xlsx.write(session, row, path)
            name = comparison_xlsx.filename(row.name, row.created_at)
    except BaseException:
        os.unlink(path)
        raise
    return FileResponse(
        path,
        media_type=comparison_xlsx.MEDIA_TYPE,
        filename=name,
        background=BackgroundTask(os.unlink, path),
    )
