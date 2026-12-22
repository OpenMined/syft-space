"""Benchmark API schemas.

Measurement settings are open ``dict[str, Any]`` documents owned by the
benchmark; only what the Space itself decides (connection, endpoint, on/off,
schedule) is typed here.
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator


class ConnectionRequest(BaseModel):
    """Connect a benchmark, or change how this Space is wired to it."""

    name: str = Field(..., min_length=1, max_length=120)
    url: str = Field(..., min_length=1, description="Base URL of the control API")
    token: str | None = Field(
        default=None,
        description=("Control key. Omit to keep the stored one"),
    )

    space_url: str = Field(
        default="", description="This Space's address as the benchmark sees it"
    )
    chroma_host: str = Field(default="")
    chroma_port: int = Field(default=0, ge=0, le=65535)
    container: str = Field(default="")

    is_default: bool = False
    is_active: bool = True

    @field_validator("url")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")


class ConnectionResponse(BaseModel):
    """A connection, without its key."""

    id: UUID
    name: str
    url: str
    has_token: bool

    space_url: str
    chroma_host: str
    chroma_port: int
    container: str

    # The benchmark's cached self-description.
    reachable: bool = False
    detail: str = ""
    capabilities: dict[str, Any] = Field(default_factory=dict)

    endpoints: int = Field(default=0, description="How many endpoints it measures")


class ProviderRole(BaseModel):
    """One provider role.

    Blank ``url`` means the benchmark's default, given in ``url_default``. The
    key is never returned, only whether it is set and when.
    """

    url: str = ""
    url_default: str = ""
    key_set: bool | None = Field(
        default=False,
        description="Whether a key is stored; null when the benchmark's keys could not be read",
    )
    key_updated_at: datetime | None = None
    local: bool | None = Field(
        default=None,
        description=(
            "Whether the address the role calls stays inside the benchmark's "
            "perimeter, as the benchmark judges it; null when it did not say"
        ),
    )


class ProviderResponse(BaseModel):
    """The benchmark's provider slots: the shared default and one per role."""

    shared: ProviderRole = Field(default_factory=ProviderRole)
    generator: ProviderRole = Field(default_factory=ProviderRole)
    subject: ProviderRole = Field(default_factory=ProviderRole)
    judge: ProviderRole = Field(default_factory=ProviderRole)
    filter: ProviderRole = Field(
        default_factory=ProviderRole,
        description="The web check; blank fields take the models under test's",
    )


class ProviderKeyState(BaseModel):
    """One provider key after it was stored or cleared; never the key itself."""

    key_set: bool
    key_updated_at: datetime | None = None


class ProviderUrls(BaseModel):
    """Provider URLs, every role at once: a blank field removes that override."""

    ollama_url: str = ""
    generator_url: str = ""
    subject_url: str = ""
    judge_url: str = ""
    filter_url: str = ""


class ProviderCredential(BaseModel):
    """One provider key, set or cleared by name."""

    value: str = Field(..., min_length=1)


class TargetRequest(BaseModel):
    """Start measuring an endpoint, or change how it is measured."""

    connection_id: UUID | None = Field(
        default=None, description="Which benchmark; empty — the default one"
    )
    enabled: bool = True
    collection: str = Field(
        default="",
        description="Collection in the index; empty — resolved from the dataset",
    )
    probe: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Per-endpoint probe settings. Unset fields take the benchmark's defaults"
        ),
    )
    instrument: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Arms, blocks, judges, subject models and thresholds for this "
            "endpoint. Unset fields take the benchmark's defaults"
        ),
    )
    # The benchmark runs the schedule itself, in UTC.
    schedule: str = Field(
        default="",
        description="An interval such as 24h or 6h; empty — measure on request only",
    )
    schedule_at: str = Field(
        default="",
        description=(
            "Launch time, HH:MM UTC, for a daily interval; shorter intervals "
            "count from the previous launch"
        ),
    )
    combine_periods: list[str] | None = Field(
        default=None,
        description=(
            "Periods (1h, 2h, 3h, 4h, 6h, 8h, 12h, 24h) over which the benchmark "
            "combines the finished runs of each closed UTC period; empty — none; "
            "omitted — the stored ones are kept"
        ),
    )
    preset: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "The preset the settings started from: a built-in key or a saved "
            "preset's id; empty — none; omitted — the stored one is kept"
        ),
    )


class JobResponse(BaseModel):
    """A benchmark job."""

    id: str
    state: str
    phase: str
    kind: str = "pipeline"
    # Passes done of planned; total 0 means not known yet.
    done: int = 0
    total: int = 0
    # The current pass and its progress in questions.
    arm: str = ""
    block: str = ""
    model: str = ""
    step_done: int = 0
    step_total: int = 0
    message: str = ""
    error: str = ""
    trigger: str = ""
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    # The evaluation plan behind step_total; null until evaluation starts.
    progress_plan: dict[str, Any] | None = None
    # A run launched with `documents`: how many it asked for, and those the
    # index did not hold. Null for other jobs.
    documents: int | None = None
    documents_missing: list[str] | None = None
    # A re-ask: `{jobs, label, questions, answers_planned, estimated_usd, arms,
    # models, judges}`. Null for other jobs.
    reask: dict[str, Any] | None = None
    # The passes that failed, stopped early or were not asked:
    # `[{model, arm, block, reason, expected, recorded}]`; any of them makes
    # the job `partial`. Empty — none.
    pass_problems: list[dict[str, Any]] = Field(default_factory=list)


class TargetResponse(BaseModel):
    """This endpoint's benchmark settings."""

    endpoint_slug: str
    measured: bool = Field(
        default=False,
        description=(
            "Whether this endpoint is opted into measuring. False is not a "
            "score of zero"
        ),
    )
    connection_id: UUID | None = None
    enabled: bool = True
    collection: str = ""
    resolved_collection: str = Field(
        default="",
        description="What the collection resolves to when none was given",
    )
    probe: dict[str, Any] = Field(default_factory=dict)
    instrument: dict[str, Any] = Field(default_factory=dict)
    schedule: str = ""
    schedule_at: str = ""
    combine_periods: list[str] = Field(default_factory=list)
    preset: str = Field(default="", description="The preset the settings started from")
    # Next scheduled run in UTC, as reported by the benchmark.
    next_run_at: datetime | None = None

    # Copied from the connection so the endpoint form needs no second request.
    defaults: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(
        default_factory=dict,
        description="What the benchmark offers: arms, generators, models",
    )


class WindowResponse(BaseModel):
    """Articles in the time window, counted by the benchmark's generation rule."""

    count: int = Field(0, description="Articles in the window, undated included")


class RunRequest(BaseModel):
    """Start a run."""

    generate: bool | None = Field(
        default=None,
        description="Rebuild the question set first; empty — as configured",
    )
    filter: bool | None = Field(
        default=None,
        description=("Filter the pending pairs; empty — follow `generate`"),
    )
    evaluate: bool | None = Field(
        default=None,
        description=("Ask and grade after the question set is built; empty — yes"),
    )
    defer_judging: bool = Field(
        default=False,
        description=("Collect answers without judging; verdicts stay pending"),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        description=("Questions per generator, for a trial run"),
    )
    documents: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=500,
        description=(
            "Measure only these documents (Space container paths); "
            "409 with `active_job_id` while the endpoint has a job queued or running"
        ),
    )
    document_settings: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Only with `documents`: `passages_per_document`, `control_max_share`, "
            "`top_up_passages_per_document`, checked by the benchmark"
        ),
    )
    web_search_excluded_domains: list[str] | None = Field(
        default=None,
        max_length=20,
        description=(
            "Domains the tested models' and the web check's searches leave out "
            "for this run (`bloomberg.com`); replaces the endpoint's list, `[]` "
            "excludes nothing; empty — the endpoint's"
        ),
    )

    @model_validator(mode="after")
    def _document_settings_need_documents(self) -> "RunRequest":
        if self.document_settings is not None and not self.documents:
            raise ValueError("document_settings applies only with documents")
        return self


class ReaskRequest(BaseModel):
    """Ask the questions of finished runs again, the same way."""

    jobs: list[str] = Field(
        ...,
        min_length=1,
        description="Runs of this endpoint with one settings hash; a combined run stands for its runs",
    )
    label: str | None = Field(default=None, max_length=64)
    arms: list[str] | None = Field(
        default=None, min_length=1, description="Only these arms; empty — every one"
    )
    models: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Only these tested models; empty — every one",
    )
    judges: Literal["primary", "all"] = "all"
    dry_run: bool = Field(
        default=False,
        description=(
            "Answer `{questions, answers_planned, estimated_usd, max_job_usd}` "
            "without queueing"
        ),
    )


class CombineMembersRequest(BaseModel):
    """Runs to add to a combined run."""

    job_ids: list[str] = Field(
        ..., min_length=1, description="Runs; a combined run stands for its runs"
    )


class CombineRequest(CombineMembersRequest):
    """Runs to combine, or to check whether they combine."""

    title: str | None = Field(default=None, max_length=200)


class PresetRequest(BaseModel):
    """Save setup values under a name, or change a saved preset."""

    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    values: dict[str, Any] = Field(
        default_factory=dict,
        description="The setup page's fields and their values, stored unread",
    )

    @field_validator("name", "description")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip()

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value:
            raise ValueError("A preset needs a name")
        return value


class PresetResponse(BaseModel):
    """A saved preset."""

    id: UUID
    name: str
    description: str = ""
    values: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None
