"""A search comparison: one test set searched on several targets, scored.

The pure part: the gold of a test set item, the ranks of one search, what is
stored of each result, and the summary over stored rows. The runner that
calls the Space is ``runs/comparison.py``; storage and views are
``control/comparisons.py``.

The summary is computed from stored ranks and scores alone, never from the
texts again: a stored row is what the figures rest on, and the same rows give
the same figures.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Protocol

from syft_benchmark.retrieval.metrics import (
    KS,
    METRICS_VERSION,
    Gold,
    QuestionRanks,
    QuestionSearch,
    SearchResult,
    Status,
    View,
    compare_variants,
    rank_question,
    summarize,
)
from syft_benchmark.retrieval.stats import BootstrapConfig

DEPTH = 20

# The status of a control item: never searched, never in the metrics.
CONTROL = "control"
STATUSES = (
    Status.MEASURED.value,
    Status.SEARCH_ERROR.value,
    Status.ARTICLE_MISSING.value,
    Status.ARTICLE_CHANGED.value,
    CONTROL,
)

# The evidence roles the answer rests on. A claim of "two truths, one lie" is
# true but not the answer; corrections belong to control questions.
ANSWER_ROLES = frozenset({"answer", "hop", "key_fact"})

# The longest chunk text kept per result. Above any chunk the experiment cuts
# (512 tokens is ~2.5k characters); longer text is cut and ``chars`` says so.
# Ranks are computed on the whole text before the cut.
TEXT_LIMIT = 6000

# Paired comparisons against the baseline are at this k.
COMPARE_K = 5

VIEWS: tuple[View, ...] = ("article", "answer")


def gold_of(gold: Mapping[str, Any]) -> Gold:
    """A test set item's stored gold as the metrics take it."""
    files = tuple(
        str(article.get("file_name") or "")
        for article in gold.get("articles") or []
        if article.get("file_name")
    )
    passages: list[str] = []
    for item in gold.get("evidence") or []:
        if item.get("role") not in ANSWER_ROLES:
            continue
        for passage in item.get("passages") or []:
            text = str(passage.get("text") or "").strip()
            if text:
                passages.append(text)
    return Gold(file_names=files, passages=tuple(dict.fromkeys(passages)))


def gold_articles(gold: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    """``(file_name, sha256 or None)`` per gold article."""
    out: list[tuple[str, str | None]] = []
    for article in gold.get("articles") or []:
        name = str(article.get("file_name") or "")
        if not name:
            continue
        fingerprint = article.get("fingerprint")
        sha = fingerprint.get("sha256") if isinstance(fingerprint, dict) else None
        out.append((name, str(sha) if sha else None))
    return out


def stored_result(doc: Mapping[str, Any]) -> dict[str, Any]:
    """What is kept of one search result."""
    meta = doc.get("metadata") or {}
    text = str(doc.get("content") or "")
    kept: dict[str, Any] = {
        "file_name": str(meta.get("file_name") or ""),
        "chunk_id": str(doc.get("document_id") or ""),
        "score": round(float(doc.get("similarity_score") or 0.0), 6),
        "text": text[:TEXT_LIMIT],
    }
    if len(text) > TEXT_LIMIT:
        kept["chars"] = len(text)
    return kept


def rank_search(
    question_id: str,
    kind: str,
    gold: Gold,
    documents: Sequence[Mapping[str, Any]],
    depth: int = DEPTH,
) -> QuestionRanks:
    """The ranks of one measured search, on the whole chunk texts."""
    results = tuple(
        SearchResult(
            file_name=str((doc.get("metadata") or {}).get("file_name") or ""),
            text=str(doc.get("content") or ""),
        )
        for doc in documents
    )
    return rank_question(
        QuestionSearch(question_id=question_id, kind=kind, gold=gold, results=results),
        depth=depth,
    )


class StoredRow(Protocol):
    """What the summary reads of a stored result row."""

    position: int
    kind: str
    control: bool
    status: str
    article_ranks: list[int]
    answer_ranks: list[int] | None
    latency_ms: float | None
    results: list[dict[str, Any]]


def ranks_of(row: StoredRow, depth: int) -> QuestionRanks:
    """A stored row as the metrics take it."""
    control = row.control or row.status == CONTROL
    status = Status.MEASURED if row.status == CONTROL else Status(row.status)
    return QuestionRanks(
        question_id=str(row.position),
        kind=row.kind,
        status=status,
        depth=depth,
        article_ranks=tuple(row.article_ranks or ()),
        answer_ranks=tuple(row.answer_ranks) if row.answer_ranks is not None else None,
        control=control,
    )


def under_threshold(row: StoredRow, depth: int, threshold: float) -> QuestionRanks:
    """The row's ranks had the Space applied ``threshold``.

    The Space keeps a result when its score is above the threshold and keeps
    the order, so a surviving result moves up by the results dropped before
    it, and a dropped one leaves the ranks.
    """
    ranks = ranks_of(row, depth)
    if ranks.status is not Status.MEASURED or ranks.control:
        return ranks
    kept: dict[int, int] = {}
    position = 0
    for old, result in enumerate(row.results[:depth], start=1):
        if float(result.get("score") or 0.0) > threshold:
            position += 1
            kept[old] = position

    def moved(found: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(kept[r] for r in found if r in kept)

    return QuestionRanks(
        question_id=ranks.question_id,
        kind=ranks.kind,
        status=ranks.status,
        depth=depth,
        article_ranks=moved(ranks.article_ranks),
        answer_ranks=(
            moved(ranks.answer_ranks) if ranks.answer_ranks is not None else None
        ),
        control=ranks.control,
    )


def _jsonable(value: Any) -> Any:
    """A dataclass tree as JSON would store it (int keys become strings)."""
    plain = (
        asdict(value) if is_dataclass(value) and not isinstance(value, type) else value
    )
    return json.loads(json.dumps(plain))


def _latency(rows: Sequence[StoredRow]) -> dict[str, Any]:
    values = sorted(
        r.latency_ms
        for r in rows
        if r.latency_ms is not None and r.status == Status.MEASURED.value
    )
    if not values:
        return {"n": 0, "mean": None, "p50": None, "p95": None}

    def quantile(q: float) -> float:
        h = (len(values) - 1) * q
        lo = math.floor(h)
        hi = min(lo + 1, len(values) - 1)
        return round(values[lo] + (h - lo) * (values[hi] - values[lo]), 1)

    return {
        "n": len(values),
        "mean": round(sum(values) / len(values), 1),
        "p50": quantile(0.5),
        "p95": quantile(0.95),
    }


@dataclass(frozen=True)
class TargetInfo:
    """What the summary needs of one target besides its rows."""

    target: str
    title: str = ""
    error: str = ""
    profile: Mapping[str, Any] | None = None
    profile_fingerprint: str | None = None
    settings_fingerprint: str | None = None
    profile_error: str = ""
    endpoint_mode: str = ""
    settings: Mapping[str, Any] | None = None

    @property
    def corpus_fingerprint(self) -> str | None:
        corpus = (self.profile or {}).get("corpus") or {}
        found = corpus.get("fingerprint") if isinstance(corpus, dict) else None
        return str(found) if found else None


def thresholds_of(info: TargetInfo) -> list[dict[str, Any]]:
    """The thresholds the target is configured with, each once, with its
    sources: ``benchmark`` (what the target's runs send) and
    ``space_default`` (what a query naming none gets)."""
    found: dict[float, list[str]] = {}
    settings = info.settings or {}
    benchmark = settings.get("similarity_threshold")
    if benchmark is not None:
        found.setdefault(float(benchmark), []).append("benchmark")
    search = (info.profile or {}).get("search") or {}
    default = search.get("similarity_threshold_default")
    if default is not None:
        found.setdefault(float(default), []).append("space_default")
    return [{"value": value, "sources": sources} for value, sources in found.items()]


def _threshold_view(
    rows: Sequence[StoredRow],
    depth: int,
    threshold: float,
    base: Sequence[QuestionRanks],
) -> dict[str, Any]:
    cut = [under_threshold(r, depth, threshold) for r in rows]
    figures = summarize(cut, by_kind=False)
    before = {r.question_id: r for r in base}
    lost: dict[str, int] = {}
    for view in VIEWS:
        lost[view] = sum(
            1
            for r in cut
            if r.counts_in(view)
            and before[r.question_id].first(view) is not None
            and r.first(view) is None
        )
    return {
        "cut": lost,
        "recall": {
            view: _jsonable(getattr(figures, f"by_{view}").recall) for view in VIEWS
        },
        "mrr": {view: getattr(figures, f"by_{view}").mrr for view in VIEWS},
    }


def _statuses(rows: Sequence[StoredRow], items: int) -> dict[str, int]:
    counts = Counter(r.status for r in rows)
    out = {status: counts.get(status, 0) for status in STATUSES}
    out["not_run"] = max(0, items - len(rows))
    return out


def summarize_comparison(
    targets: Sequence[TargetInfo],
    rows: Mapping[str, Sequence[StoredRow]],
    *,
    items: int,
    depth: int = DEPTH,
    bootstrap: BootstrapConfig | None = None,
) -> dict[str, Any]:
    """Per target the figures, found and shown, and against the first target.

    Args:
        targets: In order; the first is the baseline
        rows: Stored rows per target key
        items: The test set's item count (absent rows are ``not_run``)
        depth: The search depth
        bootstrap: Interval config; the default when None
    """
    config = bootstrap or BootstrapConfig()
    ranks = {
        info.target: [ranks_of(r, depth) for r in rows.get(info.target, ())]
        for info in targets
    }
    baseline = targets[0] if targets else None
    out: list[dict[str, Any]] = []
    for position, info in enumerate(targets):
        own = list(rows.get(info.target, ()))
        found = ranks[info.target]
        settings = info.settings or {}
        context_docs = settings.get("context_docs")
        shown = (
            _jsonable(
                summarize(
                    found,
                    cutoff=int(context_docs),
                    bootstrap_config=config,
                    by_kind=False,
                )
            )
            if context_docs
            else None
        )
        entry: dict[str, Any] = {
            "target": info.target,
            "title": info.title,
            "position": position,
            "baseline": position == 0,
            "error": info.error,
            "endpoint_mode": info.endpoint_mode,
            "profile_fingerprint": info.profile_fingerprint,
            "settings_fingerprint": info.settings_fingerprint,
            "corpus_fingerprint": info.corpus_fingerprint,
            "profile_error": info.profile_error,
            "statuses": _statuses(own, items),
            "latency_ms": _latency(own),
            "context_docs": context_docs,
            "found": _jsonable(summarize(found, bootstrap_config=config)),
            "shown": shown,
            "thresholds": [
                {**t, **_threshold_view(own, depth, t["value"], found)}
                for t in thresholds_of(info)
            ],
            "corpora_differ": None,
            "same_settings": None,
            "vs_baseline": None,
        }
        if baseline is not None and position > 0:
            entry["corpora_differ"] = _differ(
                info.corpus_fingerprint, baseline.corpus_fingerprint
            )
            same = _differ(info.settings_fingerprint, baseline.settings_fingerprint)
            entry["same_settings"] = None if same is None else not same
            entry["vs_baseline"] = {
                view: _jsonable(
                    compare_variants(
                        found,
                        ranks[baseline.target],
                        view=view,
                        k=COMPARE_K,
                        bootstrap_config=config,
                    )
                )
                for view in VIEWS
            }
        out.append(entry)
    return {
        "version": METRICS_VERSION,
        "depth": depth,
        "ks": [k for k in KS if k <= depth],
        "compare_k": COMPARE_K,
        "baseline": baseline.target if baseline else None,
        "items": items,
        "targets": out,
    }


def _differ(a: str | None, b: str | None) -> bool | None:
    """Whether two fingerprints differ; None when either is unknown."""
    if not a or not b:
        return None
    return a != b


def first_ranks(ranks: QuestionRanks) -> tuple[int | None, int | None]:
    return ranks.first("article"), ranks.first("answer")


def stored_ranks(ranks: QuestionRanks) -> dict[str, Any]:
    """The columns of a measured row that come from its ranks."""
    article, answer = first_ranks(ranks)
    return {
        "article_ranks": list(ranks.article_ranks),
        "answer_ranks": (
            list(ranks.answer_ranks) if ranks.answer_ranks is not None else None
        ),
        "first_article": article,
        "first_answer": answer,
    }
