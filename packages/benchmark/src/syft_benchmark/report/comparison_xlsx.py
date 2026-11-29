"""The Excel export of one search comparison.

Seven sheets: Comparison (what was measured and how), Summary (per target),
Thresholds, By kind, Ranks (question × target), Results (what each search
returned: the top ``RESULTS_SHOWN`` and any gold hit below them) and
Profiles. The sheets are written as the run export writes its own
(``export_xlsx``); the workbook carries question and chunk texts.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import IO, Any

from openpyxl import Workbook
from sqlalchemy.orm import Session

from syft_benchmark.control import comparisons
from syft_benchmark.db.models import Job, SearchComparison, SearchComparisonResult
from syft_benchmark.report.export_xlsx import MEDIA_TYPE, Col, _flat, _sheet
from syft_benchmark.retrieval import comparison as scoring

__all__ = ["MEDIA_TYPE", "filename", "write"]

RESULTS_SHOWN = 5

FIELD_COLS = (Col("Field", 34), Col("Value", 70, long=True))


def filename(name: str, created_at: datetime | None) -> str:
    """``<name>-comparison-<YYYY-MM-DD-HHMM>.xlsx``."""
    clean = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() or "search"
    stamp = (
        created_at.astimezone(UTC).strftime("%Y-%m-%d-%H%M")
        if created_at
        else "undated"
    )
    return f"{clean}-comparison-{stamp}.xlsx"


def _get(tree: Any, *path: Any) -> Any:
    for key in path:
        if not isinstance(tree, dict):
            return None
        tree = tree.get(str(key))
    return tree


def _comparison_rows(view: dict[str, Any], job: Job | None) -> list[list[Any]]:
    test_set = view.get("test_set") or {}
    rows: list[list[Any]] = [
        ["Name", view["name"]],
        ["Notes", view["notes"]],
        ["Id", view["id"]],
        ["Test set", f"{test_set.get('name')} v{test_set.get('version')}"],
        ["Test set id", test_set.get("id")],
        ["Test set digest", test_set.get("digest")],
        ["Items", test_set.get("item_count")],
        ["Targets (baseline first)", ", ".join(t["target"] for t in view["targets"])],
        ["Depth", view["depth"]],
        ["Metrics version", view["metrics_version"]],
        ["Created", view["created_at"]],
        ["Finished", view["finished_at"]],
        [
            "Threshold",
            "Searched at similarity_threshold 0 so every search reaches the "
            "depth; Thresholds shows what each target's configured threshold "
            "would have cut",
        ],
    ]
    for key, value in (view.get("query") or {}).items():
        rows.append([f"query.{key}", value])
    if job is not None:
        rows += [["Job", job.id], ["Job state", job.state], ["Job error", job.error]]
    return rows


SUMMARY_COLS = (
    Col("Target", 24),
    Col("Baseline"),
    Col("Endpoint mode"),
    Col("Measured"),
    Col("Search errors"),
    Col("Article missing"),
    Col("Article changed"),
    Col("Control"),
    Col("Not run"),
    Col("No passage"),
    *(Col(f"Article R@{k}") for k in (1, 3, 5, 10, 20)),
    Col("Article R@5 low"),
    Col("Article R@5 high"),
    Col("Article MRR"),
    *(Col(f"Answer R@{k}") for k in (1, 3, 5, 10, 20)),
    Col("Answer R@5 low"),
    Col("Answer R@5 high"),
    Col("Answer MRR"),
    Col("Answer nDCG@5"),
    Col("Shown (context_docs)"),
    Col("Shown article recall"),
    Col("Shown answer recall"),
    Col("Latency mean ms"),
    Col("Latency p50 ms"),
    Col("Latency p95 ms"),
    Col("Article ΔR@5 vs baseline"),
    Col("Article Δ low"),
    Col("Article Δ high"),
    Col("Article McNemar p"),
    Col("Answer ΔR@5 vs baseline"),
    Col("Answer Δ low"),
    Col("Answer Δ high"),
    Col("Answer McNemar p"),
    Col("Corpora differ"),
    Col("Same settings"),
    Col("Profile fingerprint", 24),
    Col("Settings fingerprint", 24),
    Col("Profile error", 40, long=True),
    Col("Error", 40, long=True),
)


def _summary_cells(t: dict[str, Any]) -> list[Any]:
    found = t.get("found") or {}
    shown = t.get("shown") or {}
    counts = t.get("statuses") or {}
    latency = t.get("latency_ms") or {}
    cd = t.get("context_docs")

    def view_cells(view: str) -> list[Any]:
        by = found.get(f"by_{view}") or {}
        ci = _get(by, "ci", "recall@5") or {}
        return [
            *(_get(by, "recall", k) for k in (1, 3, 5, 10, 20)),
            ci.get("low"),
            ci.get("high"),
            by.get("mrr"),
        ]

    def versus(view: str) -> list[Any]:
        paired = _get(t, "vs_baseline", view) or {}
        diff = paired.get("difference") or {}
        return [
            diff.get("estimate"),
            diff.get("low"),
            diff.get("high"),
            paired.get("mcnemar_p"),
        ]

    return [
        t.get("target"),
        t.get("baseline"),
        t.get("endpoint_mode"),
        counts.get("measured"),
        counts.get("search_error"),
        counts.get("article_missing"),
        counts.get("article_changed"),
        counts.get("control"),
        counts.get("not_run"),
        found.get("no_passage"),
        *view_cells("article"),
        *view_cells("answer"),
        _get(found, "by_answer", "ndcg", 5),
        cd,
        _get(shown, "by_article", "recall", cd) if cd else None,
        _get(shown, "by_answer", "recall", cd) if cd else None,
        latency.get("mean"),
        latency.get("p50"),
        latency.get("p95"),
        *versus("article"),
        *versus("answer"),
        t.get("corpora_differ"),
        t.get("same_settings"),
        t.get("profile_fingerprint"),
        t.get("settings_fingerprint"),
        t.get("profile_error"),
        t.get("error"),
    ]


THRESHOLD_COLS = (
    Col("Target", 24),
    Col("Threshold"),
    Col("Sources", 24),
    Col("Article hits cut"),
    Col("Answer hits cut"),
    Col("Article R@5"),
    Col("Answer R@5"),
    Col("Article MRR"),
    Col("Answer MRR"),
)


def _threshold_rows(summary: dict[str, Any]) -> list[list[Any]]:
    rows = []
    for t in summary.get("targets") or []:
        for th in t.get("thresholds") or []:
            rows.append(
                [
                    t.get("target"),
                    th.get("value"),
                    ", ".join(th.get("sources") or []),
                    _get(th, "cut", "article"),
                    _get(th, "cut", "answer"),
                    _get(th, "recall", "article", 5),
                    _get(th, "recall", "answer", 5),
                    _get(th, "mrr", "article"),
                    _get(th, "mrr", "answer"),
                ]
            )
    return rows


KIND_COLS = (
    Col("Target", 24),
    Col("Kind", 28),
    Col("Article measured"),
    Col("Article R@5"),
    Col("Article MRR"),
    Col("Answer measured"),
    Col("Answer R@5"),
    Col("Answer MRR"),
)


def _kind_rows(summary: dict[str, Any]) -> list[list[Any]]:
    rows = []
    for t in summary.get("targets") or []:
        for kind, figures in sorted((_get(t, "found", "by_kind") or {}).items()):
            rows.append(
                [
                    t.get("target"),
                    kind,
                    _get(figures, "by_article", "measured"),
                    _get(figures, "by_article", "recall", 5),
                    _get(figures, "by_article", "mrr"),
                    _get(figures, "by_answer", "measured"),
                    _get(figures, "by_answer", "recall", 5),
                    _get(figures, "by_answer", "mrr"),
                ]
            )
    return rows


_LABELS = {
    "search_error": "error",
    "article_missing": "missing",
    "article_changed": "changed",
    scoring.CONTROL: "control",
}


def _rank_label(result: SearchComparisonResult | None, view: str) -> Any:
    if result is None:
        return "not run"
    if result.status in _LABELS:
        return _LABELS[result.status]
    if view == "answer" and result.answer_ranks is None:
        return "no passage"
    first = result.first_article if view == "article" else result.first_answer
    return first if first is not None else "miss"


def _results_rows(
    items: list[Any],
    found: dict[tuple[int, str], SearchComparisonResult],
    targets: list[str],
) -> list[list[Any]]:
    rows = []
    for item in items:
        for key in targets:
            result = found.get((item.position, key))
            if result is None or not result.results:
                continue
            article = set(result.article_ranks or [])
            answer = set(result.answer_ranks or [])
            for rank, hit in enumerate(result.results, start=1):
                if rank > RESULTS_SHOWN and rank not in article | answer:
                    continue
                rows.append(
                    [
                        key,
                        item.position,
                        item.kind,
                        item.question,
                        rank,
                        hit.get("file_name"),
                        hit.get("chunk_id"),
                        hit.get("score"),
                        rank in article,
                        rank in answer,
                        hit.get("text"),
                    ]
                )
    return rows


RESULT_COLS = (
    Col("Target", 24),
    Col("Item"),
    Col("Kind", 24),
    Col("Question", 50, long=True),
    Col("Rank"),
    Col("File", 34),
    Col("Chunk id", 30),
    Col("Score"),
    Col("Gold article"),
    Col("Gold answer"),
    Col("Text", 80, long=True),
)

PROFILE_COLS = (Col("Target", 24), Col("Field", 44), Col("Value", 60, long=True))


def write(session: Session, row: SearchComparison, out: IO[bytes] | str) -> None:
    """Write the comparison's workbook to ``out`` (a path or a binary file)."""
    view = comparisons.view(session, row)
    summary = view.get("summary") or {}
    job = session.get(Job, row.job_id) if row.job_id else None
    wb = Workbook(write_only=True)
    _sheet(wb, "Comparison", FIELD_COLS, _comparison_rows(view, job))
    _sheet(
        wb,
        "Summary",
        SUMMARY_COLS,
        [_summary_cells(t) for t in summary.get("targets") or []],
    )
    _sheet(wb, "Thresholds", THRESHOLD_COLS, _threshold_rows(summary))
    _sheet(wb, "By kind", KIND_COLS, _kind_rows(summary))

    items = comparisons.items_of(session, row)
    found = comparisons.results_of(session, row)
    targets = list(row.targets)
    rank_cols = (
        Col("Item"),
        Col("Qa id", 30),
        Col("Kind", 24),
        Col("Control"),
        Col("Gold level"),
        Col("Gold files", 34),
        Col("Question", 50, long=True),
        *(Col(f"{key}: {view}", 16) for key in targets for view in scoring.VIEWS),
    )
    _sheet(
        wb,
        "Ranks",
        rank_cols,
        [
            [
                item.position,
                item.qa_id,
                item.kind,
                item.control,
                item.gold_level,
                ", ".join(name for name, _ in scoring.gold_articles(item.gold)),
                item.question,
                *(
                    _rank_label(found.get((item.position, key)), view)
                    for key in targets
                    for view in scoring.VIEWS
                ),
            ]
            for item in items
        ],
    )
    _sheet(wb, "Results", RESULT_COLS, _results_rows(items, found, targets))
    del found

    profile_rows: list[list[Any]] = []
    for target in comparisons.profiles(session, row):
        flat: list[list[Any]] = []
        if target.profile:
            _flat("", target.profile, flat)
        if target.settings:
            _flat("settings", target.settings, flat)
        profile_rows.extend([target.target, field, value] for field, value in flat)
    _sheet(wb, "Profiles", PROFILE_COLS, profile_rows)
    wb.save(out)
