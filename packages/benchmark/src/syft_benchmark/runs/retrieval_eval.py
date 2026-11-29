"""The ``retrieval_eval`` stage: the endpoint's search measured inside a run.

The screening calls the stage on every question that passed the text checks,
before the archive check (``filter_stage.Screening``): a question the archive
check rejects is measured too, or the search would grade itself. Control
questions and questions without gold are not measured. No model is called.

Rows take the columns of a search comparison's (``runs/comparison.py``), the
article status comes from the same file check, and the summary is the
comparison's per-target entry: one record and one calculation for both.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from syft_benchmark.config import Settings, SpaceConfig
from syft_benchmark.db import QaPair, session_scope
from syft_benchmark.db.models import Job, RetrievalEval, RetrievalEvalResult
from syft_benchmark.generation import gold as gold_meta
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.report import job_params
from syft_benchmark.retrieval import comparison as scoring
from syft_benchmark.retrieval.metrics import METRICS_VERSION, Status
from syft_benchmark.runs import comparison, endpoint, space_profile

DEPTH = scoring.DEPTH
# Every search reaches the depth; the run's own threshold is applied to the
# stored scores in the summary (``thresholds``).
THRESHOLD = 0.0

SUMMARY_ONLY = "the endpoint is summary-only: its replies carry no references"

# The k of the run's compact block.
BLOCK_K = 5


def measurable(row: QaPair) -> dict[str, Any] | None:
    """The question's gold when the stage measures it; None — it does not."""
    spec = GENERATORS.get(row.generator)
    if spec is not None and spec.is_control:
        return None
    found = (row.meta or {}).get(gold_meta.META)
    if not isinstance(found, dict) or found.get("control"):
        return None
    return found if scoring.gold_articles(found) else None


def _now() -> datetime:
    return datetime.now(UTC)


def run_settings(conf: Settings) -> dict[str, Any]:
    return {
        "similarity_threshold": conf.similarity_threshold,
        "retrieval_top_k": conf.retrieval_top_k,
        "context_docs": conf.context_docs,
        "endpoint_concurrency": conf.endpoint_concurrency,
    }


class Evaluator:
    """One pass's measurement; called from many screening threads.

    The eval row is written on the first measured question, so a pass that
    measures nothing leaves no point in the endpoint's history.
    """

    def __init__(
        self, space: SpaceConfig, conf: Settings, *, job_id: str | None = None
    ) -> None:
        self.space = space
        self.conf = conf
        self.job_id = job_id or None
        self.id = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._started = False
        self._off = False
        self._seen: set[str] = set()
        self._next = 0
        self._checked: dict[str, dict[str, Any]] = {}
        self._file_check_error = ""
        self._search = comparison.searcher(DEPTH, THRESHOLD)

    def __call__(self, row: QaPair) -> None:
        found = measurable(row)
        if found is None:
            return
        with self._lock:
            if row.id in self._seen:
                return
            self._seen.add(row.id)
            position = self._next
            self._next += 1
        try:
            self._start()
            if self._off:
                return
            columns = self._measure(row, found)
            with session_scope(self.conf) as session:
                session.add(
                    RetrievalEvalResult(
                        eval_id=self.id,
                        position=position,
                        qa_id=row.id,
                        kind=row.generator,
                        control=False,
                        **columns,
                    )
                )
        except Exception:  # noqa: BLE001 - a measurement never fails the screening
            logger.exception(f"{self.space.key}/{row.id}: retrieval_eval failed")

    def _measure(self, row: QaPair, found: Mapping[str, Any]) -> dict[str, Any]:
        status = self._status(found)
        if status is not Status.MEASURED:
            return comparison.unsearched_columns(status, found)
        try:
            reply = self._search(self.space, row.question)
        except Exception as exc:  # noqa: BLE001 - one search, not the stage
            reply = endpoint.SearchReply([], 0.0, f"{type(exc).__name__}: {exc}")
        return comparison.search_columns(row.id, row.generator, found, reply, DEPTH)

    def _status(self, found: Mapping[str, Any]) -> Status:
        """The article status by the endpoint's file check; measured when the
        check is not available."""
        names = [name for name, _ in scoring.gold_articles(found)]
        with self._lock:
            unchecked = [name for name in names if name not in self._checked]
            failed = bool(self._file_check_error)
        if unchecked and not failed:
            try:
                checked = space_profile.check_files(self.space, unchecked)
            except space_profile.SpaceProfileError as exc:
                with self._lock:
                    self._file_check_error = self._file_check_error or str(exc)
            else:
                with self._lock:
                    for name in unchecked:
                        self._checked[name] = checked.get(name) or {"present": False}
        with self._lock:
            if self._file_check_error:
                return Status.MEASURED
            return comparison.item_status(dict(found), self._checked)

    def _profile(self) -> tuple[dict[str, Any] | None, str]:
        """The job's snapshot of the profile when it has one, else the Space's."""
        if self.job_id:
            with session_scope(self.conf) as session:
                job = session.get(Job, self.job_id)
                params = dict(job.params or {}) if job is not None else {}
            if job_params.SEARCH_PROFILE in params:
                return params[job_params.SEARCH_PROFILE], ""
        try:
            return space_profile.search_profile(self.space), ""
        except space_profile.SpaceProfileError as exc:
            return None, str(exc)

    def _start(self) -> None:
        with self._start_lock:
            if not self._started:
                self._open()
                self._started = True

    def _open(self) -> None:
        profile, profile_error = self._profile()
        mode = endpoint.endpoint_mode(self.space)
        self._off = mode == "summary"
        info = scoring.TargetInfo(target=self.space.key, profile=profile)
        with session_scope(self.conf) as session:
            session.add(
                RetrievalEval(
                    id=self.id,
                    target=self.space.key,
                    job_id=self.job_id,
                    endpoint=self.space.endpoint,
                    depth=DEPTH,
                    metrics_version=METRICS_VERSION,
                    profile=profile,
                    profile_fingerprint=(profile or {}).get("fingerprint"),
                    settings_fingerprint=(profile or {}).get("settings_fingerprint"),
                    corpus_fingerprint=info.corpus_fingerprint,
                    profile_error=profile_error,
                    endpoint_mode=mode,
                    settings=run_settings(self.conf),
                    error=SUMMARY_ONLY if self._off else "",
                )
            )

    def finish(self) -> dict[str, Any] | None:
        """Store the summary; the run's compact block, None when nothing was
        measured."""
        if not self._started:
            return None
        with session_scope(self.conf) as session:
            row = session.get(RetrievalEval, self.id)
            if row is None:
                return None
            row.file_check_error = self._file_check_error
            row.summary = summary_of(session, row)
            row.finished_at = _now()
            session.flush()
            return block(row, row.summary)


def rows_of(session: Session, eval_id: str) -> list[RetrievalEvalResult]:
    return list(
        session.scalars(
            select(RetrievalEvalResult)
            .where(RetrievalEvalResult.eval_id == eval_id)
            .order_by(RetrievalEvalResult.position)
        )
    )


def summary_of(session: Session, row: RetrievalEval) -> dict[str, Any]:
    """The figures of one eval from its stored rows: the search comparison's
    per-target entry (``retrieval.comparison.summarize_comparison``)."""
    rows = rows_of(session, row.id)
    whole = scoring.summarize_comparison(
        [
            scoring.TargetInfo(
                target=row.target,
                error=row.error,
                profile=row.profile,
                profile_fingerprint=row.profile_fingerprint,
                settings_fingerprint=row.settings_fingerprint,
                profile_error=row.profile_error,
                endpoint_mode=row.endpoint_mode,
                settings=row.settings,
            )
        ],
        {row.target: rows},
        items=len(rows),
        depth=row.depth,
    )
    entry = whole["targets"][0]
    return {
        "version": whole["version"],
        "depth": whole["depth"],
        "ks": whole["ks"],
        **{
            key: entry[key]
            for key in (
                "statuses",
                "latency_ms",
                "context_docs",
                "found",
                "shown",
                "thresholds",
            )
        },
    }


def _interval(found: Any) -> list[float] | None:
    if not isinstance(found, dict):
        return None
    return [found["low"], found["high"]]


def _view(figures: Mapping[str, Any], k: int) -> dict[str, Any]:
    ci = figures.get("ci") or {}
    return {
        "questions": figures.get("measured", 0),
        "recall": (figures.get("recall") or {}).get(str(k)),
        "recall_ci": _interval(ci.get(f"recall@{k}")),
        "mrr": figures.get("mrr"),
        "mrr_ci": _interval(ci.get("mrr")),
    }


def block(row: RetrievalEval, summary: Mapping[str, Any]) -> dict[str, Any]:
    """The compact figures of one eval: Recall@5 and MRR by article and by
    answer with their intervals, what was measured or left out, and the
    fingerprints that say what the figures are comparable with."""
    statuses = summary.get("statuses") or {}
    found = summary.get("found") or {}
    return {
        "eval_id": row.id,
        "job_id": row.job_id,
        "measured_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "metrics_version": summary.get("version", row.metrics_version),
        "depth": summary.get("depth", row.depth),
        "k": BLOCK_K,
        "questions": sum(
            n for status, n in statuses.items() if status not in ("control", "not_run")
        ),
        "measured": statuses.get(Status.MEASURED.value, 0),
        "search_errors": statuses.get(Status.SEARCH_ERROR.value, 0),
        "excluded": {
            Status.ARTICLE_MISSING.value: statuses.get(Status.ARTICLE_MISSING.value, 0),
            Status.ARTICLE_CHANGED.value: statuses.get(Status.ARTICLE_CHANGED.value, 0),
        },
        "by_article": _view(found.get("by_article") or {}, BLOCK_K),
        "by_answer": _view(found.get("by_answer") or {}, BLOCK_K),
        "latency_ms": summary.get("latency_ms"),
        "profile_fingerprint": row.profile_fingerprint,
        "settings_fingerprint": row.settings_fingerprint,
        "corpus_fingerprint": row.corpus_fingerprint,
        "profile_error": row.profile_error,
        "files_checked": not row.file_check_error,
        "error": row.error,
    }


def line(figures: Mapping[str, Any]) -> str:
    """The block in one line, for a job's notes and the CLI."""

    def share(value: float | None) -> str:
        return "-" if value is None else f"{value:.2f}"

    article = figures["by_article"]
    answer = figures["by_answer"]
    text = (
        f"retrieval: {figures['measured']} measured, Recall@{figures['k']} "
        f"by article {share(article['recall'])}, by answer {share(answer['recall'])}"
    )
    if figures["search_errors"]:
        text += f", {figures['search_errors']} search errors"
    if figures["error"]:
        text += f" ({figures['error']})"
    return text
