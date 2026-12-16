"""What a job keeps about its launch: the ``jobs.params`` snapshot, times, state.

The snapshot freezes the judging panel, the web check gate, the article window,
the effective settings and their fingerprint, the endpoint's search profile,
the cost, the build stats and the timing, so a run is reported as it was
launched, not as the settings read today.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from syft_benchmark.config import (
    SECRET_FIELDS,
    JobState,
    ManualStatusPriority,
    Settings,
)
from syft_benchmark.db.models import Job
from syft_benchmark.db.session import session_scope
from syft_benchmark.llm.roles import panel_models
from syft_benchmark.retrieval.archive_search import ARCHIVE_SEARCH

ACTIVE_STATES = (JobState.QUEUED.value, JobState.RUNNING.value)

# The error code of a job the spending cap stopped.
OVER_BUDGET = "over_budget"

# Keys of the snapshot a job carries in ``jobs.params``.
JUDGE_PANEL = "judge_panel"
JUDGE_POLICY = "judge_policy"
PRIMARY_JUDGE = "primary_judge"
# The web check gate the launch asked through.
WEB_CHECK_MODEL = "web_check_model"
WEB_CHECK_JUDGE = "web_check_judge"
# Every web check model, in the order asked (``roles.panel_models``).
WEB_CHECK_PANEL = "web_check_panel"
# What the screening was; absent — before version 2.
SCREENING_VERSION = "screening_version"
# Its value now: 2 — a panel of web check models and "contradicts the web".
SCREENING_VERSION_NOW = 2
# How control answers were graded; absent — before version 2.
GRADING_VERSION = "grading_version"
# Its value now: 2 — only an explicit rejection of a false premise is
# "corrected" (doubt is "declined"), and ``names_fact`` is recorded.
GRADING_VERSION_NOW = 2
MANUAL_PRIORITY = "manual_status_priority"
# The article window of a pipeline launch (``document_window_days``).
WINDOW_DAYS = "window_days"
# Its bounds, ISO: from the launch moment back ``window_days`` days
# (``rotation.window_bounds``).
WINDOW_FROM = "window_from"
WINDOW_TO = "window_to"
# What the job spent: {spend_before, spend_after, usd, usd_calls, total_usd,
# by_role} (report API, "Cost and time").
COST = "cost"
# The build per kind (``pipeline.KindStats.as_dict``).
GENERATION = "generation"
# How the build was sized (``pipeline.GenerationReport.plan``): articles in
# play, the per-article cap, the per-kind budget before and after it.
GENERATION_PLAN = "generation_plan"
# The articles in play with their material type (``material.record``).
ARTICLES = "articles"
# Where the job's time went (``runs.timing``; report API, "Timing").
TIMING = "timing"
# The launch's effective settings, secrets left out, and the sha256 of their
# methodology part (``settings_hash``).
SETTINGS_SNAPSHOT = "settings_snapshot"
SETTINGS_HASH = "settings_hash"
# A document-scoped launch: the paths asked for (a ``RunRequest`` field) and
# those the index did not hold.
DOCUMENTS = "documents"
DOCUMENTS_MISSING = "documents_missing"
# A re-ask: {jobs, label, questions} (``control.reask``).
REASK = "reask"
# The passes that failed, stopped early or were not asked: [{model, arm,
# block, reason, expected, recorded}] (``control.jobs``); set when the job ends.
PASS_PROBLEMS = "pass_problems"
# The endpoint's search profile from the Space at launch (index, search
# settings, corpus) and its fingerprint: runs with one fingerprint searched
# the same corpus the same way. The error instead when the Space gave none.
SEARCH_PROFILE = "search_profile"
SEARCH_PROFILE_FINGERPRINT = "search_profile_fingerprint"
SEARCH_PROFILE_ERROR = "search_profile_error"
SNAPSHOT_KEYS = frozenset(
    {
        SEARCH_PROFILE,
        SEARCH_PROFILE_FINGERPRINT,
        SEARCH_PROFILE_ERROR,
        ARCHIVE_SEARCH,
        PASS_PROBLEMS,
        JUDGE_PANEL,
        JUDGE_POLICY,
        PRIMARY_JUDGE,
        WEB_CHECK_MODEL,
        WEB_CHECK_PANEL,
        SCREENING_VERSION,
        GRADING_VERSION,
        WEB_CHECK_JUDGE,
        MANUAL_PRIORITY,
        WINDOW_DAYS,
        WINDOW_FROM,
        WINDOW_TO,
        COST,
        GENERATION,
        GENERATION_PLAN,
        ARTICLES,
        TIMING,
        SETTINGS_SNAPSHOT,
        SETTINGS_HASH,
        DOCUMENTS_MISSING,
    }
)

# Secrets and the addresses that carry them: never in the snapshot.
_SECRETS = SECRET_FIELDS | {
    "database_url",
    "control_token",
    "secret_key",
    "secret_keys_retired",
}

# Left out of the hash: how much and which material a launch takes, what it may
# spend, when and how fast it runs — not how it measures.
HASH_EXCLUDED: frozenset[str] = frozenset(
    {
        # scope and volume
        "documents",
        "limit",
        "document_window_days",
        "document_window_end",
        "excluded_url_sections",
        "excluded_material_types",
        "dataset_mode",
        "dataset_max_pairs",
        "chunks_per_run",
        "max_questions_per_article",
        "questions_per_1000_chars",
        "min_questions_per_article",
        "passages_per_document",
        "pairs_per_chunk",
        "min_chunk_chars",
        "question_set",
        "strict_question_set",
        # spending caps
        "max_job_usd",
        "top_up_max_usd",
        # schedules
        "schedule",
        "schedule_at",
        "generate_in_cycle",
        # how the run is executed and recorded
        "concurrency",
        "endpoint_concurrency",
        "llm_timeout",
        "max_consecutive_failures",
        "resume",
        "resume_window_hours",
        "reuse_answers",
        "audit_log",
        "audit_max_chars",
        "retrieval_eval",
        "llm_app_name",
        # process plumbing
        "spaces_file",
        "control_host",
        "control_port",
        "control_origins",
        "allow_external_models",
        "external_hosts",
        "chroma_tenant",
        "chroma_database",
        "chroma_internal_port",
    }
)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def is_finished(job: Job) -> bool:
    return job.state not in ACTIVE_STATES


def configured_panel(settings: Settings) -> list[str]:
    """The judges as configured, primary first."""
    return list(dict.fromkeys(settings.judge_models or [settings.judge_model]))


def web_check_judge(settings: Settings) -> str:
    """The web check judge: ``filter_judge_model``, else Judge 1; empty without
    a web check model."""
    if not settings.filter_model:
        return ""
    if settings.filter_judge_model:
        return settings.filter_judge_model
    panel = configured_panel(settings)
    return panel[0] if panel else ""


def judging_snapshot(settings: Settings) -> dict[str, Any]:
    """The judging and the web check gate a launch goes by, for ``jobs.params``."""
    return {
        JUDGE_PANEL: configured_panel(settings),
        JUDGE_POLICY: settings.judge_policy.value,
        WEB_CHECK_MODEL: settings.filter_model or "",
        WEB_CHECK_PANEL: panel_models(settings),
        SCREENING_VERSION: SCREENING_VERSION_NOW,
        GRADING_VERSION: GRADING_VERSION_NOW,
        WEB_CHECK_JUDGE: web_check_judge(settings),
        MANUAL_PRIORITY: settings.manual_status_priority.value,
    }


def dataset_snapshot(settings: Settings, *, scoped: bool = False) -> dict[str, Any]:
    """The article window a pipeline launch builds and asks from; none (0) for
    a document-scoped launch. Its bounds when the launch pinned its end."""
    days = 0 if scoped else settings.document_window_days
    end = settings.document_window_end
    if not days or end is None:
        return {WINDOW_DAYS: days}
    return {
        WINDOW_DAYS: days,
        WINDOW_FROM: (end - timedelta(days=days)).isoformat(),
        WINDOW_TO: end.isoformat(),
    }


def settings_snapshot(settings: Settings) -> dict[str, Any]:
    """The effective settings of a launch, secrets left out, as JSON values."""
    return settings.model_dump(mode="json", exclude=set(_SECRETS))


# Left out of the hash while empty: an empty value changes nothing, so a launch
# that does not set it hashes like one whose snapshot lacks the field.
HASH_EXCLUDED_WHEN_EMPTY: frozenset[str] = frozenset(
    {
        "web_search_excluded_domains",
        "web_check_mirror_domains",
        "web_check_recheck_days",
        "web_check_panel",
    }
)

# Left out of the hash at this value: it decides nothing about which questions
# are asked, so a launch at it hashes like one whose snapshot lacks the field.
HASH_EXCLUDED_AT: dict[str, Any] = {"web_check_disagreement": "flag"}


def settings_hash(snapshot: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of the snapshot's methodology part: two
    launches with one hash measured the same way."""
    method = {
        k: v
        for k, v in snapshot.items()
        if k not in HASH_EXCLUDED
        and not (k in HASH_EXCLUDED_WHEN_EMPTY and not v)
        and not (k in HASH_EXCLUDED_AT and v == HASH_EXCLUDED_AT[k])
    }
    canonical = json.dumps(
        method, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def fingerprint(settings: Settings) -> dict[str, Any]:
    """``settings_snapshot`` and ``settings_hash`` for ``jobs.params``."""
    snapshot = settings_snapshot(settings)
    return {SETTINGS_SNAPSHOT: snapshot, SETTINGS_HASH: settings_hash(snapshot)}


def window_days_of(job: Job) -> int | None:
    """The job's article window in days; None when not recorded."""
    days = (job.params or {}).get(WINDOW_DAYS)
    return days if isinstance(days, int) and not isinstance(days, bool) else None


def is_scoped(job: Job) -> bool:
    """Whether the job was launched with ``documents``."""
    return bool((job.params or {}).get(DOCUMENTS))


def reask_of(job: Job) -> dict[str, Any] | None:
    """A re-ask's ``{jobs, label, questions}``; None for any other job."""
    found = (job.params or {}).get(REASK)
    return dict(found) if isinstance(found, dict) else None


def job_panel(job: Job) -> list[str]:
    """The judges configured when the job ran, primary first; empty if unknown."""
    panel = (job.params or {}).get(JUDGE_PANEL)
    if not isinstance(panel, list):
        return []
    return [j for j in dict.fromkeys(panel) if isinstance(j, str) and j]


def job_gate(job: Job) -> Settings | None:
    """The web check gate of the job's launch; None for a job without a snapshot."""
    params = job.params or {}
    if WEB_CHECK_MODEL not in params:
        return None
    panel = params.get(WEB_CHECK_PANEL)
    return Settings.model_construct(
        filter_model=str(params.get(WEB_CHECK_MODEL) or "") or None,
        # The panel as launched, its first model being ``filter_model``.
        web_check_panel=[str(m) for m in panel[1:]] if isinstance(panel, list) else [],
        subject_models=[],
        generator_model="",
        manual_status_priority=ManualStatusPriority(
            params.get(MANUAL_PRIORITY) or ManualStatusPriority.FILTER.value
        ),
    )


def record_generation(
    job_id: str,
    kinds: list[dict[str, Any]],
    settings: Settings | None = None,
    plan: dict[str, Any] | None = None,
) -> None:
    """Keep the job's per-kind build stats, and how the build was sized, in
    its params."""
    with session_scope(settings) as session:
        job = session.get(Job, job_id)
        if job is not None:
            extra = {GENERATION_PLAN: plan} if plan else {}
            job.params = {**(job.params or {}), GENERATION: kinds, **extra}


def generation_of(job: Job) -> list[dict[str, Any]]:
    """The job's per-kind build stats; empty when none were kept."""
    kinds = (job.params or {}).get(GENERATION)
    return [k for k in kinds if isinstance(k, dict)] if isinstance(kinds, list) else []


def record_articles(
    job_id: str, articles: list[dict[str, Any]], settings: Settings | None = None
) -> None:
    """Keep the build's articles, each with its material type, in the job's
    params; nothing when the build named none."""
    if not articles:
        return
    with session_scope(settings) as session:
        job = session.get(Job, job_id)
        if job is not None:
            job.params = {**(job.params or {}), ARTICLES: articles}


def article_records(job: Job) -> list[dict[str, Any]]:
    """The build's article records; empty when none were kept."""
    found = (job.params or {}).get(ARTICLES)
    return [a for a in found if isinstance(a, dict)] if isinstance(found, list) else []


def how_tested(job: Job) -> dict[str, Any]:
    """The job's web check model and judge, and what it spent (``method``)."""
    params = job.params or {}
    cost = params.get(COST)
    return {
        WEB_CHECK_MODEL: str(params.get(WEB_CHECK_MODEL) or "") or None,
        WEB_CHECK_JUDGE: str(params.get(WEB_CHECK_JUDGE) or "") or None,
        COST: _cost(cost) if isinstance(cost, dict) else None,
    }


def _cost(cost: dict[str, Any]) -> dict[str, Any]:
    """The stored cost; ``total_usd`` and ``by_role`` null where not recorded."""
    by_role = cost.get("by_role")
    return {
        **cost,
        "total_usd": cost.get("total_usd"),
        "by_role": dict(by_role) if isinstance(by_role, dict) else None,
    }


def stopped_of(job: Job) -> str | None:
    """Who stopped the job: ``spending_cap``, ``owner``; None — it was not stopped."""
    if job.state != JobState.CANCELLED.value:
        return None
    return "spending_cap" if (job.error or "").startswith(OVER_BUDGET) else "owner"


def pass_problems_of(job: Job) -> list[dict[str, Any]]:
    """The job's failed passes (``PASS_PROBLEMS``); empty — none recorded."""
    found = (job.params or {}).get(PASS_PROBLEMS)
    return [dict(p) for p in found if isinstance(p, dict)] if found else []


def job_times(job: Job) -> dict[str, Any]:
    """When the job started and finished, and how long it took (seconds);
    null while unknown."""
    took = (
        round((job.finished_at - job.started_at).total_seconds(), 2)
        if job.started_at is not None and job.finished_at is not None
        else None
    )
    return {
        "started_at": iso(job.started_at),
        "finished_at": iso(job.finished_at),
        "duration_s": took,
    }


def timing_of(job: Job) -> dict[str, Any] | None:
    """The job's phase, pass and call timings; None when not kept."""
    timing = (job.params or {}).get(TIMING)
    return dict(timing) if isinstance(timing, dict) else None
