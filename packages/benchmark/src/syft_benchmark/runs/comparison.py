"""Running a search comparison: per target the profile, the file check, the
searches, and the rows they leave.

Targets are measured one after another, so one target's load never shows in
another's latency; the questions of one target go with the target's
``endpoint_concurrency`` in flight. No model and no judge is called.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from syft_benchmark.config import Settings, SpaceConfig
from syft_benchmark.db.models import (
    SearchComparison,
    SearchComparisonResult,
    SearchComparisonTarget,
    TestSet,
    TestSetItem,
)
from syft_benchmark.db.session import session_scope
from syft_benchmark.retrieval import comparison as scoring
from syft_benchmark.retrieval.metrics import Status
from syft_benchmark.runs import endpoint, space_profile

# Rows are written in batches of this many: a crash loses at most one batch.
WRITE_BATCH = 25


class Observer(Protocol):
    """Progress and stopping, as the job sees them."""

    def target_started(self, index: int, key: str, questions: int) -> None: ...

    def question_done(self, key: str, done: int, total: int) -> None: ...

    def target_done(self, index: int, key: str) -> None: ...

    def stop_requested(self) -> bool: ...


class _Silent:
    def target_started(self, index: int, key: str, questions: int) -> None:
        pass

    def question_done(self, key: str, done: int, total: int) -> None:
        pass

    def target_done(self, index: int, key: str) -> None:
        pass

    def stop_requested(self) -> bool:
        return False


@dataclass(frozen=True)
class Endpoint:
    """One target as resolved at the start; ``space`` None — it is gone."""

    key: str
    settings: Settings | None = None
    space: SpaceConfig | None = None


@dataclass
class Outcome:
    """How the run went: what the job's state and error are made of."""

    search_errors: dict[str, int] = field(default_factory=dict)
    first_search_error: str = ""
    target_errors: dict[str, str] = field(default_factory=dict)
    measured: int = 0
    stopped: bool = False


def item_status(gold: dict[str, Any], checked: dict[str, dict[str, Any]]) -> Status:
    """Whether the item can be measured on this target.

    Missing when any gold article is not in the dataset, changed when one is
    there but none of its copies hashes as the gold recorded. An article
    without a fingerprint (an ``article_only`` or ``derived`` item) can only
    be missing.
    """
    articles = scoring.gold_articles(gold)
    if not articles:
        return Status.ARTICLE_MISSING
    changed = False
    for name, sha in articles:
        found = checked.get(name)
        if sha is None:
            if not found or not found.get("present"):
                return Status.ARTICLE_MISSING
            continue
        state = space_profile.article_status(found, sha)
        if state == "missing":
            return Status.ARTICLE_MISSING
        changed = changed or state == "changed"
    return Status.ARTICLE_CHANGED if changed else Status.MEASURED


def _now() -> datetime:
    return datetime.now(UTC)


def _row(
    comparison_id: str, key: str, item: TestSetItem, status: str, **values: Any
) -> SearchComparisonResult:
    return SearchComparisonResult(
        comparison_id=comparison_id,
        target=key,
        position=item.position,
        qa_id=item.qa_id,
        kind=item.kind,
        control=item.control,
        status=status,
        error=values.pop("error", ""),
        article_ranks=values.pop("article_ranks", []),
        answer_ranks=values.pop("answer_ranks", None),
        first_article=values.pop("first_article", None),
        first_answer=values.pop("first_answer", None),
        latency_ms=values.pop("latency_ms", None),
        results=values.pop("results", []),
    )


def _write(rows: Sequence[SearchComparisonResult], settings: Settings) -> None:
    if not rows:
        return
    with session_scope(settings) as session:
        session.add_all(rows)


def _target_row(
    session: Session, comparison_id: str, key: str
) -> SearchComparisonTarget | None:
    return session.scalar(
        select(SearchComparisonTarget).where(
            SearchComparisonTarget.comparison_id == comparison_id,
            SearchComparisonTarget.target == key,
        )
    )


def _snapshot(comparison_id: str, target: Endpoint, base: Settings) -> str:
    """Record the target's profile and settings; the endpoint mode."""
    assert target.space is not None and target.settings is not None
    conf = target.settings
    try:
        profile: dict[str, Any] | None = space_profile.search_profile(target.space)
        profile_error = ""
    except space_profile.SpaceProfileError as exc:
        profile, profile_error = None, str(exc)
    mode = endpoint.endpoint_mode(target.space)
    with session_scope(base) as session:
        row = _target_row(session, comparison_id, target.key)
        if row is not None:
            row.started_at = _now()
            row.profile = profile
            row.profile_fingerprint = (profile or {}).get("fingerprint")
            row.settings_fingerprint = (profile or {}).get("settings_fingerprint")
            row.profile_error = profile_error
            row.endpoint_mode = mode
            row.settings = {
                "similarity_threshold": conf.similarity_threshold,
                "retrieval_top_k": conf.retrieval_top_k,
                "context_docs": conf.context_docs,
                "endpoint_concurrency": conf.endpoint_concurrency,
            }
    return mode


def _close_target(
    comparison_id: str, key: str, base: Settings, error: str = ""
) -> None:
    with session_scope(base) as session:
        row = _target_row(session, comparison_id, key)
        if row is not None:
            row.error = error
            row.finished_at = _now()


SearchFn = Callable[[SpaceConfig, str], endpoint.SearchReply]


def searcher(depth: int, threshold: float) -> SearchFn:
    def search(space: SpaceConfig, query: str) -> endpoint.SearchReply:
        return endpoint.search_endpoint(
            space, query, limit=depth, similarity_threshold=threshold
        )

    return search


def unsearched_columns(status: Status, gold: Mapping[str, Any]) -> dict[str, Any]:
    """The columns of a row whose question was not searched."""
    return {
        "status": status.value,
        "answer_ranks": [] if scoring.gold_of(gold).passages else None,
    }


def search_columns(
    question_id: str,
    kind: str,
    gold: Mapping[str, Any],
    reply: endpoint.SearchReply,
    depth: int,
) -> dict[str, Any]:
    """The status and the columns one search leaves on a result row; a failed
    search is ``search_error`` with its text, never a miss."""
    latency = round(reply.latency * 1000, 1)
    if reply.error:
        return {
            **unsearched_columns(Status.SEARCH_ERROR, gold),
            "error": reply.error,
            "latency_ms": latency,
        }
    documents = reply.documents[:depth]
    ranks = scoring.rank_search(
        question_id, kind, scoring.gold_of(gold), documents, depth
    )
    return {
        "status": Status.MEASURED.value,
        "latency_ms": latency,
        "results": [scoring.stored_result(doc) for doc in documents],
        **scoring.stored_ranks(ranks),
    }


def _measured_row(
    comparison_id: str,
    key: str,
    item: TestSetItem,
    reply: endpoint.SearchReply,
    depth: int,
) -> SearchComparisonResult:
    return _row(
        comparison_id,
        key,
        item,
        **search_columns(str(item.position), item.kind, item.gold, reply, depth),
    )


def measure_target(
    comparison_id: str,
    index: int,
    target: Endpoint,
    items: Sequence[TestSetItem],
    *,
    depth: int,
    threshold: float,
    base: Settings,
    observer: Observer,
    outcome: Outcome,
) -> None:
    """Measure the test set on one target and record its rows."""
    key = target.key
    if target.space is None or target.settings is None:
        outcome.target_errors[key] = "target_gone"
        _close_target(comparison_id, key, base, "target_gone")
        return
    mode = _snapshot(comparison_id, target, base)
    if mode == "summary":
        error = "the endpoint is summary-only: its replies carry no references"
        outcome.target_errors[key] = error
        _close_target(comparison_id, key, base, error)
        return

    asked = [item for item in items if not item.control]
    files = sorted(
        {name for item in asked for name, _ in scoring.gold_articles(item.gold)}
    )
    try:
        checked = space_profile.check_files(target.space, files) if files else {}
    except space_profile.SpaceProfileError as exc:
        error = f"the file check failed: {exc}"
        outcome.target_errors[key] = error
        _close_target(comparison_id, key, base, error)
        return

    upfront: list[SearchComparisonResult] = []
    to_search: list[TestSetItem] = []
    for item in items:
        if item.control:
            upfront.append(_row(comparison_id, key, item, scoring.CONTROL))
            continue
        status = item_status(item.gold, checked)
        if status is Status.MEASURED:
            to_search.append(item)
        else:
            upfront.append(
                _row(comparison_id, key, item, **unsearched_columns(status, item.gold))
            )
    _write(upfront, base)

    observer.target_started(index, key, len(to_search))
    search = searcher(depth, threshold)
    space = target.space
    workers = max(1, target.settings.endpoint_concurrency)
    pending: list[SearchComparisonResult] = []
    done = 0
    queue = iter(to_search)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="compare") as pool:
        running: dict[Future[endpoint.SearchReply], TestSetItem] = {}

        def fill() -> None:
            while len(running) < workers and not outcome.stopped:
                if observer.stop_requested():
                    outcome.stopped = True
                    return
                item = next(queue, None)
                if item is None:
                    return
                running[pool.submit(search, space, item.question)] = item

        fill()
        while running:
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                item = running.pop(future)
                try:
                    reply = future.result()
                except Exception as exc:  # noqa: BLE001 - one search, not the run
                    logger.exception(f"{key}: a search raised")
                    reply = endpoint.SearchReply(
                        [], 0.0, f"{type(exc).__name__}: {exc}"
                    )
                row = _measured_row(comparison_id, key, item, reply, depth)
                if row.status == Status.SEARCH_ERROR.value:
                    outcome.search_errors[key] = outcome.search_errors.get(key, 0) + 1
                    outcome.first_search_error = outcome.first_search_error or (
                        f"{key}: {row.error}"
                    )
                else:
                    outcome.measured += 1
                pending.append(row)
                done += 1
                observer.question_done(key, done, len(to_search))
            if len(pending) >= WRITE_BATCH:
                _write(pending, base)
                pending = []
            fill()
    _write(pending, base)
    _close_target(comparison_id, key, base)


def run(
    comparison_id: str,
    targets: Sequence[Endpoint],
    base: Settings,
    observer: Observer | None = None,
) -> Outcome:
    """Measure every target in order and store the summary.

    Stopping is between questions: the searches in flight finish and are
    recorded, the rest of the set is not asked, and the targets after the
    current one are not measured.
    """
    watch = observer or _Silent()
    outcome = Outcome()
    with session_scope(base) as session:
        row = session.get(SearchComparison, comparison_id)
        if row is None:
            raise LookupError(f"no search comparison {comparison_id}")
        depth = row.depth
        threshold = float((row.query or {}).get("similarity_threshold", 0.0))
        items = list(
            session.scalars(
                select(TestSetItem)
                .where(TestSetItem.test_set_id == row.test_set_id)
                .order_by(TestSetItem.position)
            )
        )
        session.expunge_all()
    for index, target in enumerate(targets):
        if outcome.stopped or watch.stop_requested():
            outcome.stopped = True
            break
        try:
            measure_target(
                comparison_id,
                index,
                target,
                items,
                depth=depth,
                threshold=threshold,
                base=base,
                observer=watch,
                outcome=outcome,
            )
        except Exception as exc:  # noqa: BLE001 - one target, not the comparison
            logger.exception(f"comparison {comparison_id}: {target.key} failed")
            error = f"{type(exc).__name__}: {exc}"
            outcome.target_errors[target.key] = error
            _close_target(comparison_id, target.key, base, error)
        watch.target_done(index, target.key)
    with session_scope(base) as session:
        row = session.get(SearchComparison, comparison_id)
        if row is not None:
            row.summary = summary_of(session, row)
            row.finished_at = _now()
    return outcome


def summary_of(session: Session, row: SearchComparison) -> dict[str, Any]:
    """The comparison's figures from its stored rows."""
    targets = list(
        session.scalars(
            select(SearchComparisonTarget)
            .where(SearchComparisonTarget.comparison_id == row.id)
            .order_by(SearchComparisonTarget.position)
        )
    )
    rows: dict[str, list[SearchComparisonResult]] = {t.target: [] for t in targets}
    for result in session.scalars(
        select(SearchComparisonResult)
        .where(SearchComparisonResult.comparison_id == row.id)
        .order_by(SearchComparisonResult.target, SearchComparisonResult.position)
    ):
        rows.setdefault(result.target, []).append(result)
    test_set = session.get(TestSet, row.test_set_id)
    return scoring.summarize_comparison(
        [
            scoring.TargetInfo(
                target=t.target,
                title=t.title,
                error=t.error,
                profile=t.profile,
                profile_fingerprint=t.profile_fingerprint,
                settings_fingerprint=t.settings_fingerprint,
                profile_error=t.profile_error,
                endpoint_mode=t.endpoint_mode,
                settings=t.settings,
            )
            for t in targets
        ],
        rows,
        items=test_set.item_count if test_set is not None else 0,
        depth=row.depth,
    )
