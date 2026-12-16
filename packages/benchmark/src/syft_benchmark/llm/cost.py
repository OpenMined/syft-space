"""What a job spent at the provider, call by call.

OpenRouter returns ``usage.cost`` (USD, credits charged) in every chat
response; chat() copies it to ``usage["cost_usd"]`` and adds it to the active
meter.

A meter is found in this order:

  1. the meter set in this thread's context (``cost_meter()`` sets it in the
     thread that opens it; ``pool_kwargs()`` carries it into pool workers,
     since contextvars do not cross into ThreadPoolExecutor threads);
  2. otherwise the only meter open in the process, if there is exactly one.
     The job worker runs one job at a time, so pool workers that were not given
     the meter still charge the right job. With two meters open and no context
     the cost is not attributed.

Every call is tagged with the role it was made for (``ROLES``): the call site
passes ``role=`` to chat(), and ``acting_as()`` overrides it for a block run in
one thread (the web check grades with the run's judging functions). An
explicit tag travels with the call, so it survives pools and async passes.
Untagged calls (the access check, the narrative) count in ``total_usd`` only.

Searches the benchmark makes on the Exa API itself (engine "exa") are charged
with ``charge_exa``: to the same total and role as the call they served, so
the budget cap sees them like any LLM spend, and also to ``exa_usd``, so a
report can show what Exa cost on its own.
"""

from __future__ import annotations

import contextvars
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from syft_benchmark.llm.openrouter import openrouter_spend

__all__ = [
    "JUDGES",
    "ROLES",
    "SUBJECTS",
    "WEB_CHECK",
    "WRITER",
    "CostMeter",
    "acting_as",
    "charge",
    "charge_exa",
    "charge_web_check_model",
    "cost_meter",
    "cost_of",
    "current",
    "meter_for",
    "openrouter_spend",
    "pool_kwargs",
    "role_of",
    "spent",
]

# Who a call was made for (report API, "Cost and time").
WRITER = "writer"  # question writer
WEB_CHECK = "web_check"  # web check model and judge, control gate
SUBJECTS = "subjects"  # tested models, every arm and block
JUDGES = "judges"  # panel judges grading answers
ROLES = (WRITER, WEB_CHECK, SUBJECTS, JUDGES)


class CostMeter:
    """A thread-safe sum of per-call costs for one job."""

    def __init__(self, job_id: Any = None) -> None:
        self.job_id = job_id
        self._lock = threading.Lock()
        self._total = 0.0
        self._calls = 0
        self._unpriced = 0
        self._by_role = dict.fromkeys(ROLES, 0.0)
        self._exa = 0.0
        self._exa_by_role = dict.fromkeys(ROLES, 0.0)
        self._web_check_by_model: dict[str, float] = {}

    def add(self, cost_usd: float | None, role: str | None = None) -> None:
        """Count one call; None is a call the provider did not price."""
        with self._lock:
            if cost_usd is None:
                self._unpriced += 1
            else:
                self._total += cost_usd
                self._calls += 1
                if role in self._by_role:
                    self._by_role[role] += cost_usd

    def add_exa(self, cost_usd: float, role: str | None = None) -> None:
        """Count one Exa search: in the totals like a call, and apart as Exa."""
        with self._lock:
            self._total += cost_usd
            self._exa += cost_usd
            if role in self._by_role:
                self._by_role[role] += cost_usd
                self._exa_by_role[role] += cost_usd

    def add_web_check_model(self, model: str, cost_usd: float) -> None:
        """Note what one web check model's check cost; already in ``by_role``."""
        with self._lock:
            got = self._web_check_by_model.get(model, 0.0)
            self._web_check_by_model[model] = got + cost_usd

    @property
    def web_check_by_model(self) -> dict[str, float]:
        """The ``web_check`` role's USD per web check model (its answers, their
        grading, its Exa searches)."""
        with self._lock:
            return dict(self._web_check_by_model)

    @property
    def exa_usd(self) -> float:
        """USD of the Exa searches so far; already inside ``total_usd`` and
        ``by_role``."""
        with self._lock:
            return self._exa

    @property
    def exa_by_role(self) -> dict[str, float]:
        """The Exa part of ``by_role``, per role."""
        with self._lock:
            return dict(self._exa_by_role)

    @property
    def by_role(self) -> dict[str, float]:
        """USD per role (``ROLES``); untagged calls are not in it."""
        with self._lock:
            return dict(self._by_role)

    @property
    def total_usd(self) -> float:
        """USD of all priced calls so far."""
        with self._lock:
            return self._total

    @property
    def priced_calls(self) -> int:
        with self._lock:
            return self._calls

    @property
    def unpriced_calls(self) -> int:
        with self._lock:
            return self._unpriced


_ACTIVE: contextvars.ContextVar[CostMeter | None] = contextvars.ContextVar(
    "cost_meter", default=None
)
_ROLE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "cost_role", default=None
)
_OPEN: list[CostMeter] = []
_OPEN_LOCK = threading.Lock()


@contextmanager
def cost_meter(job_id: Any = None) -> Iterator[CostMeter]:
    """Open a meter for the block; chat() calls inside it are charged to it."""
    meter = CostMeter(job_id)
    token = _ACTIVE.set(meter)
    with _OPEN_LOCK:
        _OPEN.append(meter)
    try:
        yield meter
    finally:
        with _OPEN_LOCK:
            _OPEN.remove(meter)
        _ACTIVE.reset(token)


@contextmanager
def acting_as(role: str) -> Iterator[None]:
    """Charge every call made in this block, in this thread, to ``role``."""
    token = _ROLE.set(role)
    try:
        yield
    finally:
        _ROLE.reset(token)


def role_of(tagged: str | None) -> str | None:
    """The role a call is charged to: ``acting_as`` here, else its own tag."""
    return _ROLE.get() or tagged


def current() -> CostMeter | None:
    """The meter a call made here is charged to; None — nowhere."""
    meter = _ACTIVE.get()
    if meter is not None:
        return meter
    with _OPEN_LOCK:
        return _OPEN[0] if len(_OPEN) == 1 else None


def meter_for(job_id: Any) -> CostMeter | None:
    """The open meter of this job; None — none is open."""
    with _OPEN_LOCK:
        return next((m for m in _OPEN if m.job_id == job_id), None)


def _adopt(meter: CostMeter | None) -> None:
    _ACTIVE.set(meter)


def pool_kwargs() -> dict[str, Any]:
    """ThreadPoolExecutor keyword arguments that give its workers this meter."""
    return {"initializer": _adopt, "initargs": (current(),)}


def cost_of(usage: dict[str, Any]) -> float | None:
    """USD the provider charged for one response; None — not reported."""
    raw = usage.get("cost")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def spent(usage: Mapping[str, Any] | None) -> dict[str, Any]:
    """One call's ``cost_usd`` and ``latency_s`` (seconds, 0.01), from chat() usage."""
    usage = usage or {}
    latency = usage.get("latency_s")
    return {
        "cost_usd": usage.get("cost_usd"),
        "latency_s": round(float(latency), 2) if latency is not None else None,
    }


def charge(cost_usd: float | None, role: str | None = None) -> None:
    """Add one response's cost to the current meter, if any."""
    meter = current()
    if meter is not None:
        meter.add(cost_usd, role)


def charge_exa(cost_usd: float | None, role: str | None = None) -> None:
    """Add one Exa search's cost to the current meter, if any; an unpriced
    search (None) is not counted."""
    meter = current()
    if meter is not None and cost_usd is not None:
        meter.add_exa(cost_usd, role)


def charge_web_check_model(model: str, cost_usd: float) -> None:
    """Note one web check model's cost on the current meter, if any. Only a
    breakdown: the calls were charged to the ``web_check`` role already."""
    meter = current()
    if meter is not None and cost_usd:
        meter.add_web_check_model(model, cost_usd)
