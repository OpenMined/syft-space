"""Jobs: the queue, the worker, progress, cost and stopping.

A route puts a job in the queue and answers at once; the worker runs it in a
thread of its own once its lane is free, and the job writes progress into the
row the owner watches. Stopping is a request, not a kill: a run finishes the
current question and exits, and what it measured stays in the database.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from syft_benchmark.config import JobKind, JobPhase, JobState, Settings, SpaceConfig
from syft_benchmark.control import combined, comparisons, reask
from syft_benchmark.control.check import embedding_model, resolve_documents
from syft_benchmark.control.compose import merge, settings_for
from syft_benchmark.control.schemas import (
    FilterRequest,
    JudgeRequest,
    ReaskRequest,
    RunRequest,
)
from syft_benchmark.db import store
from syft_benchmark.db.models import (
    Job,
    QaPair,
    Result,
    Run,
    RunAggregate,
    Target,
    WriterCall,
)
from syft_benchmark.db.run_cache import invalidate_run
from syft_benchmark.db.session import session_scope
from syft_benchmark.generation import decisions, filter_and_rotate
from syft_benchmark.generation.rotation import pin_window
from syft_benchmark.llm.cost import CostMeter, cost_meter, meter_for, openrouter_spend
from syft_benchmark.report import job_params, run_view
from syft_benchmark.retrieval import archive_search
from syft_benchmark.runs import comparison as comparison_runner
from syft_benchmark.runs import endpoint_retriever, judge_pending, space_profile
from syft_benchmark.runs.parallel import OWNER_STOP, Progress
from syft_benchmark.runs.timing import CallClock, JobClock, PassTime
from syft_benchmark.scheduler import Measured, PassProblem, measure
from syft_benchmark.scheduler import reask as reask_passes

# How often the worker thread looks into the queue. A second is the delay
# between pressing the button and the work starting; a measurement runs for
# hours, seconds are no loss here, and polling the database in a tight loop
# would cost more than any gain.
POLL_SECONDS = 1.0

# A job checks in to the database no more often than once per this many
# seconds. A question takes seconds, and writing the row for each would mean
# hundreds of pointless transactions for the sake of a bar whose motion the eye
# cannot make out anyway.
BEAT_SECONDS = 2.0

# Our own reasons for a job not finishing — as codes. The job's row is read by
# someone else's UI, in their reader's language. Anything that came from a
# failed call passes through as is: the text of someone else's exception cannot
# be enumerated, and hiding it is worse than showing it untranslated.
TARGET_GONE = "target_gone"
SERVICE_RESTARTED = "service_restarted"
NOTHING_GRADED = "nothing_graded"
NOTHING_SCREENED = "nothing_screened"
NO_QUESTIONS = "no_questions"
NOTHING_GENERATED = "nothing_generated"
OVER_BUDGET = job_params.OVER_BUDGET
DOCUMENTS_NOT_FOUND = "documents_not_found"
REASK_REFUSED = "reask_refused"
SEARCH_ERRORS = "search_errors"
TARGET_FAILED = "target_failed"
COMPARISON_GONE = "comparison_gone"

# How many recent jobs a target's history shows: enough to see that yesterday's
# measurement failed.
JOBS_PER_TARGET = 20

# The job's evaluation plan in its params (report API, "Progress plan").
PROGRESS_PLAN = "progress_plan"

# How much of a failed call goes into the job's row beside the code. A
# provider's refusal says why in its first line; what follows is the request
# echoed back, and the row is read in a UI, not in a log.
SAMPLE_CHARS = 300


def _with_sample(code: str, sample: str) -> str:
    """A reason code and, when there is one, the failed call that explains it.

    A code alone cannot say which failure it was: a spent key, a model name
    with quotes still round it, a network that dropped and a node that is down
    all end a run with zero verdicts. Guessing at the cause in the wording
    would be worse than the code — the guess reads as a finding. So the code
    stays exactly as narrow as it is, and the text that distinguishes the
    causes travels beside it.

    The reasons are joined with semicolons and split apart again by whoever
    renders them, so a semicolon inside the sample would tear one reason into
    lines that mean nothing on their own.
    """
    text = " ".join(sample.split()).replace(";", ",")[:SAMPLE_CHARS]
    return f"{code}: {text}" if text else code


class Reporter:
    """A progress observer that writes into the job's row.

    It also carries cancellation into the measurement: the flag is read from the
    same row that progress is written to, and costs no separate trip to the
    database.
    """

    def __init__(self, job_id: str, settings: Settings) -> None:
        self.job_id = job_id
        # The installation's settings: the base every write here goes through.
        self.settings = settings
        self.passes = 0
        self.total = 0
        self.current = ""
        self.cancelled = False
        # The USD spent when the cap stopped the job; None — it did not.
        self.over_budget: float | None = None
        # The job's cap (``max_job_usd``); the node's value is set once the
        # job's layers are known. Zero — no cap.
        self.max_usd: float = settings.max_job_usd
        self.arm = ""
        self.block = ""
        self.model = ""
        self.step_done = 0
        self.step_total = 0
        self._beat = 0.0
        # Questions done / planned per pass; the passes run at the same time,
        # and the job row shows their sum.
        self._steps: dict[str, tuple[int, int]] = {}
        # Questions per pass from the plan; None — no plan, the total is the
        # sum of what the passes have reported (a judge job).
        self._per_pass: int | None = None
        self._finished: set[str] = set()
        # Where the time went, kept with the job when it ends.
        self.clock = JobClock()
        self.pass_times: list[PassTime] = []
        self.calls: CallClock | None = None
        self.concurrency: dict[str, int] | None = None

    # --- what the measurement calls ----------------------------------------
    def planned(self, passes: int) -> None:
        self.total = passes
        self._write(force=True)

    def phase(self, phase: JobPhase, message: str = "") -> None:
        self.clock.enter(phase.value)
        self._write(phase=phase, message=message, force=True)

    def plan(self, plan: dict[str, Any]) -> None:
        """Fix the step total for the whole evaluation and keep the plan."""
        self._per_pass = int(plan["questions"])
        self.step_total = int(plan["steps"])
        with session_scope(self.settings) as session:
            job = session.get(Job, self.job_id)
            if job is not None:
                job.params = {**(job.params or {}), PROGRESS_PLAN: plan}
        self._write(force=True)

    def pass_started(self, index: int, arm: str, block: str, model: str) -> None:
        # The pass that started last; the step counts span every pass.
        self.arm, self.block, self.model = arm, block, model
        self._write(force=True)

    def pass_done(self, index: int, label: str) -> None:
        # Passes end in any order: this counts them.
        self.passes += 1
        self.current = ""
        # Ended early or not, the pass is all its share of the plan now.
        self._finished.add(label)
        self._sum_steps()
        self._write(force=True)

    @property
    def per_pass(self) -> int | None:
        """Questions each pass is to ask, from the plan; None — no plan."""
        return self._per_pass

    def watcher(self, label: str) -> Callable[[Progress], None]:
        def tick(progress: Progress) -> None:
            self._steps[label] = (progress.done, progress.total)
            self._sum_steps()
            self._write()
            if self.cancelled:
                progress.stop(OWNER_STOP)

        return tick

    def _sum_steps(self) -> None:
        """step_done/step_total over every pass; with a plan, never backwards."""
        if self._per_pass is None:
            self.step_done = sum(done for done, _ in self._steps.values())
            self.step_total = sum(total for _, total in self._steps.values())
            return
        share = self._per_pass
        # A pass asks fewer than planned when it resumes: those count as done.
        counted = sum(
            min(share, done + max(0, share - total))
            for label, (done, total) in self._steps.items()
            if label not in self._finished
        )
        counted += share * len(self._finished)
        self.step_done = max(self.step_done, min(self.step_total, counted))

    def timing(self) -> dict[str, Any]:
        """The job's ``timing`` (report API, "Timing")."""
        return self.clock.payload(
            passes=self.pass_times,
            calls=self.calls.stats() if self.calls is not None else [],
            concurrency=self.concurrency,
        )

    def stop_requested(self) -> bool:
        """Whether the owner has asked for this measurement to stop.

        Asked of the database rather than remembered, because the phases differ
        in how much they report: generation writes no progress at all, so a
        flag that only ever arrived on the back of a write would never reach
        it. Once true it stays true, so the query is made at most once per
        answer.
        """
        if not self.cancelled:
            self._read_cancelled()
        if not self.cancelled:
            self._check_budget()
        return self.cancelled

    def budget_problem(self) -> list[str]:
        """The job's error line when the cap stopped it."""
        if self.over_budget is None:
            return []
        spent = f"${self.over_budget:.2f} spent, the cap is ${self.max_usd:g}"
        return [f"{OVER_BUDGET}: {spent}"]

    def _check_budget(self) -> None:
        if self.max_usd <= 0:
            return
        meter = meter_for(self.job_id)
        if meter is not None and meter.total_usd >= self.max_usd:
            self.over_budget = meter.total_usd
            self.cancelled = True
            logger.warning(f"job {self.job_id}: stopped at ${meter.total_usd:.2f}")

    # --- writing -----------------------------------------------------------
    def _write(
        self,
        *,
        phase: JobPhase | None = None,
        message: str | None = None,
        force: bool = False,
    ) -> None:
        """Record progress, and pick up a cancellation while we are here.

        The write is throttled, the read is not. Holding back an UPDATE nobody
        is waiting for, between two frames of a progress bar, costs nothing;
        holding back the cancellation flag costs questions asked and paid for
        after the owner pressed stop. Reading a row by its primary key is the
        cheap half of a trip this run makes anyway.
        """
        now = time.monotonic()
        writing = force or now - self._beat >= BEAT_SECONDS
        if writing:
            self._beat = now
        with session_scope(self.settings) as session:
            if writing:
                values: dict[str, object] = {
                    "done": self.passes,
                    "total": self.total,
                    "message": message if message is not None else self.current,
                    "arm": self.arm,
                    "block": self.block,
                    "model": self.model,
                    "step_done": self.step_done,
                    "step_total": self.step_total,
                }
                if phase is not None:
                    values["phase"] = phase.value
                session.execute(
                    update(Job).where(Job.id == self.job_id).values(**values)
                )
            row = session.get(Job, self.job_id)
            if row is not None and row.cancel_requested:
                self.cancelled = True
        if not self.cancelled:
            self._check_budget()

    def _read_cancelled(self) -> None:
        """Pick up the flag without writing anything."""
        with session_scope(self.settings) as session:
            row = session.get(Job, self.job_id)
            if row is not None and row.cancel_requested:
                self.cancelled = True


class ActiveJobClash(Exception):
    """A launch the target's active jobs leave no room for."""

    def __init__(self, job_id: str, detail: str) -> None:
        super().__init__(detail)
        self.job_id = job_id
        self.detail = detail


def enqueue(
    session: Session,
    target: Target,
    request: RunRequest | FilterRequest | JudgeRequest | ReaskRequest,
    *,
    kind: JobKind = JobKind.PIPELINE,
    trigger: str = "manual",
    params: dict[str, Any] | None = None,
) -> Job:
    """Put a job in the queue.

    One active job per target and lane: re-asks have a lane of their own,
    beside every other kind. In the other lane a second job is not created —
    the one already standing there is returned, whatever kind it is, since a
    filter or a judge pass reads and writes the same rows a measurement
    would. ``params`` replaces the request's dump as the job's params.

    Raises:
        ActiveJobClash: a re-ask, or a launch with ``documents``, while its
            lane is taken: its questions or documents would not be the ones
            the active job measures
    """
    # Locks the target row for the rest of this transaction, so two concurrent
    # launches for the same target serialize on the check below instead of
    # both seeing "no active job" and both inserting one.
    session.execute(
        select(Target.key).where(Target.key == target.key).with_for_update()
    )
    reasking = kind is JobKind.REASK
    lane = Job.kind == JobKind.REASK.value
    active = session.scalars(
        select(Job)
        .where(Job.target == target.key, lane if reasking else ~lane)
        .where(Job.state.in_(job_params.ACTIVE_STATES))
        .order_by(Job.created_at, Job.id)
    ).first()
    if active is not None:
        if reasking:
            raise ActiveJobClash(active.id, f"re-ask {active.id} is queued or running")
        if isinstance(request, RunRequest) and request.documents:
            raise ActiveJobClash(
                active.id,
                f"job {active.id} is queued or running; "
                f"a launch with documents waits until it finishes",
            )
        return active

    job = Job(
        id=uuid.uuid4().hex,
        target=target.key,
        state=JobState.QUEUED.value,
        phase=JobPhase.PENDING.value,
        kind=kind.value,
        trigger=trigger,
        params=params
        if params is not None
        else request.model_dump(mode="json", exclude_none=True),
    )
    session.add(job)
    session.flush()
    return job


def recent_jobs(session: Session, target_key: str) -> list[Job]:
    """The target's newest jobs, newest first, at most ``JOBS_PER_TARGET``;
    combined runs are not jobs that ran."""
    return list(
        session.scalars(
            select(Job)
            .where(Job.target == target_key, Job.kind != JobKind.COMBINED.value)
            .order_by(Job.created_at.desc())
            .limit(JOBS_PER_TARGET)
        )
    )


def cancel(session: Session, job_id: str) -> bool:
    """Ask a job to stop.

    One standing in the queue is removed at once — no work has been done on it
    yet. A running one is marked and exits by itself, having finished the
    current question.
    """
    job = session.get(Job, job_id)
    if job is None or JobState(job.state).final:
        return False
    job.cancel_requested = True
    if job.state == JobState.QUEUED.value:
        job.state = JobState.CANCELLED.value
        job.finished_at = datetime.now(UTC)
    return True


def discard_run(session: Session, job: Job) -> None:
    """Delete a finished job and everything only it owns.

    Its runs, answers, verdicts and overrides, cached figures, kept writer
    calls, and its build and filter records on the questions. The questions
    themselves stay: a question once asked is never deleted. A combined run
    goes alone, its members untouched; a member leaves every combined run
    holding it (``combined.drop_member``).
    """
    combined.drop_member(session, job)
    runs = select(Run.id).where(Run.job_id == job.id)
    session.execute(sa_delete(Result).where(Result.run_id.in_(runs)))
    session.execute(sa_delete(Run).where(Run.job_id == job.id))
    session.execute(sa_delete(RunAggregate).where(RunAggregate.job_id == job.id))
    session.execute(sa_delete(WriterCall).where(WriterCall.job_id == job.id))
    session.execute(
        update(QaPair)
        .where(QaPair.space == job.target, QaPair.job_id == job.id)
        .values(job_id=None)
    )
    stamped = QaPair.meta.op("@>")(
        func.jsonb_build_object(
            decisions.SCREENING,
            func.jsonb_build_array(func.jsonb_build_object("job_id", job.id)),
        )
    )
    for pair in session.scalars(
        select(QaPair).where(QaPair.space == job.target, stamped)
    ):
        meta = dict(pair.meta or {})
        meta[decisions.SCREENING] = [
            entry
            for entry in meta.get(decisions.SCREENING) or []
            if not (isinstance(entry, dict) and entry.get("job_id") == job.id)
        ]
        pair.meta = meta
    session.delete(job)


def execute(job_id: str, settings: Settings | None = None) -> None:
    """Carry out a job: what it does from here depends on its kind.

    Exceptions are not let out: the worker thread outlives a failed job and
    takes the next one, while the reason stays in the job's row. A dead thread
    would mean the "launch" button had quietly stopped working until the
    service was restarted.

    ``settings``, when given, is the base to read the installation's row on
    top of — never the installation's row itself. The worker thread hands in
    the same object for as long as the process lives, and it is not asked
    again here: ``store.apply`` re-reads the row on every call (cheap, since
    the row is cached until the next write), which is what lets an edit made
    in the settings form just before pressing "run" reach the run it was made
    for, rather than the row as it stood when the process started.
    """
    try:
        conf = store.apply(settings if settings is not None else Settings())
        if _run_comparison(job_id, conf):
            return
        with session_scope(conf) as session:
            job = session.get(Job, job_id)
            if job is None or job.state != JobState.QUEUED.value:
                return
            target = session.get(Target, job.target)
            if target is None:
                job.state = JobState.FAILED.value
                job.phase = JobPhase.DONE.value
                job.error = TARGET_GONE
                job.finished_at = datetime.now(UTC)
                return
            kind = job.kind or JobKind.PIPELINE.value
            params = {
                k: v
                for k, v in (job.params or {}).items()
                if k not in job_params.SNAPSHOT_KEYS and k != PROGRESS_PLAN
            }
            job.state = JobState.RUNNING.value
            job.started_at = datetime.now(UTC)
            node_conf, space = settings_for(target, conf)

        reporter = Reporter(job_id, conf)
        reporter.max_usd = node_conf.max_job_usd
        reporter.concurrency = {
            "model": node_conf.concurrency,
            "endpoint": node_conf.endpoint_concurrency,
        }
        with cost_meter(job_id=job_id) as meter:
            before = _spend(node_conf)
            try:
                match kind:
                    case JobKind.FILTER:
                        _execute_filter(
                            job_id, space, node_conf, params, reporter=reporter
                        )
                    case JobKind.JUDGE:
                        _execute_judge(
                            job_id, space, node_conf, params, reporter=reporter
                        )
                    case JobKind.REASK:
                        _execute_reask(
                            job_id, space, node_conf, params, reporter=reporter
                        )
                    case _:
                        _execute_pipeline(
                            job_id, space, node_conf, params, reporter=reporter
                        )
            finally:
                _record_cost(job_id, before, _spend(node_conf), meter, conf)
                _record_timing(job_id, reporter, conf)
    except Exception as exc:  # noqa: BLE001 - the owner needs the cause, not a traceback
        logger.exception(f"job {job_id} failed")
        _finish(job_id, JobState.FAILED, error=str(exc), settings=settings)


class _ComparisonProgress:
    """A search comparison's progress in the job's row: a pass per target,
    a step per question searched."""

    def __init__(self, reporter: Reporter) -> None:
        self.reporter = reporter
        self._progress = Progress(total=0)
        self._tick: Callable[[Progress], None] = lambda _: None

    def target_started(self, index: int, key: str, questions: int) -> None:
        self.reporter.pass_started(index, "", "", key)
        self._progress = Progress(total=questions, label=key)
        self._tick = self.reporter.watcher(key)
        self._tick(self._progress)

    def question_done(self, key: str, done: int, total: int) -> None:
        self._progress.done = done
        self._tick(self._progress)

    def target_done(self, index: int, key: str) -> None:
        self.reporter.pass_done(index, key)

    def stop_requested(self) -> bool:
        return self.reporter.stop_requested()


def _run_comparison(job_id: str, conf: Settings) -> bool:
    """Carry out a queued search comparison job; False — not one."""
    with session_scope(conf) as session:
        job = session.get(Job, job_id)
        if (
            job is None
            or job.kind != JobKind.COMPARISON.value
            or job.state != JobState.QUEUED.value
        ):
            return False
        job.state = JobState.RUNNING.value
        job.started_at = datetime.now(UTC)
        row = comparisons.of_job(session, job_id)
        if row is None:
            comparison_id = ""
            targets: list[comparison_runner.Endpoint] = []
        else:
            comparison_id = row.id
            targets = comparisons.endpoints(session, row, conf)
    if not comparison_id:
        _finish(job_id, JobState.FAILED, error=COMPARISON_GONE, settings=conf)
        return True
    reporter = Reporter(job_id, conf)
    try:
        _execute_comparison(job_id, comparison_id, targets, reporter)
    finally:
        _record_timing(job_id, reporter, conf)
    return True


def _execute_comparison(
    job_id: str,
    comparison_id: str,
    targets: list[comparison_runner.Endpoint],
    reporter: Reporter,
) -> None:
    """Search the test set on every target; no model, no judge, no cost.

    Partial when a target could not be measured or a search failed; failed
    when no target could be.
    """
    conf = reporter.settings
    reporter.planned(len(targets))
    reporter.phase(JobPhase.EVALUATE)
    outcome = comparison_runner.run(
        comparison_id, targets, conf, _ComparisonProgress(reporter)
    )
    failures = [
        _with_sample(TARGET_FAILED, f"{key}: {error}")
        for key, error in outcome.target_errors.items()
    ]
    if outcome.search_errors:
        counts = ", ".join(f"{k} {n}" for k, n in outcome.search_errors.items())
        failures.append(
            _with_sample(
                SEARCH_ERRORS,
                f"{counts} (not misses); first: {outcome.first_search_error}",
            )
        )
    if targets and len(outcome.target_errors) == len(targets):
        state = JobState.FAILED
    else:
        state = _end_state(reporter, failed=bool(failures))
    _finish(
        job_id,
        state,
        error="; ".join(failures),
        message=f"{outcome.measured} searches measured on {len(targets)} targets",
        settings=conf,
    )


def _execute_pipeline(
    job_id: str,
    space: SpaceConfig,
    node_conf: Settings,
    params: dict[str, Any],
    *,
    reporter: Reporter,
) -> None:
    """The whole launch in one pass: generate, filter, evaluate.

    A lone generate and a lone evaluate are the same call to ``measure()``,
    distinguished only by which of ``RunRequest``'s booleans are set.
    """
    base_settings = reporter.settings
    request = RunRequest.model_validate(params)

    # The layers from the request itself lie on top of the ones saved on the
    # target and do not change the target: a trial run with a different
    # similarity threshold must not rewrite the setting the ordinary nightly
    # measurement will go by.
    extra = [
        x
        for x in (request.instrument, request.probe, request.document_settings)
        if x is not None
    ]
    if extra:
        node_conf = merge(node_conf, *extra)
    # None means "yes" — the ordinary shape of a launch that measures. False
    # is for a launch that only wants the question set refreshed: the runs
    # below describe an evaluation that did not happen and have no business
    # existing for this one; nor has a search profile.
    want_evaluate = request.evaluate if request.evaluate is not None else True
    # The window is fixed here, so the snapshot records the one the run uses.
    node_conf = pin_window(node_conf)
    _snapshot(
        job_id,
        {
            **job_params.judging_snapshot(node_conf),
            **job_params.dataset_snapshot(node_conf, scoped=bool(request.documents)),
            **job_params.fingerprint(node_conf),
            **(space_profile.profile_snapshot(space) if want_evaluate else {}),
            **archive_search.snapshot(node_conf, embedding_model(space, node_conf)),
        },
        base_settings,
    )

    doc_ids: frozenset[str] | None = None
    if request.documents:
        found = resolve_documents(space, node_conf, request.documents)
        missing = [path for path in request.documents if path not in found]
        _snapshot(job_id, {job_params.DOCUMENTS_MISSING: missing}, base_settings)
        if not found:
            _finish(
                job_id,
                JobState.FAILED,
                error=(
                    f"{DOCUMENTS_NOT_FOUND}: none of the "
                    f"{len(request.documents)} documents is in the index"
                ),
                settings=base_settings,
            )
            return
        doc_ids = frozenset(found.values())

    reporter.max_usd = node_conf.max_job_usd
    done = measure(
        space,
        node_conf,
        generate=request.generate,
        filter=request.filter,
        evaluate=want_evaluate,
        defer_judging=request.defer_judging,
        limit=request.limit,
        observer=reporter,
        job_id=job_id,
        doc_ids=doc_ids,
    )
    _conclude(job_id, reporter, done, evaluated=want_evaluate)


def _conclude(
    job_id: str, reporter: Reporter, done: Measured, *, evaluated: bool
) -> None:
    """Close a measuring job with what ``done`` says went wrong."""
    reporter.pass_times = done.pass_times
    reporter.calls = done.clock
    failures = reporter.budget_problem() + list(done.failures)
    # Outside `evaluated` on purpose: a launch that only refreshes the
    # question set can fail this way too.
    if done.generated_nothing:
        failures.append(_with_sample(NOTHING_GENERATED, done.generation_failure_sample))
    if evaluated:
        if done.had_nothing_to_ask:
            # The set is empty: the freshness window let no document through,
            # or generation has not reached this node yet. Without this line
            # the job would report "passed" without having asked a single
            # question.
            failures.append(NO_QUESTIONS)
        if done.measured_nothing:
            # A full pass over the set, zero verdicts — and without this line
            # the job would report "passed" after twenty seconds in which
            # nothing was measured. The failed call travels with it: the code
            # says only that nothing was graded, and the cause is in the text
            # the provider sent back.
            failures.append(_with_sample(NOTHING_GRADED, done.failure_sample))

    problems = _pass_problems(
        job_id, done.pass_problems, reporter.per_pass, reporter.settings
    )
    _finish(
        job_id,
        _end_state(reporter, failed=bool(failures or problems)),
        error="; ".join(failures),
        message="; ".join(done.notes),
        settings=reporter.settings,
    )


def _end_state(reporter: Reporter, *, failed: bool) -> JobState:
    """How a job that reached the end closes: ``CANCELLED`` when it was
    stopped, ``PARTIAL`` when it recorded a failure, else ``SUCCEEDED``."""
    if reporter.cancelled:
        return JobState.CANCELLED
    return JobState.PARTIAL if failed else JobState.SUCCEEDED


def _pass_problems(
    job_id: str,
    found: list[PassProblem],
    per_pass: int | None,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Keep the failed passes in the job's params (``job_params.PASS_PROBLEMS``),
    each with ``expected`` (questions planned) and ``recorded`` (answers this
    job wrote for the pass); empty — none failed."""
    if not found:
        return []
    with session_scope(settings) as session:
        rows = session.execute(
            select(
                Run.context_mode,
                Run.block,
                Run.model,
                func.count(func.distinct(Result.qa_id)),
            )
            .join(Result, Result.run_id == Run.id)
            .where(Run.job_id == job_id)
            .group_by(Run.context_mode, Run.block, Run.model)
        ).all()
        recorded = {(arm, block, model): n for arm, block, model, n in rows}
        problems = [
            {
                "model": p.model,
                "arm": p.arm,
                "block": p.block,
                "reason": p.reason,
                "expected": p.expected if p.expected is not None else per_pass,
                "recorded": recorded.get((p.arm, p.block, p.model), 0),
            }
            for p in found
        ]
        job = session.get(Job, job_id)
        if job is not None:
            job.params = {**(job.params or {}), job_params.PASS_PROBLEMS: problems}
    return problems


def _execute_reask(
    job_id: str,
    space: SpaceConfig,
    node_conf: Settings,
    params: dict[str, Any],
    *,
    reporter: Reporter,
) -> None:
    """Ask the questions of the job's runs again, by the runs' settings."""
    base_settings = reporter.settings
    asked = dict(params.get(job_params.REASK) or {})
    try:
        with session_scope(base_settings) as session:
            found = reask.plan(
                session, space.key, list(asked.get("jobs") or []), reask.Scope.of(asked)
            )
        conf, snapshot = reask.settings_of(node_conf, found)
    except reask.Refused as exc:
        _finish(
            job_id,
            JobState.FAILED,
            error=f"{REASK_REFUSED}: {exc.detail}",
            settings=base_settings,
        )
        return
    _snapshot(
        job_id,
        {
            **job_params.judging_snapshot(conf),
            job_params.SETTINGS_SNAPSHOT: snapshot,
            job_params.SETTINGS_HASH: found.settings_hash,
            **space_profile.profile_snapshot(space),
            **archive_search.snapshot(conf, embedding_model(space, conf)),
        },
        base_settings,
    )
    reporter.max_usd = conf.max_job_usd
    done = reask_passes(
        space,
        conf,
        found.passes,
        primary_only=found.scope.primary_only,
        observer=reporter,
        job_id=job_id,
    )
    _conclude(job_id, reporter, done, evaluated=True)


def _execute_filter(
    job_id: str,
    space: SpaceConfig,
    node_conf: Settings,
    params: dict[str, Any],
    *,
    reporter: Reporter,
) -> None:
    """Screen this target's pending pairs on their own — no fresh generate."""
    base_settings = reporter.settings
    request = FilterRequest.model_validate(params)
    _snapshot(
        job_id,
        {
            **job_params.judging_snapshot(node_conf),
            **job_params.fingerprint(node_conf),
        },
        base_settings,
    )
    reporter.phase(JobPhase.FILTER)
    outcome = filter_and_rotate(
        space,
        generator=request.generator,
        cohort=request.cohort,
        limit=request.limit,
        settings=node_conf,
        retrieve=endpoint_retriever(space, node_conf),
        should_stop=reporter.stop_requested,
        job_id=job_id,
    )
    reporter.phase(JobPhase.FILTER, outcome.line())
    summary = [f"filter: {outcome.line()}", *outcome.notes]
    if outcome.rotation is not None:
        summary.append(f"set: {outcome.rotation.line()}")
    failures = reporter.budget_problem()
    # Every check failed, so no question was decided. A few failed checks
    # beside decisions are only in the summary: the next pass retries them.
    unchecked = outcome.archive_failed + (outcome.web.failed if outcome.web else 0)
    if unchecked and not outcome.checked:
        failures.append(
            f"{NOTHING_SCREENED}: every check failed, "
            f"{unchecked} questions left pending"
        )
    _finish(
        job_id,
        _end_state(reporter, failed=bool(failures)),
        error="; ".join(failures),
        message="; ".join(summary),
        settings=base_settings,
    )


def _execute_judge(
    job_id: str,
    space: SpaceConfig,
    node_conf: Settings,
    params: dict[str, Any],
    *,
    reporter: Reporter,
) -> None:
    """Grade this target's pending verdicts on their own — no fresh evaluate."""
    base_settings = reporter.settings
    request = JudgeRequest.model_validate(params)
    _snapshot(
        job_id,
        {
            **job_params.judging_snapshot(node_conf),
            **job_params.fingerprint(node_conf),
        },
        base_settings,
    )
    reporter.phase(JobPhase.JUDGE)
    outcome = judge_pending(
        space,
        limit=request.limit,
        settings=node_conf,
        should_stop=reporter.stop_requested,
        watch=reporter.watcher(f"{space.key}/judging"),
    )
    reporter.phase(JobPhase.JUDGE, outcome.line())
    failures = reporter.budget_problem()
    if outcome.checked and outcome.failed == outcome.checked:
        # Every verdict failed: the answers stay ungraded.
        failures.append(NOTHING_GRADED)
    _finish(
        job_id,
        _end_state(reporter, failed=bool(failures)),
        error="; ".join(failures),
        message="; ".join([outcome.line(), *outcome.notes]),
        settings=base_settings,
    )


def _spend(conf: Settings) -> float | None:
    """The OpenRouter keys' spend so far; None — not OpenRouter or unreadable."""
    try:
        return openrouter_spend(conf)
    except Exception:  # noqa: BLE001 - the cost line is never worth a failed job
        logger.exception("OpenRouter spend could not be read")
        return None


def _record_cost(
    job_id: str,
    before: float | None,
    after: float | None,
    meter: CostMeter,
    settings: Settings,
) -> None:
    """Keep what the job spent in its params (``job_params.COST``).

    ``total_usd`` is the sum of ``by_role``: the calls made for the writer,
    the web check, the tested models and the judges; ``usd_calls`` is every
    priced call, untagged ones included. ``exa_usd``, only where the Exa API
    engine searched, is what its searches cost, already inside both
    (``exa_by_role`` per role); the key spend (``usd``) is OpenRouter's and
    does not hold it.
    """
    usd = (
        round(max(0.0, after - before), 6)
        if before is not None and after is not None
        else None
    )
    by_role = {role: round(usd_, 6) for role, usd_ in meter.by_role.items()}
    cost = {
        "spend_before": before,
        "spend_after": after,
        "usd": usd,
        "usd_calls": round(meter.total_usd, 6),
        "total_usd": round(sum(meter.by_role.values()), 6),
        "by_role": by_role,
    }
    # Recorded only where the Exa API engine searched.
    if meter.exa_usd > 0:
        cost["exa_usd"] = round(meter.exa_usd, 6)
        cost["exa_by_role"] = {
            role: round(v, 6) for role, v in meter.exa_by_role.items()
        }
    # The web_check role per model; recorded only where a check was priced.
    if meter.web_check_by_model:
        cost["web_check_by_model"] = {
            model: round(v, 6) for model, v in meter.web_check_by_model.items()
        }
    try:
        with session_scope(settings) as session:
            job = session.get(Job, job_id)
            if job is not None:
                job.params = {**(job.params or {}), job_params.COST: cost}
    except Exception:  # noqa: BLE001 - as above
        logger.exception(f"job {job_id}: its cost was not recorded")


def _record_timing(job_id: str, reporter: Reporter, settings: Settings) -> None:
    """Keep where the job's time went in its params (``job_params.TIMING``).

    ``total_s`` is the job's own time: finished (or now) minus started.
    """
    try:
        timing = reporter.timing()
        with session_scope(settings) as session:
            job = session.get(Job, job_id)
            if job is not None:
                if job.started_at is not None:
                    end = job.finished_at or datetime.now(UTC)
                    timing["total_s"] = round((end - job.started_at).total_seconds(), 2)
                job.params = {**(job.params or {}), job_params.TIMING: timing}
    except Exception:  # noqa: BLE001 - the timing is never worth a failed job
        logger.exception(f"job {job_id}: its timing was not recorded")


def _snapshot(job_id: str, values: dict[str, Any], settings: Settings | None) -> None:
    """Keep what the job is launched with in its params (``job_params``)."""
    with session_scope(settings) as session:
        job = session.get(Job, job_id)
        if job is not None:
            job.params = {**(job.params or {}), **values}


def _finish(
    job_id: str,
    state: JobState,
    *,
    error: str = "",
    message: str | None = None,
    settings: Settings | None = None,
) -> None:
    """Close a job.

    ``message``, when given, replaces the last progress line: on a finished
    job it carries notes that are not failures (a skipped block). None leaves
    what the last phase said.

    Failed runs do not make a job a failure: the node may have rebooted in the
    middle of one arm while the others went through and gave numbers. A failure
    is when the job did not reach the end at all; a job that reached it with
    failures recorded is ``PARTIAL`` (``_end_state``).
    """
    with session_scope(settings) as session:
        job = session.get(Job, job_id)
        if job is None:
            return
        job.state = state.value
        job.phase = JobPhase.DONE.value
        job.error = error
        if message is not None:
            job.message = message
        job.finished_at = datetime.now(UTC)
        invalidate_run(session, job_id)
    run_view.warm(job_id, settings)


def sweep(settings: Settings | None = None) -> int:
    """Close the jobs that outlived a restart of the process.

    A job that was running stopped together with the process, and there is
    nobody to continue it. A row in the "running" state after a restart is an
    eternally live measurement in the UI and a queue locked on that target
    forever.

    Returns:
        How many jobs were closed
    """
    with session_scope(settings) as session:
        stale = list(
            session.scalars(select(Job).where(Job.state == JobState.RUNNING.value))
        )
        for job in stale:
            job.state = JobState.FAILED.value
            job.phase = JobPhase.DONE.value
            job.error = SERVICE_RESTARTED
            job.finished_at = datetime.now(UTC)
        return len(stale)


def lane_of(kind: str | None) -> str:
    """The worker lane a job of ``kind`` runs in: ``reask`` or ``main``."""
    return "reask" if kind == JobKind.REASK.value else "main"


class Worker:
    """Runs the queue in two lanes, one job at a time in each: re-asks, and
    every other kind; each job in a thread of its own, oldest first.

    Threads rather than processes: a measurement spends almost all its time
    waiting on a socket. Daemons, so as not to hold the process up on
    shutdown.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Per lane, the job this process runs there and its thread.
        self._running: dict[str, tuple[str, threading.Thread]] = {}

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="benchmark-worker", daemon=True
        )
        self._thread.start()
        logger.info("the job worker thread has started")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def dispatch(self) -> list[str]:
        """Start the oldest queued job of each free lane; their ids."""
        self._running = {
            lane: entry for lane, entry in self._running.items() if entry[1].is_alive()
        }
        busy = {job_id for job_id, _ in self._running.values()}
        started: dict[str, str] = {}
        with session_scope(self.settings) as session:
            queued = session.execute(
                select(Job.id, Job.kind)
                .where(Job.state == JobState.QUEUED.value, Job.id.not_in(busy))
                .order_by(Job.created_at, Job.id)
            ).all()
        for job_id, kind in queued:
            lane = lane_of(kind)
            if lane not in self._running and lane not in started:
                started[lane] = job_id
        for lane, job_id in started.items():
            thread = threading.Thread(
                target=execute,
                args=(job_id, self.settings),
                name=f"benchmark-{lane}-{job_id[:8]}",
                daemon=True,
            )
            self._running[lane] = (job_id, thread)
            thread.start()
        return list(started.values())

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.dispatch()
            except Exception as exc:  # noqa: BLE001 - the database may have blinked
                logger.warning(f"the job queue is unavailable: {exc}")
            self._stop.wait(POLL_SECONDS)
