"""The search comparison's report document: the winner it names, the curve it
draws, and that it carries figures only."""

from __future__ import annotations

import io
from typing import Any

from docx import Document as read_docx

from syft_benchmark.report import comparison_document as doc


def _interval(value: float) -> dict[str, float]:
    return {"estimate": value, "low": value - 0.1, "high": value + 0.1}


def _target(
    key: str,
    answer: float | None,
    *,
    mrr: float = 0.5,
    p50: float = 80.0,
    article: float = 0.9,
    position: int = 0,
    diff: tuple[float, float, float] | None = None,
) -> dict[str, Any]:
    by_answer: dict[str, Any] = {
        "measured": 0 if answer is None else 40,
        "recall": {"1": None, "5": answer},
        "mrr": None if answer is None else mrr,
        "ci": (
            {}
            if answer is None
            else {
                "recall@5": _interval(answer),
                "mrr": _interval(mrr),
            }
        ),
    }
    return {
        "target": key,
        "title": key.upper(),
        "position": position,
        "baseline": position == 0,
        "statuses": {"measured": 40, "article_missing": 2, "not_run": 0},
        "latency_ms": {"n": 40, "p50": p50, "p95": p50 * 2},
        "context_docs": 5,
        "found": {
            "by_answer": by_answer,
            "by_article": {"measured": 42, "recall": {"5": article}, "mrr": 0.7},
            "by_kind": {
                "qa": {
                    "by_answer": {"recall": {"5": answer}},
                    "by_article": {"recall": {"5": article}},
                },
                "numeric_masking": {
                    "by_answer": {"recall": {"5": 0.5}},
                    "by_article": {"recall": {"5": 0.6}},
                },
            },
        },
        "thresholds": [
            {
                "value": 0.5,
                "sources": ["space_default"],
                "cut": {"article": 3, "answer": 2},
            }
        ],
        "corpora_differ": None if position == 0 else False,
        "same_settings": None if position == 0 else False,
        "vs_baseline": (
            None
            if position == 0 or diff is None
            else {
                "answer": {
                    "difference": dict(
                        zip(("estimate", "low", "high"), diff, strict=True)
                    ),
                    "only_a": 6,
                    "only_b": 1,
                    "mcnemar_p": 0.06,
                }
            }
        ),
    }


def test_the_best_is_the_highest_recall_then_mrr_then_the_faster() -> None:
    targets = [
        _target("a", 0.6, mrr=0.4, p50=50),
        _target("b", 0.7, mrr=0.4, p50=90, position=1),
        _target("c", 0.7, mrr=0.4, p50=60, position=2),
    ]
    assert doc.best_target(targets, "answer") == 2
    targets[1]["found"]["by_answer"]["mrr"] = 0.6
    assert doc.best_target(targets, "answer") == 1
    assert doc.best_target(targets[:1], "answer") is None


def test_the_headline_falls_back_to_the_article_view() -> None:
    assert doc.headline_view([_target("a", None), _target("b", None, position=1)]) == (
        "article"
    )
    assert doc.headline_view([_target("a", None), _target("b", 0.4, position=1)]) == (
        "answer"
    )


def test_the_conclusion_names_the_gain_the_cost_and_the_noise() -> None:
    better = [
        _target("a", 0.6, p50=50),
        _target("b", 0.72, p50=120, position=1, diff=(0.12, 0.02, 0.22)),
    ]
    assert doc.conclusion(better) == (
        "B finds 12 points more answers in the top 5 than the current A "
        "(72% vs 60%), at 120 ms median vs 50 ms."
    )
    noisy = [
        _target("a", 0.6, p50=50),
        _target("b", 0.65, p50=120, position=1, diff=(0.05, -0.03, 0.13)),
    ]
    assert doc.conclusion(noisy).endswith("The difference is within the noise.")
    current = [_target("a", 0.8), _target("b", 0.6, position=1)]
    assert doc.conclusion(current).startswith("The current search, A, is the best")
    assert doc.conclusion([]) == "No question was measured."


def test_the_curve_counts_first_ranks_within_each_depth() -> None:
    assert doc.curve([1, 3, None, 20], 4) == [0.25, 0.25, 0.5, 0.5]
    assert doc.curve([], 3) == [None, None, None]


def test_the_document_carries_the_blocks_and_no_texts() -> None:
    view = {
        "id": "c1",
        "name": "kb v1",
        "test_set": {"name": "kb", "version": 1, "item_count": 44, "corpus": "news"},
        "targets": [
            {
                "target": "a",
                "profile": {
                    "index": {
                        "embedding_model": "multilingual-e5-large",
                        "chunking": {"chunk_size": 256, "chunk_overlap": 32},
                    },
                    "search": {"top_k_default": 5, "hybrid": None},
                    "corpus": {"documents": 360},
                },
                "profile_fingerprint": "abcdef0123456789",
                "settings": {"context_docs": 5},
            },
            {"target": "b", "profile": None, "settings": {}},
        ],
        "depth": 20,
        "metrics_version": 1,
        "created_at": "2026-11-20T10:00:00+00:00",
        "finished_at": "2026-11-20T10:05:00+00:00",
        "summary": {
            "targets": [
                _target("a", 0.6),
                _target("b", 0.72, position=1, diff=(0.12, 0.02, 0.22)),
            ]
        },
    }
    curves: dict[str, dict[str, list[float | None]]] = {
        "a": {"answer": [0.2 + k / 40 for k in range(20)], "article": [None] * 20},
        "b": {"answer": [0.3 + k / 40 for k in range(20)], "article": [None] * 20},
    }

    built = read_docx(io.BytesIO(doc.build(view, curves)))

    text = "\n".join(p.text for p in built.paragraphs)
    cells = "\n".join(
        cell.text for table in built.tables for row in table.rows for cell in row.cells
    )
    assert "Search quality: kb v1" in text
    assert "B finds 12 points more answers in the top 5" in text
    for title in (
        "Summary",
        "Against the current search",
        "By kind of question",
        "How it was measured",
    ):
        assert title in text
    assert "A (current)" in cells and "B (best)" in cells
    assert "60% (50%–70%)" in cells
    assert "multilingual-e5-large" in cells and "256 / 32" in cells
    assert "kb v1 (44 questions)" in cells
    # Fill-ins first.
    kinds = [row.cells[0].text for row in built.tables[2].rows[1:]]
    assert kinds == ["Numbers (fill-in)", "Open questions"]
    assert "cut-off 0.5 (the Space's default) would drop 2 answer" in text
    assert len(built.inline_shapes) == 2


def test_the_file_name_is_safe_and_dated() -> None:
    name = doc.filename("kb v1 / trial", None)
    assert name == "kb-v1-trial-search-quality-undated.docx"
