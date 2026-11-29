"""The .docx report of one search comparison, built from its figures alone.

No question and no chunk text goes in: the summary, the recall by depth from
the stored ranks, the search profiles and the dates, as the Search quality
page shows them. The best variant and the conclusion line follow the page's
rule (``best_target``), so the document and the page name the same winner.
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from docx import Document
from docx.shared import Pt
from sqlalchemy.orm import Session

from syft_benchmark.control import comparisons
from syft_benchmark.db.models import SearchComparison
from syft_benchmark.report import charts
from syft_benchmark.report.docx_blocks import heading, image, note, para, table
from syft_benchmark.retrieval import comparison as scoring

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# The masking kinds: the answer is the missing span, so the answer view is
# exact for them and they read apart from the open kinds.
FILL_IN_KINDS = ("named_entity_masking", "numeric_masking", "temporal_masking")

KIND_LABEL = {
    "named_entity_masking": "Names (fill-in)",
    "numeric_masking": "Numbers (fill-in)",
    "temporal_masking": "Dates (fill-in)",
    "mcq": "Multiple choice",
    "two_truths_one_lie": "Spotting a false claim",
    "multihop_synthesis": "Connecting facts",
    "tiered_explanation": "Explaining a story simply",
    "qa": "Open questions",
    "unanswerable_property": "Trick questions",
    "false_premise": "Questions with a false premise",
}

VIEW_NOUN = {"answer": "answers", "article": "articles"}

# One colour per variant, the baseline first, as the page draws them.
SERIES = ("#4c6ef5", "#2f9e44", "#f08c00", "#9c36b5", "#1098ad", "#e03131")


def filename(name: str, created_at: datetime | None) -> str:
    """``<name>-search-quality-<YYYY-MM-DD-HHMM>.docx``."""
    clean = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() or "search"
    stamp = (
        created_at.astimezone(UTC).strftime("%Y-%m-%d-%H%M")
        if created_at
        else "undated"
    )
    return f"{clean}-search-quality-{stamp}.docx"


def _get(tree: Any, *path: Any) -> Any:
    for key in path:
        if not isinstance(tree, Mapping):
            return None
        tree = tree.get(str(key))
    return tree


def _pct(value: Any) -> str:
    return "—" if value is None else f"{float(value):.0%}"


def _ms(value: Any) -> str:
    return "—" if value is None else f"{float(value):,.0f} ms"


def _stamp(value: str | None) -> str:
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _label(t: Mapping[str, Any]) -> str:
    return str(t.get("title") or t.get("target") or "")


def headline_view(targets: Sequence[Mapping[str, Any]]) -> str:
    """``answer`` when any target measured a question by answer, else ``article``."""
    measured = any(
        (_get(t, "found", "by_answer", "measured") or 0) > 0 for t in targets
    )
    return "answer" if measured else "article"


def recall_at(t: Mapping[str, Any], view: str, k: int = scoring.COMPARE_K) -> Any:
    return _get(t, "found", f"by_{view}", "recall", k)


def best_target(targets: Sequence[Mapping[str, Any]], view: str) -> int | None:
    """The position of the best variant: the highest Recall@5 in ``view``, then
    the higher MRR, then the lower median latency; None with fewer than two
    measured variants."""
    scored = [
        (index, t) for index, t in enumerate(targets) if recall_at(t, view) is not None
    ]
    if len(scored) < 2:
        return None

    def key(entry: tuple[int, Mapping[str, Any]]) -> tuple[float, float, float]:
        _, t = entry
        mrr = _get(t, "found", f"by_{view}", "mrr")
        p50 = _get(t, "latency_ms", "p50")
        return (
            float(recall_at(t, view)),
            float(mrr) if mrr is not None else -1.0,
            -float(p50) if p50 is not None else float("-inf"),
        )

    return max(scored, key=key)[0]


def conclusion(targets: Sequence[Mapping[str, Any]]) -> str:
    """The report's first line: the best variant against the current one, and
    what it costs in search time."""
    view = headline_view(targets)
    noun = VIEW_NOUN[view]
    measured = [t for t in targets if recall_at(t, view) is not None]
    if not measured:
        return "No question was measured."
    if len(measured) == 1:
        t = measured[0]
        return (
            f"{_label(t)} finds {_pct(recall_at(t, view))} of {noun} in the top 5, "
            f"at {_ms(_get(t, 'latency_ms', 'p50'))} median."
        )
    best = targets[best_target(targets, view) or 0]
    base = targets[0]
    found = (
        f"{_pct(recall_at(best, view))} of {noun} in the top 5 at "
        f"{_ms(_get(best, 'latency_ms', 'p50'))} median"
    )
    if best is base:
        return f"The current search, {_label(best)}, is the best: {found}."
    if recall_at(base, view) is None:
        return (
            f"{_label(best)} is the best: {found}. The current "
            f"{_label(base)} was not measured."
        )
    gain = round((float(recall_at(best, view)) - float(recall_at(base, view))) * 100)
    text = (
        f"{_label(best)} finds {gain} points more {noun} in the top 5 than the "
        f"current {_label(base)} ({_pct(recall_at(best, view))} vs "
        f"{_pct(recall_at(base, view))}), at {_ms(_get(best, 'latency_ms', 'p50'))} "
        f"median vs {_ms(_get(base, 'latency_ms', 'p50'))}."
    )
    diff = _get(best, "vs_baseline", view, "difference")
    if (
        isinstance(diff, Mapping)
        and diff.get("low") is not None
        and float(diff["low"]) <= 0 <= float(diff["high"])
    ):
        text += " The difference is within the noise."
    return text


def recall_curves(
    session: Session, row: SearchComparison
) -> dict[str, dict[str, list[float | None]]]:
    """Per target and view, Recall@k for k = 1 … depth from the stored ranks."""
    depth = row.depth
    firsts: dict[str, dict[str, list[int | None]]] = {
        key: {view: [] for view in scoring.VIEWS} for key in row.targets
    }
    for (_, key), result in comparisons.results_of(session, row).items():
        if key not in firsts:
            continue
        ranks = scoring.ranks_of(result, depth)
        for view in scoring.VIEWS:
            if ranks.counts_in(view):
                firsts[key][view].append(ranks.first(view))
    return {
        key: {view: curve(values, depth) for view, values in views.items()}
        for key, views in firsts.items()
    }


def curve(firsts: Sequence[int | None], depth: int) -> list[float | None]:
    """Recall@k for k = 1 … depth over the first ranks; None when empty."""
    if not firsts:
        return [None] * depth
    return [
        sum(1 for r in firsts if r is not None and r <= k) / len(firsts)
        for k in range(1, depth + 1)
    ]


def _curve_png(
    series: Sequence[tuple[str, Sequence[float | None], int | None]], noun: str
) -> bytes:
    fig = charts._figure(8, extra=0.4)
    axes = fig.gca()
    for index, (name, values, marked) in enumerate(series):
        colour = SERIES[index % len(SERIES)]
        points = [(k, v) for k, v in enumerate(values, start=1) if v is not None]
        if not points:
            continue
        axes.plot(
            [k for k, _ in points],
            [v for _, v in points],
            color=colour,
            linewidth=1.4,
            label=name,
        )
        at = dict(points).get(marked) if marked else None
        if marked and at is not None:
            axes.plot([marked], [at], marker="o", color=colour, markersize=5)
    axes.set_ylim(0, 1.02)
    axes.set_xlim(1, max((len(v) for _, v, _ in series), default=20))
    axes.yaxis.set_major_formatter(lambda y, _: f"{y:.0%}")
    axes.set_xlabel("k (results read)", fontsize=7)
    charts._legend(fig, min(3, len(series)))
    charts._style(fig, f"Share of {noun} found in the first k results")
    axes.grid(axis="y", color="#dee2e6", linewidth=0.5)
    return charts._png(fig)


def _scatter_png(
    points: Sequence[tuple[str, float | None, float | None]], noun: str
) -> bytes:
    fig = charts._figure(8, extra=0.4)
    axes = fig.gca()
    for index, (name, latency, recall) in enumerate(points):
        if latency is None or recall is None:
            continue
        colour = SERIES[index % len(SERIES)]
        axes.scatter([latency], [recall], color=colour, s=36, label=name)
        axes.annotate(
            f" {name}", (latency, recall), fontsize=6.5, color="#343a40", va="center"
        )
    axes.set_ylim(0, 1.02)
    axes.set_xlim(left=0)
    axes.yaxis.set_major_formatter(lambda y, _: f"{y:.0%}")
    axes.set_xlabel("Median search time, ms", fontsize=7)
    charts._style(fig, f"{noun.capitalize()} in the top 5 against search time")
    axes.grid(axis="y", color="#dee2e6", linewidth=0.5)
    return charts._png(fig)


def _with_ci(t: Mapping[str, Any], view: str, metric: str) -> str:
    by = _get(t, "found", f"by_{view}") or {}
    value = _get(by, "recall", 5) if metric == "recall@5" else by.get("mrr")
    ci = _get(by, "ci", metric)
    if value is None:
        return "—"
    shown = _pct(value) if metric == "recall@5" else f"{float(value):.2f}"
    if not isinstance(ci, Mapping) or ci.get("low") is None:
        return shown
    if metric == "recall@5":
        return f"{shown} ({_pct(ci['low'])}–{_pct(ci['high'])})"
    return f"{shown} ({float(ci['low']):.2f}–{float(ci['high']):.2f})"


def _profile_rows(target: Mapping[str, Any]) -> list[list[str]]:
    profile = target.get("profile") or {}
    index = profile.get("index") or {}
    chunking = index.get("chunking") or {}
    search = profile.get("search") or {}
    corpus = profile.get("corpus") or {}
    settings = target.get("settings") or {}
    hybrid = search.get("hybrid")
    name = _label(target)

    def value(x: Any) -> str:
        return "—" if x is None or x == "" else str(x)

    return [
        [name, "Embedding model", value(index.get("embedding_model"))],
        [
            name,
            "Chunk size / overlap",
            f"{value(chunking.get('chunk_size'))} / "
            f"{value(chunking.get('chunk_overlap'))}",
        ],
        [name, "Hybrid search", "off" if not hybrid else value(hybrid)],
        [name, "Results by default", value(search.get("top_k_default"))],
        [
            name,
            "Similarity cut-off by default",
            value(search.get("similarity_threshold_default")),
        ],
        [name, "Passages given to the model", value(settings.get("context_docs"))],
        [name, "Articles in the dataset", value(corpus.get("documents"))],
        [name, "Search profile", value(target.get("profile_fingerprint"))[:12]],
    ]


def build(
    view: Mapping[str, Any],
    curves: Mapping[str, Mapping[str, Sequence[float | None]]],
) -> bytes:
    """The .docx of one comparison (``comparisons.view`` with its summary)."""
    summary = view.get("summary") or {}
    targets: list[Mapping[str, Any]] = list(summary.get("targets") or [])
    profiles = {t["target"]: t for t in view.get("targets") or []}
    test_set = view.get("test_set") or {}
    metric_view = headline_view(targets)
    noun = VIEW_NOUN[metric_view]
    best = best_target(targets, metric_view)

    doc = Document()
    doc.styles["Normal"].font.size = Pt(10)
    doc.add_heading(f"Search quality: {view.get('name')}", level=0)
    para(
        doc,
        f"Test set {test_set.get('name', '—')} v{test_set.get('version', '—')}, "
        f"{test_set.get('item_count', '—')} questions, searched on {len(targets)} "
        f"{'endpoint' if len(targets) == 1 else 'endpoints'}; "
        f"{_stamp(view.get('created_at'))} to {_stamp(view.get('finished_at'))}.",
    )
    para(doc, conclusion(targets), bold=True)

    def name(index: int, t: Mapping[str, Any]) -> str:
        marks = [
            mark
            for mark, on in (("current", index == 0), ("best", index == best))
            if on
        ]
        return _label(t) + (f" ({', '.join(marks)})" if marks else "")

    heading(doc, "Summary")
    table(
        doc,
        [
            "Endpoint",
            "Recall@5 by answer (95% CI)",
            "MRR by answer (95% CI)",
            "Recall@5 by article",
            "Search time p50 / p95",
            "Questions measured",
        ],
        [
            [
                name(index, t),
                _with_ci(t, "answer", "recall@5"),
                _with_ci(t, "answer", "mrr"),
                _pct(recall_at(t, "article")),
                f"{_ms(_get(t, 'latency_ms', 'p50'))} / "
                f"{_ms(_get(t, 'latency_ms', 'p95'))}",
                str(_get(t, "statuses", "measured") or 0),
            ]
            for index, t in enumerate(targets)
        ],
    )
    note(
        doc,
        "Recall@5: the share of questions whose answer passage (by answer) or "
        "source article (by article) is among the first 5 results. MRR: the mean "
        "of 1 / the rank of the first hit. Index size and memory are not measured.",
    )

    if targets:
        image(
            doc,
            _curve_png(
                [
                    (
                        _label(t),
                        (curves.get(str(t.get("target"))) or {}).get(metric_view) or [],
                        t.get("context_docs"),
                    )
                    for t in targets
                ],
                noun,
            ),
        )
        note(doc, "A dot marks the number of passages each endpoint gives the model.")
        image(
            doc,
            _scatter_png(
                [
                    (
                        _label(t),
                        _get(t, "latency_ms", "p50"),
                        recall_at(t, metric_view),
                    )
                    for t in targets
                ],
                noun,
            ),
        )

    versus = [t for t in targets[1:] if t.get("vs_baseline")]
    if versus:
        heading(doc, "Against the current search")
        table(
            doc,
            [
                "Endpoint",
                "Difference in Recall@5 (95% CI)",
                "Found only here",
                "Found only by current",
                "McNemar p",
            ],
            [
                [
                    _label(t),
                    _difference(_get(t, "vs_baseline", metric_view, "difference")),
                    str(_get(t, "vs_baseline", metric_view, "only_a") or 0),
                    str(_get(t, "vs_baseline", metric_view, "only_b") or 0),
                    _p(_get(t, "vs_baseline", metric_view, "mcnemar_p")),
                ]
                for t in versus
            ],
        )
        note(doc, f"Paired over the questions both measured, by {metric_view}.")

    kinds = _kind_rows(targets)
    if kinds:
        heading(doc, "By kind of question")
        table(doc, ["Kind", *(_label(t) for t in targets)], kinds)
        note(
            doc,
            "Recall@5 by answer, then by article. Fill-ins (names, numbers, dates) "
            "are listed first: their answer is the missing span itself.",
        )

    heading(doc, "How it was measured")
    table(doc, ["", ""], _method_rows(view, targets))
    rows = [
        row
        for t in targets
        for row in _profile_rows({**profiles.get(str(t.get("target")), {}), **t})
    ]
    if rows:
        table(doc, ["Endpoint", "Setting", "Value"], rows)
    notes = _threshold_notes(targets)
    for line in notes:
        note(doc, line)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _difference(diff: Any) -> str:
    if not isinstance(diff, Mapping) or diff.get("estimate") is None:
        return "—"
    est = round(float(diff["estimate"]) * 100)
    text = f"{est:+d} pts"
    if diff.get("low") is not None:
        text += (
            f" ({round(float(diff['low']) * 100):+d} to "
            f"{round(float(diff['high']) * 100):+d})"
        )
    return text


def _p(value: Any) -> str:
    return "—" if value is None else f"{float(value):.3f}"


def _kind_rows(targets: Sequence[Mapping[str, Any]]) -> list[list[str]]:
    kinds = sorted(
        {kind for t in targets for kind in (_get(t, "found", "by_kind") or {})},
        key=lambda k: (k not in FILL_IN_KINDS, KIND_LABEL.get(k, k)),
    )
    rows = []
    for kind in kinds:
        cells = []
        for t in targets:
            figures = _get(t, "found", "by_kind", kind)
            answer = _get(figures, "by_answer", "recall", 5)
            article = _get(figures, "by_article", "recall", 5)
            cells.append(f"{_pct(answer)} / {_pct(article)}")
        rows.append([KIND_LABEL.get(kind, kind.replace("_", " ").capitalize()), *cells])
    return rows


def _method_rows(
    view: Mapping[str, Any], targets: Sequence[Mapping[str, Any]]
) -> list[list[str]]:
    test_set = view.get("test_set") or {}
    differ = [t for t in targets if t.get("corpora_differ")]
    other = [t for t in targets if t.get("same_settings") is False]
    rows = [
        [
            "Test set",
            f"{test_set.get('name', '—')} v{test_set.get('version', '—')} "
            f"({test_set.get('item_count', '—')} questions)",
        ],
        ["Corpus", str(test_set.get("corpus") or "—")],
        ["Started", _stamp(view.get("created_at"))],
        ["Finished", _stamp(view.get("finished_at"))],
        [
            "Search",
            f"Each question searched once to depth {view.get('depth')} with no "
            "similarity cut-off",
        ],
        ["Metrics version", str(view.get("metrics_version"))],
        [
            "Corpora",
            "Differ from the current endpoint's: "
            + ", ".join(_label(t) for t in differ)
            if differ
            else "Same as the current endpoint's, or unknown",
        ],
        [
            "Search settings",
            "Differ from the current endpoint's: " + ", ".join(_label(t) for t in other)
            if other
            else "Same as the current endpoint's, or unknown",
        ],
    ]
    for t in targets:
        counts = t.get("statuses") or {}
        left = {
            "article missing": counts.get("article_missing", 0),
            "article changed": counts.get("article_changed", 0),
            "search errors": counts.get("search_error", 0),
            "not run": counts.get("not_run", 0),
        }
        kept = ", ".join(f"{n} {why}" for why, n in left.items() if n)
        rows.append(
            [
                f"Left out on {_label(t)}",
                kept or "none",
            ]
        )
    return rows


def _threshold_notes(targets: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = []
    for t in targets:
        for th in t.get("thresholds") or []:
            sources = " and ".join(
                "the benchmark's runs" if s == "benchmark" else "the Space's default"
                for s in th.get("sources") or []
            )
            lines.append(
                f"{_label(t)}: the cut-off {th.get('value')} ({sources}) would drop "
                f"{_get(th, 'cut', 'answer') or 0} answer and "
                f"{_get(th, 'cut', 'article') or 0} article hits."
            )
    return lines


def write(session: Session, row: SearchComparison) -> bytes:
    """The comparison's document."""
    return build(comparisons.view(session, row), recall_curves(session, row))
