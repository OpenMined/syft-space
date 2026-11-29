"""Test sets (``retrieval/testset.py``) over the control API.

The service routes never hand out question, answer or evidence text: items
come with their kind, gold level and article file names only. The texts and
the export are on the console routes, for the sets taken from the session's
own target.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from syft_benchmark.config import PairStatus
from syft_benchmark.control.auth import ConsoleGuard, Guard
from syft_benchmark.db.models import TestSet
from syft_benchmark.db.session import session_scope
from syft_benchmark.retrieval import testset

router = APIRouter(tags=["test sets"])


class TestSetRequest(BaseModel):
    """Which stored questions to freeze into a set, and what to call it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    version: int | None = Field(
        default=None, ge=1, description="Omitted — one past the name's latest"
    )
    corpus: str = Field(
        default="", description="Omitted — the collections the questions came from"
    )
    notes: str = ""
    jobs: list[str] = Field(
        default_factory=list, description="A combined job stands for its members"
    )
    statuses: list[PairStatus] = Field(default_factory=lambda: [PairStatus.ACTIVE])
    kinds: list[str] = Field(default_factory=list, description="Empty — every kind")
    created_from: datetime | None = None
    created_to: datetime | None = Field(default=None, description="Exclusive")
    exclude: list[str] = Field(
        default_factory=list, description="Pair ids to leave out"
    )
    derive_evidence: bool = Field(
        default=False,
        description="For questions without stored gold: masking and MCQ answer "
        "sentences found verbatim in the stored chunk text",
    )

    def selection(self, target: str) -> testset.Selection:
        return testset.Selection(
            target=target,
            jobs=self.jobs,
            statuses=[value.value for value in self.statuses],
            kinds=self.kinds,
            created_from=self.created_from,
            created_to=self.created_to,
            exclude=self.exclude,
            derive_evidence=self.derive_evidence,
        )


class TestSetCreate(TestSetRequest):
    target: str = Field(default="", description="Empty — whatever the jobs name")


class TestSetImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: dict[str, Any] = Field(
        description="An export, as the export route gives it"
    )
    name: str = Field(default="", description="Empty — the exported name")
    version: int | None = Field(
        default=None, ge=1, description="Omitted — the exported one"
    )


def _refuse(exc: Exception) -> NoReturn:
    if isinstance(exc, testset.Conflict):
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


def _create(session: Session, body: TestSetRequest, target: str) -> dict[str, Any]:
    try:
        row = testset.create(
            session,
            body.name,
            body.selection(target),
            version=body.version,
            corpus=body.corpus,
            notes=body.notes,
        )
    except (testset.Refused, testset.Conflict) as exc:
        _refuse(exc)
    session.flush()
    session.refresh(row)
    return testset.summary(row)


def _set_or_404(session: Session, set_id: str, target: str = "") -> TestSet:
    row = session.get(TestSet, set_id)
    if row is None or (target and not testset.from_target(row, target)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no test set {set_id}")
    return row


def _delete(session: Session, row: TestSet) -> None:
    try:
        testset.delete(session, row)
    except testset.Conflict as exc:
        _refuse(exc)


# --- service routes --------------------------------------------------------


@router.get("/test-sets")
def list_test_sets(conf: Guard) -> list[dict[str, Any]]:
    with session_scope(conf) as session:
        return [testset.summary(row) for row in testset.all_sets(session)]


@router.get("/test-sets/{set_id}")
def get_test_set(set_id: str, conf: Guard) -> dict[str, Any]:
    """The set and its items, without texts."""
    with session_scope(conf) as session:
        row = _set_or_404(session, set_id)
        items = testset.items_of(session, set_id)
        return {
            **testset.summary(row),
            "items": [testset.item_view(item, texts=False) for item in items],
        }


@router.post(
    "/test-sets",
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "The name and version exist"}},
)
def create_test_set(body: TestSetCreate, conf: Guard) -> dict[str, Any]:
    with session_scope(conf) as session:
        return _create(session, body, body.target)


@router.post(
    "/test-sets/import",
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"description": "The same set is already here"},
        409: {"description": "The name and version exist with other items"},
    },
)
def import_test_set(body: TestSetImport, conf: Guard) -> Any:
    with session_scope(conf) as session:
        try:
            row, created = testset.import_set(
                session, body.document, name=body.name, version=body.version
            )
        except (testset.Refused, testset.Conflict) as exc:
            _refuse(exc)
        session.flush()
        session.refresh(row)
        view = testset.summary(row)
    if created:
        return view
    return JSONResponse(status_code=status.HTTP_200_OK, content=view)


@router.delete(
    "/test-sets/{set_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={409: {"description": "Something refers to the set"}},
)
def delete_test_set(set_id: str, conf: Guard) -> None:
    with session_scope(conf) as session:
        _delete(session, _set_or_404(session, set_id))


# --- console routes: the session's target's sets, with texts ---------------


@router.get("/console/test-sets")
def console_list_test_sets(auth: ConsoleGuard) -> list[dict[str, Any]]:
    with session_scope(auth.settings) as session:
        return [
            testset.summary(row)
            for row in testset.all_sets(session, target=auth.target_key)
        ]


@router.get("/console/test-sets/{set_id}")
def console_get_test_set(set_id: str, auth: ConsoleGuard) -> dict[str, Any]:
    with session_scope(auth.settings) as session:
        row = _set_or_404(session, set_id, auth.target_key)
        items = testset.items_of(session, set_id)
        return {
            **testset.summary(row),
            "items": [testset.item_view(item, texts=True) for item in items],
        }


@router.get("/console/test-sets/{set_id}/export")
def console_export_test_set(set_id: str, auth: ConsoleGuard) -> dict[str, Any]:
    with session_scope(auth.settings) as session:
        row = _set_or_404(session, set_id, auth.target_key)
        return testset.export_set(session, row)


@router.post(
    "/console/test-sets",
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "The name and version exist"}},
)
def console_create_test_set(body: TestSetRequest, auth: ConsoleGuard) -> dict[str, Any]:
    """A set from this target's questions."""
    with session_scope(auth.settings) as session:
        return _create(session, body, auth.target_key)


@router.delete(
    "/console/test-sets/{set_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={409: {"description": "Something refers to the set"}},
)
def console_delete_test_set(set_id: str, auth: ConsoleGuard) -> None:
    with session_scope(auth.settings) as session:
        _delete(session, _set_or_404(session, set_id, auth.target_key))
