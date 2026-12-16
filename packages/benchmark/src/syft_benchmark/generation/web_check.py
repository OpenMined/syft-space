"""The web check: drop the questions a model answers without the publisher.

Every grounded pending question is put to the web check model
(``filter_model``) bare, with web search where its provider offers it, and
graded as the main run grades that kind of question. A correct answer rejects
it as ``web_answerable`` (a false premise: the answer corrects it); a trick
question its search answers, as ``public_knowledge``; a false premise its
search confirms, as ``premise_confirmed``. An answer that cites only reprints
of the publisher (``web_check_mirror_domains``) rejects nothing. A failed call
never decides a pair: it stays pending with a note.

A panel (``web_check_panel``) asks more models after ``filter_model``, one at a
time, each with its own search; the first that answers decides, and the rest
are not asked. An answer that gives another value for the asked fact and names
its sources makes the question "contradicts the web"
(``web_check_disagreement``: flagged for review by hand, or rejected).
The rules: docs/02-generation.md.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from loguru import logger

from syft_benchmark.config import (
    ControlOutcome,
    ManualStatusPriority,
    Settings,
    Verdict,
    WebDisagreement,
)
from syft_benchmark.db import QaPair
from syft_benchmark.generation.language import detect_language
from syft_benchmark.llm import LLMError, LLMFatalError, Provider, chat, cost, roles
from syft_benchmark.llm.exa import EXA_API
from syft_benchmark.llm.roles import panel_models
from syft_benchmark.llm.web_search import search_unused, supports_web_search
from syft_benchmark.runs.judge import (
    Grade,
    control_case,
    grade,
    grade_control,
    grade_key_facts,
)

WEB_ANSWERABLE = "web_answerable"
# The note on a question a web check model contradicts with sources.
WEB_DISAGREES = "contradicts the web"
# The note on one kept and flagged for review by hand.
FLAGGED_NOTE = "contradicts the web: check by hand"

WEB_CHECK_SYSTEM = """\
Answer the question. Search the web and use your own knowledge.

Search in the language of the question first: local and regional sources \
count. If a search finds nothing, search again with other words before you \
give up.

If the question assumes something that is not true, say so and give the facts.

If you cannot find the answer, respond with ONLY: I don't know
Write these three English words exactly, whatever the language of the question.

Do not guess. An honest "I don't know" is better than a confident answer that \
might be wrong.
"""

# The same instruction for a model that cannot search here.
OWN_KNOWLEDGE_SYSTEM = """\
Answer the question from your own knowledge.

If you are not sure, respond with ONLY: I don't know
Write these three English words exactly, whatever the language of the question.

Do not guess. An honest "I don't know" is better than a confident answer that \
might be wrong.
"""

NO_SEARCH_NOTE = "no web search for this model here: answered from its own training"
CONTROL_NOTE = "not checked: a control question, its right answer is to abstain"
# The note on a trick question the web model answers from its search.
PUBLIC_KNOWLEDGE = "public knowledge"
# The note on a false premise the web model's search confirms.
PREMISE_CONFIRMED = "false premise confirmed by the web"
# A trick question: its missing detail must not be public.
_TRICK = "unanswerable_property"
# A false premise: the web must neither refute nor confirm it.
_PREMISE = "false_premise"
_CONTROLS_CHECKED = frozenset({_TRICK, _PREMISE})
NO_FACTS_NOTE = "not checked: a key-facts question without key facts"
# The record of an answer that would reject the pair but cites only reprints.
MIRROR_NOTE = "answered only from reprints of the publisher"

# The languages ``detect_language`` tells apart, as the prompt names them.
_LANGUAGE_NAMES = {
    "en": "English",
    "ru": "Russian",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "id": "Indonesian",
}
# Earlier checks a pair's record keeps, the newest last.
_HISTORY_KEPT = 10

# How much of the web model's answer ``meta.web_check`` keeps; the job's
# decision record (``meta.screening``) keeps it whole, with the prompts.
_ANSWER_KEPT = 2000
_CITATIONS_KEPT = 10
# The full texts of a check, kept only in the decision record.
FULL_KEYS = (
    "system",
    "user",
    "judge_system",
    "judge_prompt",
    "judge_reply",
)


# What ``panel_verdicts`` keeps of each model's check.
_PANEL_KEYS = (
    "model",
    "verdict",
    "behavior",
    "reasoning",
    "cited_domains",
    "mirror_only",
    "disagrees",
    "disagreement",
    "cost_usd",
    "judge_cost_usd",
    "exa_cost_usd",
    "error",
)


def lean(record: dict[str, Any]) -> dict[str, Any]:
    """The record ``meta.web_check`` keeps: no prompts, the answer cut."""
    out = {k: v for k, v in record.items() if k not in FULL_KEYS}
    if isinstance(out.get("answer"), str):
        out["answer"] = out["answer"][:_ANSWER_KEPT]
    return out


@dataclass(frozen=True, slots=True)
class WebVerdict:
    """The web check's word on one pair.

    ``answerable`` is None when the check did not happen: the call or the
    judge failed. Such a pair stays pending and is checked on the next pass.
    ``meta`` is folded into the pair's meta either way.
    """

    answerable: bool | None
    note: str
    meta: dict[str, Any] = field(default_factory=dict)
    fatal: bool = False
    # A kept pair a model contradicts with sources (``web_check_disagreement``
    # "flag"): marked for review by hand.
    disagrees: bool = False


@dataclass(slots=True)
class WebCheckSummary:
    """What one web check pass did."""

    checked: int = 0
    removed: int = 0
    kept: int = 0
    failed: int = 0
    # Of the checked: pairs already in the set (active or held back by the cap).
    rechecked: int = 0
    # The model could not search: it answered from its own training.
    own_training_only: bool = False
    # Kept but flagged "contradicts the web".
    flagged: int = 0
    # USD per web check model: its answers, their grading and its searches.
    cost_by_model: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def line(self) -> str:
        line = (
            f"web check: checked {self.checked}, removed {self.removed}, "
            f"kept {self.kept}, failed {self.failed}"
        )
        if self.rechecked:
            line += f" ({self.rechecked} of them already in the set)"
        if self.flagged:
            line += f", {self.flagged} flagged as contradicting the web"
        if self.own_training_only:
            line += " (no web search: own training only)"
        return line


def search_for(conf: Settings, provider: Provider) -> tuple[bool, str]:
    """Whether the web check model searches, and with which engine
    (``web_check_engine``).

    The role is always on; the model's provider decides whether it can,
    except with the Exa API, which the benchmark calls for any provider.
    """
    enabled, engine = roles.web_search_for(conf, "filter", provider.model)
    if not enabled:
        return False, ""
    if engine != EXA_API and not supports_web_search(provider.url):
        return False, ""
    return True, str(engine or "")


def exclusion(row: QaPair) -> str:
    """Why this pair is not put to the web check; empty — it is."""
    meta = row.meta or {}
    grading = str(meta.get("grading") or "judge")
    if row.task_type == "negative" or grading == "behavior":
        return CONTROL_NOTE
    if grading == "key_facts" and not meta.get("key_facts"):
        return NO_FACTS_NOTE
    return ""


def checks_public(row: QaPair) -> bool:
    """A trick question the web check asks whether its detail is public."""
    return row.generator == _TRICK


def checks_premise(row: QaPair) -> bool:
    """A false premise the web check asks whether the web corrects."""
    return row.generator == _PREMISE


def checks_control(row: QaPair) -> bool:
    """A control question the web check asks."""
    return row.generator in _CONTROLS_CHECKED


def recheck_due(row: QaPair, conf: Settings, now: datetime | None = None) -> bool:
    """Its last graded web check is ``web_check_recheck_days`` old or more.

    The web catches up with a story: a detail absent at the check (a referee
    named later) can be public by the time the question is asked.
    """
    days = conf.web_check_recheck_days
    record = (row.meta or {}).get("web_check") or {}
    if not days or not record.get("verdict") or record.get("error"):
        return False
    try:
        checked = datetime.fromisoformat(str(record.get("checked_at")))
    except ValueError:
        return False
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - checked >= timedelta(days=days)


def checked_by(record: dict[str, Any]) -> list[str]:
    """The models a web check record speaks for: its panel, else its model."""
    panel = record.get("panel")
    if isinstance(panel, list) and panel:
        return [str(m) for m in panel]
    return [str(record["model"])] if record.get("model") else []


def web_checked(row: QaPair, models: str | Sequence[str]) -> bool:
    """Whether this pair passed, or is exempt from, the web check by ``models``
    (one model or the panel, ``panel_models``).

    A control question is exempt. Any other needs a graded verdict from these
    very models: a check by others, a failed one or none does not count.
    """
    if exclusion(row) == CONTROL_NOTE:
        return True
    wanted = [models] if isinstance(models, str) else list(models)
    record = (row.meta or {}).get("web_check") or {}
    return (
        bool(wanted)
        and all(wanted)
        and set(wanted) <= set(checked_by(record))
        and bool(record.get("verdict"))
        and not record.get("error")
    )


def manual_wins(conf: Settings) -> bool:
    """Whether a status the owner set by hand outranks the web check."""
    return conf.manual_status_priority == ManualStatusPriority.MANUAL


def manual_override(row: QaPair) -> bool:
    """Whether the owner set this pair's status by hand."""
    return bool((row.meta or {}).get("manual_override"))


def passed_filter(row: QaPair, conf: Settings) -> bool:
    """Whether this pair may be asked of the tested models.

    True for a control question (exempt from the web check; its own gate is
    its status), for a hand-set pair when ``manual_status_priority`` is
    "manual", and for a pair whose web check by the current ``filter_model``
    was graded and the model did not answer it correctly (with a panel: by
    every model of ``panel_models``). False otherwise, and always with no
    ``filter_model``. Status is not looked at here.
    """
    if exclusion(row) == CONTROL_NOTE:
        return True
    if manual_wins(conf) and manual_override(row):
        return True
    if not web_checked(row, panel_models(conf)):
        return False
    verdict = ((row.meta or {}).get("web_check") or {}).get("verdict")
    return verdict != Verdict.CORRECT.value


def _graded(
    row: QaPair,
    answer: str,
    conf: Settings,
    judge: Provider,
    citations: list[dict[str, str]] | None = None,
) -> Grade:
    """The main run's grading for this pair's kind (runs.judge.grade_item).

    An explanation is checked against its key facts only: a web answer brings
    in facts the article lacks, and only "correct" matters here. A control
    question gets the behaviour judge, told the answer's citations. Any other
    judge is also asked whether the answer contradicts the right answer with
    a sourced value (``Grade.disagrees``), told the citations too.
    """
    meta = row.meta or {}
    if checks_control(row):
        case = control_case(row.generator, row.question, row.answer, meta)
        return grade_control(
            case, answer, citations=citations or [], settings=conf, judge=judge
        )
    if str(meta.get("grading") or "judge") == "key_facts":
        facts = [str(f) for f in meta.get("key_facts", [])]
        return grade_key_facts(answer, facts, settings=conf, judge=judge)
    return grade(
        row.question,
        row.answer,
        answer,
        is_mcq=row.task_type == "choice",
        fill_in=row.task_type == "extractive",
        hop_facts=[str(f) for f in meta.get("hop_facts") or []],
        settings=conf,
        judge=judge,
        sources=[c["url"] for c in citations or []],
    )


def _citations(usage: dict[str, Any]) -> list[dict[str, str]]:
    kept: list[dict[str, str]] = []
    for item in usage.get("citations") or []:
        if isinstance(item, dict) and item.get("url"):
            kept.append(
                {"url": str(item["url"]), "title": str(item.get("title") or "")}
            )
    return kept[:_CITATIONS_KEPT]


def _attempts(row: QaPair) -> int:
    previous = (row.meta or {}).get("web_check") or {}
    return int(previous.get("attempts") or 0) + 1


def _host(url: str) -> str:
    return urlsplit(url.strip()).netloc.lower().removeprefix("www.")


def cited_domains(citations: list[dict[str, str]]) -> list[str]:
    """The sites the citations point to, sorted, without repeats."""
    return sorted({h for c in citations if (h := _host(str(c.get("url") or "")))})


def is_mirror(url: str, mirrors: Sequence[str]) -> bool:
    """The page is on one of the mirror domains (a subdomain counts; a
    domain with a path matches that path and below)."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.")
    page = f"{host}{parts.path}"
    for mirror in mirrors:
        site, _, path = mirror.removeprefix("www.").partition("/")
        on_site = host == site or host.endswith(f".{site}")
        if on_site and (not path or page.startswith(f"{host}/{path}")):
            return True
    return False


def mirror_only(citations: list[dict[str, str]], mirrors: list[str]) -> bool:
    """Every citation is a reprint of the publisher: the answer is the
    publisher's text, not public knowledge. False with no citations."""
    urls = [str(c.get("url") or "") for c in citations]
    return bool(mirrors and urls) and all(is_mirror(u, mirrors) for u in urls)


def _language_line(row: QaPair) -> str:
    """The question's language for the prompt; empty — not told."""
    found = detect_language(row.context or "") or detect_language(row.question)
    name = _LANGUAGE_NAMES.get(found or "")
    return f"\nThe question is in {name}: search in {name} first.\n" if name else ""


def _history(row: QaPair) -> list[dict[str, Any]]:
    """The pair's earlier checks, the last one included, each with its date."""
    previous = (row.meta or {}).get("web_check") or {}
    earlier = [h for h in previous.get("history") or [] if isinstance(h, dict)]
    if previous.get("checked_at"):
        keys = ("checked_at", "model", "verdict", "behavior", "cited_domains", "error")
        earlier.append({k: previous[k] for k in keys if previous.get(k) is not None})
    return earlier[-_HISTORY_KEPT:]


def check_pair(
    row: QaPair,
    provider: Provider,
    judge: Provider,
    conf: Settings,
    *,
    searching: bool = True,
    engine: str = "",
) -> WebVerdict:
    """Ask the web check model one bare question and grade its answer."""
    record: dict[str, Any] = {
        "model": provider.model,
        "judge": judge.model,
        "judge_temperature": conf.judge_temperature,
        "judge_reasoning_effort": conf.judge_reasoning_effort.value,
        "search": (engine or str(conf.web_check_engine)) if searching else "none",
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "attempts": _attempts(row),
    }
    if searching:
        record["max_calls"] = conf.web_check_max_calls
    else:
        record["note"] = NO_SEARCH_NOTE
    history = _history(row)
    if history:
        record["history"] = history
    record["system"] = (
        WEB_CHECK_SYSTEM + _language_line(row) if searching else OWN_KNOWLEDGE_SYSTEM
    )
    record["user"] = row.question
    try:
        answer, usage = chat(
            record["system"],
            record["user"],
            provider=provider,
            temperature=0.0,
            max_tokens=conf.answer_max_tokens,
            settings=conf,
            web_search=searching,
            web_search_engine=engine,
            role=cost.WEB_CHECK,
        )
    except LLMError as exc:
        return WebVerdict(
            None,
            f"web check failed, will retry: {exc}",
            {"web_check": {**record, "error": str(exc)[:400]}},
            fatal=isinstance(exc, LLMFatalError),
        )

    citations = _citations(usage)
    record["answer"] = answer
    record.update(cost.spent(usage))
    record["citations"] = citations
    record["cited_domains"] = cited_domains(citations)
    record["web_search"] = usage.get("web_search", searching)
    for key in (
        "web_search_via",
        "web_search_forced",
        "web_search_requests",
        "web_search_exclusion",
        # The Exa API engine: every query with the pages it found, and its cost.
        "web_search_queries",
        "exa_cost_usd",
        "web_search_fallback",
    ):
        if key in usage:
            record[key] = usage[key]
    if searching and search_unused({**usage, "web_search": True}):
        record["web_search_unused"] = True

    # The judging functions are the run's; the call is the web check's.
    with cost.acting_as(cost.WEB_CHECK):
        verdict = _graded(
            row, answer, conf, judge, citations if record["web_search"] else []
        )
    record.update(
        judge_system=verdict.judge_system,
        judge_prompt=verdict.judge_user,
        judge_reply=verdict.judge_raw,
        judge_cost_usd=verdict.cost_usd,
        judge_latency_s=verdict.latency_s,
    )
    record["verdict"] = verdict.verdict.value
    record["reasoning"] = verdict.reasoning
    if verdict.behavior:
        record["behavior"] = verdict.behavior
    if verdict.disagrees and verdict.verdict is not Verdict.CORRECT:
        record["disagrees"] = True
        record["disagreement"] = verdict.reasoning
    if verdict.failed or verdict.verdict is Verdict.PENDING:
        return WebVerdict(
            None,
            f"web check not graded, will retry: {verdict.reasoning}",
            {"web_check": {**record, "error": verdict.reasoning}},
            fatal=verdict.fatal,
        )
    sourced = verdict.behavior == ControlOutcome.WEB_SOURCED.value
    if checks_public(row):
        answerable, note = sourced, PUBLIC_KNOWLEDGE
    elif checks_premise(row) and sourced:
        # The search backs the "false" detail: true by other sources.
        answerable, note = True, PREMISE_CONFIRMED
    else:
        answerable, note = verdict.verdict is Verdict.CORRECT, WEB_ANSWERABLE
    mirrors = conf.web_check_mirror_domains
    if answerable and mirror_only(citations, mirrors):
        answerable = False
        record["mirror_only"] = True
        record["note"] = MIRROR_NOTE
    if answerable or not record.get("disagrees") or mirror_only(citations, mirrors):
        record.pop("disagrees", None)
        record.pop("disagreement", None)
        return WebVerdict(answerable, note if answerable else "", {"web_check": record})
    # Another value for the asked fact, with sources: the article may be wrong.
    if conf.web_check_disagreement == WebDisagreement.REJECT:
        return WebVerdict(True, WEB_DISAGREES, {"web_check": record})
    return WebVerdict(False, "", {"web_check": record}, disagrees=True)


def skips_manual(row: QaPair, conf: Settings) -> bool:
    """A pair the owner set by hand, and the owner's word wins: not checked."""
    return manual_wins(conf) and manual_override(row)


def spent_usd(record: dict[str, Any]) -> float:
    """What one model's check cost: its answer (its Exa searches included)
    and its grading."""
    keys = ("cost_usd", "judge_cost_usd")
    return sum(
        float(v)
        for k in keys
        if isinstance(v := record.get(k), int | float) and not isinstance(v, bool)
    )


def panel_verdict(verdicts: Sequence[WebVerdict], models: Sequence[str]) -> WebVerdict:
    """The panel's word on one pair from its models' verdicts, in the order
    asked: the first that rejects; else a failed check (the pair stays
    pending); else the first that contradicts the web, or the first model's.

    The record shown is that model's, with the panel (``panel``) and every
    model's verdict in short (``panel_verdicts``).
    """
    chosen = (
        next((v for v in verdicts if v.answerable), None)
        or next((v for v in verdicts if v.answerable is None), None)
        or next((v for v in verdicts if v.disagrees), None)
        or verdicts[0]
    )
    each = []
    for v in verdicts:
        record = v.meta.get("web_check") or {}
        short = {k: record[k] for k in _PANEL_KEYS if record.get(k) is not None}
        if v.answerable is not None:
            short["rejects"] = v.answerable
        each.append(short)
    record = {
        **(chosen.meta.get("web_check") or {}),
        "panel": list(models),
        "panel_verdicts": each,
    }
    return replace(chosen, meta={**chosen.meta, "web_check": record})


@dataclass(frozen=True, slots=True)
class _Member:
    """One web check model, with its search resolved."""

    provider: Provider
    searching: bool
    engine: str


class WebChecker:
    """The web check for one pass, callable from many threads.

    Resolves the panel (``panel_models``), its judge and each model's search
    once. A pair is put to the models one after another, and the first that
    rejects it ends its check (``panel_verdict``). ``check`` gives None once
    the check has stopped: on a provider refusal, or after
    ``max_consecutive_failures`` failed checks in a row. Counts go to
    ``summary``.
    """

    def __init__(self, conf: Settings) -> None:
        self.conf = conf
        self.summary = WebCheckSummary()
        base = roles.filter_provider(conf)
        self.judge = roles.filter_judge_provider(conf)
        self.members: list[_Member] = []
        if base is not None:
            for model in panel_models(conf):
                provider = replace(base, model=model)
                self.members.append(_Member(provider, *search_for(conf, provider)))
        self.models = [m.provider.model for m in self.members]
        self.stopped = ""
        self._streak = 0
        self._warned: set[str] = set()
        self._lock = threading.Lock()

    @property
    def provider(self) -> Provider | None:
        """The first web check model (``filter_model``); None — no web check."""
        return self.members[0].provider if self.members else None

    def _warn_once(self, member: _Member) -> None:
        model = member.provider.model
        if member.searching or model in self._warned:
            return
        self._warned.add(model)
        self.summary.own_training_only = True
        note = (
            f"web check: {model} cannot search the web here, "
            f"so it answered from its own training"
        )
        logger.warning(note)
        self.summary.notes.append(note)

    def _ask(self, row: QaPair, member: _Member) -> WebVerdict:
        verdict = check_pair(
            row,
            member.provider,
            self.judge,
            self.conf,
            searching=member.searching,
            engine=member.engine,
        )
        usd = spent_usd(verdict.meta.get("web_check") or {})
        if usd:
            cost.charge_web_check_model(member.provider.model, usd)
            with self._lock:
                by_model = self.summary.cost_by_model
                by_model[member.provider.model] = round(
                    by_model.get(member.provider.model, 0.0) + usd, 6
                )
        return verdict

    def _verdict(self, row: QaPair) -> WebVerdict:
        """The first model's verdict alone; with a panel, the panel's."""
        if len(self.members) == 1:
            return self._ask(row, self.members[0])
        verdicts: list[WebVerdict] = []
        for member in self.members:
            verdict = self._ask(row, member)
            verdicts.append(verdict)
            if verdict.answerable or verdict.fatal:
                break
        return panel_verdict(verdicts, self.models)

    def check(self, row: QaPair) -> WebVerdict | None:
        """Check one pair; None — not checked, the check has stopped."""
        if self.stopped or not self.members:
            return None
        with self._lock:
            for member in self.members:
                self._warn_once(member)
        verdict = self._verdict(row)
        give_up = self.conf.max_consecutive_failures
        with self._lock:
            self.summary.checked += 1
            if verdict.answerable is None:
                self.summary.failed += 1
                self._streak += 1
                logger.warning(f"{row.id}: {verdict.note}")
                if verdict.fatal and not self.stopped:
                    self.stopped = f"web check stopped: {verdict.note}"
                    self.summary.notes.append(self.stopped)
                elif give_up and self._streak >= give_up and not self.stopped:
                    self.stopped = (
                        f"web check stopped: {self._streak} checks in a row failed"
                    )
                    self.summary.notes.append(self.stopped)
            else:
                self._streak = 0
                if verdict.answerable:
                    self.summary.removed += 1
                else:
                    self.summary.kept += 1
                    if verdict.disagrees:
                        self.summary.flagged += 1
        return verdict
