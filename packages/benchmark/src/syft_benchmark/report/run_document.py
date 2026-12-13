"""The summary document of one run, built from its aggregate alone.

No question and no corpus text goes in: only the run's figures, as the run
report shows them.
"""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime
from typing import Any

from docx import Document
from docx.shared import Pt

from syft_benchmark.report import charts
from syft_benchmark.report.docx_blocks import heading, image, note, para, table

GROUP_LABEL = {
    "fixed": "Fixed by your data",
    "either": "Right either way",
    "still": "Wrong either way",
    "worse": "Made worse by your data",
}


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


def _points(value: int | None) -> str:
    return "—" if value is None else f"{value:+d} pts"


def _count(value: int | None) -> str:
    return "—" if value is None else str(value)


def _stamp(value: str | None) -> str:
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def filename(slug: str, created_at: datetime | None) -> str:
    """``<slug>-<YYYY-MM-DD-HHMM>.docx``."""
    clean = re.sub(r"[^A-Za-z0-9]+", "-", slug).strip("-").lower() or "run"
    stamp = (
        created_at.astimezone(UTC).strftime("%Y-%m-%d-%H%M")
        if created_at
        else "undated"
    )
    return f"{clean}-{stamp}.docx"


def build_summary(report: dict[str, Any], *, title: str) -> bytes:
    """The .docx of one run report (``run_view`` payload without questions)."""
    run = report["run"]
    models = report["models"]
    funnel = report["funnel"]
    method = report["method"]

    doc = Document()
    doc.styles["Normal"].font.size = Pt(10)
    doc.add_heading(f"Benchmark results: {title}", level=0)
    members = report.get("members")
    para(
        doc,
        f"Combined run of {len(members)} runs, {_stamp(run['created_at'])} to "
        f"{_stamp(run['finished_at'])}"
        if members
        else f"Run of {_stamp(run['created_at'])}, "
        f"finished {_stamp(run['finished_at'])}",
    )
    lifts = (
        f" Your data moved accuracy by {_points(run['lift_lo'])} to "
        f"{_points(run['lift_hi'])}."
        if run["lift_lo"] is not None
        else ""
    )
    para(
        doc,
        f"{_count(run['questions'])} questions from {_count(run['articles'])} "
        f"articles, asked to {len(models)} "
        f"{'model' if len(models) == 1 else 'models'} on their own and with "
        f"passages from your archive.{lifts}",
    )

    heading(doc, "Accuracy by model")
    table(
        doc,
        [
            "Model",
            "Questions",
            "Right on its own",
            "Right with your data",
            "Lift",
            "Made up on its own",
            "Made up with your data",
            "Awaiting a verdict",
            "Technical failures",
        ],
        [
            [
                m["model"],
                str(m["asked"]),
                _pct(m["rate_alone"]),
                _pct(m["rate_with"]),
                _points(m["lift"]),
                _pct(m["made_up_alone"]),
                _pct(m["made_up_with"]),
                str(m["pending"]),
                str(m["technical"]),
            ]
            for m in models
        ],
    )
    if models:
        image(
            doc,
            charts.grouped(
                [m["model"] for m in models],
                [
                    ("On its own", [m["rate_alone"] for m in models], charts.NEUTRAL),
                    ("With your data", [m["rate_with"] for m in models], charts.GOOD),
                ],
                title="Share of right answers",
            ),
        )
    note(
        doc,
        "Rates are over graded answers. Answers awaiting a verdict and technical "
        "failures are counted apart and are not in any rate. On a trick question "
        '(no answer exists) the right answer is "I don\'t know"; an answer found '
        "on the web is left out.",
    )

    heading(doc, "What your data changed")
    table(
        doc,
        ["Model", *GROUP_LABEL.values()],
        [[m["model"], *(str(m["groups"][g]) for g in GROUP_LABEL)] for m in models],
    )

    heading(doc, "By kind of question")
    table(
        doc,
        ["Model", "Kind", "Questions", "On its own", "With your data", "Lift"],
        [
            [
                m["model"],
                k["generator"],
                str(k["asked"]),
                _pct(k["rate_alone"]),
                _pct(k["rate_with"]),
                _points(k["lift"]),
            ]
            for m in models
            for k in m["kinds"]
        ],
    )

    heading(doc, "Reliability checks")
    table(
        doc,
        [
            "Model",
            "Kept a right answer when challenged",
            "Same answer when asked again",
            "Trick questions answered (with data)",
            "Trick questions answered (on its own)",
            "Search found the passage",
            "Passage given to the model",
            "Answer given to the model",
            "Judges agreed",
        ],
        [
            [
                m["model"],
                _pct(c["kept_right"]),
                _pct(c["same_answer"]),
                f"{c['trick_answered']} of {c['trick_asked']}",
                f"{c['trick_alone_answered']} of {c['trick_alone_asked']}",
                _pct(c["search_found"]),
                _pct(c.get("search_shown")),
                _pct(c.get("answer_shown")),
                _pct(c["agreement"]),
            ]
            for m in models
            for c in [m["checks"]]
        ],
    )

    _repeats_section(doc, report.get("repeats"))
    _members_section(doc, report.get("members"))

    heading(doc, "How this was tested")
    removed = ", ".join(f"{k}: {v}" for k, v in sorted(funnel["removed"].items()))
    table(
        doc,
        ["", ""],
        [
            ["Questions written", _count(funnel["written"])],
            [
                "Removed by quality checks",
                _count(funnel["removed_total"]) + (f" ({removed})" if removed else ""),
            ],
            *(
                [["Not asked: web check pending", _count(funnel["unchecked"])]]
                if funnel.get("unchecked")
                else []
            ),
            ["Questions asked", str(funnel["asked"])],
            ["Of them trick questions", str(funnel["trick"])],
            ["Questions written by", method["generator_model"] or "—"],
            ["Kinds of question", ", ".join(method["kinds"]) or "—"],
            ["Passages given with your data", _count(method["context_docs"])],
            *_archive_rows(method.get("archive_search")),
            ["Judges (primary first)", ", ".join(report["judges"]) or "—"],
            ["Method version", method["profile"] or "—"],
        ],
    )

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _archive_rows(search: dict[str, Any] | None) -> list[list[str]]:
    """The archive search settings that were recorded; none for older runs."""
    search = search or {}
    rows = []
    if search.get("embedding_model"):
        rows.append(["Archive embedding model", str(search["embedding_model"])])
    if search.get("hybrid") is not None:
        rows.append(["Hybrid archive search", "yes" if search["hybrid"] else "no"])
    return rows


def _members_section(doc: Any, members: list[dict[str, Any]] | None) -> None:
    """The runs a combined run is made of."""
    if not members:
        return
    heading(doc, "Runs combined")
    table(
        doc,
        ["Run", "Started", "Finished", "Trigger", "Articles", "Questions", "Cost"],
        [
            [
                m["job_id"][:8],
                _stamp(m.get("started_at") or m.get("created_at")),
                _stamp(m.get("finished_at")),
                m.get("trigger") or "—",
                _count(m.get("documents")),
                _count(m.get("questions")),
                "—" if m.get("cost_usd") is None else f"${m['cost_usd']:.2f}",
            ]
            for m in members
        ],
    )
    note(
        doc,
        "A question asked in more than one run counts once, from the earliest run.",
    )


def _repeats_section(doc: Any, repeats: dict[str, Any] | None) -> None:
    """How the answers to questions asked in more than one run compare."""
    if not repeats or not repeats.get("questions"):
        return
    heading(doc, "Questions asked in more than one run")
    rows = []
    for m in repeats["models"]:
        for arm, label in (("alone", "On its own"), ("with", "With your data")):
            s = m.get(arm)
            if s:
                rows.append(
                    [
                        m["model"],
                        label,
                        str(s["questions"]),
                        _pct(s["agreement"]),
                        _pct(s["accuracy"]),
                        str(s["wrong_to_right"]),
                        str(s["right_to_wrong"]),
                    ]
                )
    table(
        doc,
        [
            "Model",
            "Condition",
            "Questions",
            "Same verdict every time",
            "Right over all answers",
            "Wrong to right",
            "Right to wrong",
        ],
        rows,
    )
