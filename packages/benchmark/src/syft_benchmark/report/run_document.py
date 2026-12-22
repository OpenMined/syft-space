"""The summary document of one run, built from its aggregate alone.

It is made for presentations and reports: figures, charts and short plain
text. No question, answer or corpus text goes in: only the run's figures, as
the run report shows them.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from statistics import mean
from typing import Any

from docx import Document

from syft_benchmark.generation import material
from syft_benchmark.report import charts
from syft_benchmark.report.docx_blocks import (
    clean_table,
    heading,
    image,
    lead,
    muted,
    note,
    para,
    set_look,
    tiles,
)

GROUP_LABEL = {
    "fixed": "Fixed by your data",
    "either": "Right either way",
    "still": "Wrong either way",
    "worse": "Made worse by your data",
}

# How the report names each kind of question (the setup page's names).
KIND_LABEL = {
    "named_entity_masking": "Names",
    "numeric_masking": "Numbers",
    "temporal_masking": "Dates",
    "mcq": "Multiple choice",
    "two_truths_one_lie": "Spotting a false claim",
    "multihop_synthesis": "Connecting facts",
    "tiered_explanation": "Explaining a story simply",
    "qa": "Open questions",
    "unanswerable_property": "Trick questions",
    "false_premise": "Questions with a false premise",
}

_MODEL_NAME = {"google/gemini-3.1-pro-preview": "Gemini 3.1 Pro"}
_UPPER = {"gpt", "glm", "ai"}
_CHART_WIDTH = 6.3


# Formatting ---------------------------------------------------------------


def plural(n: int, one: str) -> str:
    """ "1 run", "3 runs"."""
    return f"{n} {one}" if n == 1 else f"{n} {one}s"


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


def _signed(value: float | None) -> str:
    """Whole points, signed: ``+22``, ``−5``, ``0``."""
    if value is None:
        return "—"
    n = round(value)
    return f"+{n}" if n > 0 else ("0" if n == 0 else f"\u2212{-n}")


def _points(value: float | None) -> str:
    return "—" if value is None else f"{_signed(value)} points"


def _bare(value: float) -> str:
    """Whole points, signed only when negative: ``15``, ``−3``."""
    n = round(value)
    return str(n) if n >= 0 else f"\u2212{-n}"


def _count(value: int | None) -> str:
    return "—" if value is None else f"{value:,}"


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)


def _day(value: str | None) -> str:
    """``1 Dec 2026``."""
    parsed = _parse(value)
    return "—" if parsed is None else f"{parsed.day} {parsed.strftime('%b %Y')}"


def _stamp(value: str | None) -> str:
    """``1 Dec 2026, 06:00 UTC``."""
    parsed = _parse(value)
    return "—" if parsed is None else f"{_day(value)}, {parsed:%H:%M} UTC"


def model_name(model_id: str) -> str:
    """A model's display name made from its id, as the run report shows it:
    ``anthropic/claude-opus-4.8`` → ``Claude Opus 4.8``."""
    bare = model_id.lstrip("~")
    if bare in _MODEL_NAME:
        return _MODEL_NAME[bare]
    tokens = [
        part
        for token in re.split(r"[-_\s]+", bare[bare.rfind("/") + 1 :])
        if token and token not in ("preview", "latest")
        for part in re.sub(r"^([a-z]{2,})(\d)", r"\1 \2", token, flags=re.I).split()
    ]
    if not tokens:
        return bare

    def word(token: str) -> str:
        if token.lower() in _UPPER or re.fullmatch(r"\d+(\.\d+)?[bkm]", token, re.I):
            return token.upper()
        return token[:1].upper() + token[1:]

    if tokens[0].lower() == "gpt" and len(tokens) > 1:
        return " ".join([f"GPT-{tokens[1]}", *(word(t) for t in tokens[2:])])
    return " ".join(word(t) for t in tokens)


def kind_label(generator: str) -> str:
    return KIND_LABEL.get(generator) or generator.replace("_", " ").capitalize()


def material_label(code: str) -> str:
    if not code or code == material.UNKNOWN:
        return "Not named"
    text = material.label(code)
    return text[:1].upper() + text[1:]


def filename(slug: str, created_at: datetime | None) -> str:
    """``<slug>-<YYYY-MM-DD-HHMM>.docx``."""
    clean = re.sub(r"[^A-Za-z0-9]+", "-", slug).strip("-").lower() or "run"
    stamp = (
        created_at.astimezone(UTC).strftime("%Y-%m-%d-%H%M")
        if created_at
        else "undated"
    )
    return f"{clean}-{stamp}.docx"


# Figures ------------------------------------------------------------------


def _range(row: dict[str, Any]) -> tuple[float, float] | None:
    """The likely range of a lift, in points; None where not computed."""
    low, high = row.get("lift_low"), row.get("lift_high")
    if low is None or high is None:
        return None
    return float(low), float(high)


def _likely(row: dict[str, Any]) -> str:
    span = _range(row)
    return f" (likely {_bare(span[0])} to {_bare(span[1])})" if span else ""


def _graded(models: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Models with a rate in both conditions."""
    return [
        m for m in models if m["rate_alone"] is not None and m["rate_with"] is not None
    ]


def _averages(models: Sequence[dict[str, Any]]) -> tuple[int, int] | None:
    """Whole-percent average shares of right answers over the graded models:
    (on their own, with your data)."""
    graded = _graded(models)
    if not graded:
        return None
    return (
        round(mean(m["rate_alone"] for m in graded) * 100),
        round(mean(m["rate_with"] for m in graded) * 100),
    )


def _best(models: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The model with the largest lift; ties by accuracy with your data."""
    return max(
        (m for m in models if m["lift"] is not None),
        key=lambda m: (m["lift"], m["rate_with"] or 0),
        default=None,
    )


def headline(report: dict[str, Any]) -> str | None:
    """The plain sentence the document opens with; None when no model was
    graded in both conditions."""
    graded = _graded(report["models"])
    averages = _averages(graded)
    if averages is None:
        return None
    alone, with_ = averages
    gain = with_ - alone
    tail = (
        f"{gain} points more"
        if gain > 0
        else (f"{-gain} points fewer" if gain < 0 else "no change")
    )
    if len(graded) == 1:
        only = graded[0]
        return (
            f"With your data, {model_name(only['model'])} answered {with_}% of "
            f"questions correctly, against {alone}% on its own: {tail}"
            f"{_likely(only)}."
        )
    text = (
        f"With your data, the {len(graded)} models answered {with_}% of questions "
        f"correctly on average, against {alone}% on their own: {tail}."
    )
    best = _best(graded)
    if best is not None:
        text += (
            f" The biggest gain: {model_name(best['model'])}, "
            f"{_points(best['lift'])}{_likely(best)}."
        )
    return text


def _key_figures(report: dict[str, Any]) -> list[tuple[str, str, str]]:
    models = report["models"]
    figures = [
        (_count(report["funnel"]["asked"]), "Questions asked", "to each model"),
        (str(len(models)), "Model tested" if len(models) == 1 else "Models tested", ""),
    ]
    averages = _averages(models)
    figures.append(
        (
            _signed(averages[1] - averages[0]) if averages else "—",
            "Average lift" if len(models) > 1 else "Lift",
            "points with your data",
        )
    )
    best = _best(models)
    if best is not None and len(models) > 1:
        figures.append((_signed(best["lift"]), "Best lift", model_name(best["model"])))
    return figures


def _kind_rows(models: Sequence[dict[str, Any]]) -> list[tuple[str, float, float]]:
    """Per kind, the average share of right answers over the models graded
    on it: (kind, on their own, with your data), in the report's order."""
    order: list[str] = []
    alone: dict[str, list[float]] = {}
    with_: dict[str, list[float]] = {}
    for m in models:
        for k in m.get("kinds") or []:
            gen = k["generator"]
            if gen not in order:
                order.append(gen)
            if k["rate_alone"] is not None and k["rate_with"] is not None:
                alone.setdefault(gen, []).append(k["rate_alone"])
                with_.setdefault(gen, []).append(k["rate_with"])
    return [(g, mean(alone[g]), mean(with_[g])) for g in order if g in alone]


def _material_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Material types with answers graded in both conditions; none when no
    type was named."""
    rows = [
        r
        for r in report.get("materials") or []
        if r.get("asked") and r["rate_alone"] is not None and r["rate_with"] is not None
    ]
    if all(r["material_type"] == material.UNKNOWN for r in rows):
        return []
    return rows


# Text under the charts ----------------------------------------------------


def _accuracy_text(models: Sequence[dict[str, Any]]) -> str:
    graded = _graded(models)
    if not graded:
        return "No model had answers graded in both conditions."
    better = sum(1 for m in graded if m["rate_with"] > m["rate_alone"])
    if len(graded) == 1:
        return (
            "It answered more questions correctly with your data."
            if better
            else "It did not answer more questions correctly with your data."
        )
    first = (
        "Every model answered more questions correctly with your data."
        if better == len(graded)
        else f"{better} of {len(graded)} models answered more questions "
        "correctly with your data."
    )
    top = max(graded, key=lambda m: m["rate_with"])
    return (
        f"{first} {model_name(top['model'])} was the most accurate with your "
        f"data, at {_pct(top['rate_with'])}."
    )


def _lift_text(models: Sequence[dict[str, Any]]) -> str:
    lifted = [m for m in models if m["lift"] is not None]
    if not lifted:
        return "No lift could be measured."
    low = min(m["lift"] for m in lifted)
    high = max(m["lift"] for m in lifted)
    first = (
        f"Your data added {_bare(low)} points."
        if low == high
        else f"Your data added {_bare(low)} to {_bare(high)} points, depending on "
        "the model."
    )
    spans = [s for s in (_range(m) for m in lifted) if s is not None]
    if not spans:
        return first
    sure = sum(1 for s in spans if s[0] > 0)
    if sure == len(spans):
        second = (
            "Every range lies above zero: the gain is not down to chance."
            if len(spans) > 1
            else "The range lies above zero: the gain is not down to chance."
        )
    elif sure:
        second = (
            f"For {sure} of {len(spans)} models the range lies above zero: their "
            "gain is not down to chance."
        )
    else:
        second = "The ranges reach zero: more questions are needed to be sure."
    return (
        f"{first} The thin line on a bar is the likely range, given the number "
        f"of questions. {second}"
    )


def _changes_text(models: Sequence[dict[str, Any]]) -> str:
    fixed = sum(m["groups"].get("fixed", 0) for m in models)
    worse = sum(m["groups"].get("worse", 0) for m in models)
    still = sum(m["groups"].get("still", 0) for m in models)
    text = (
        f"Across all models, your data turned {fixed:,} wrong answers into right "
        f"ones and {worse:,} right answers into wrong ones."
    )
    if still:
        text += f" {still:,} answers were wrong either way."
    return text


def _spread_text(rows: Sequence[tuple[str, float, float]]) -> str:
    """Where the data helped most and least; ``rows`` are (label, alone, with)."""
    if not rows:
        return ""

    def gain(row: tuple[str, float, float]) -> int:
        return round(row[2] * 100) - round(row[1] * 100)

    ranked = sorted(rows, key=gain, reverse=True)
    top = ranked[0]
    if len(ranked) == 1:
        return f"Lift: {_points(gain(top))}."
    low = ranked[-1]
    return (
        f"Largest lift: {top[0]}, {_points(gain(top))}. "
        f"Smallest: {low[0]}, {_points(gain(low))}."
    )


# The document -------------------------------------------------------------


def build_summary(report: dict[str, Any], *, title: str) -> bytes:
    """The .docx of one run report (``run_view`` payload without questions)."""
    run = report["run"]
    models = report["models"]
    members = report.get("members")

    doc = Document()
    set_look(doc)
    doc.add_heading(f"Benchmark results: {title}", level=0)
    muted(
        doc,
        f"Combined run of {plural(len(members), 'run')}, "
        f"{_stamp(run['created_at'])} to {_stamp(run['finished_at'])}"
        if members
        else f"Run of {_stamp(run['created_at'])}",
    )
    sentence = headline(report)
    if sentence:
        lead(doc, sentence)
    tiles(doc, _key_figures(report))

    if models:
        _accuracy_section(doc, models)
        _lift_section(doc, models)
        _changes_section(doc, models)
        _kinds_section(doc, models)
        _materials_section(doc, report)
        _checks_section(doc, models)
    else:
        para(doc, "No model was asked in this run.")
    _how_tested(doc, report)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _names(models: Sequence[dict[str, Any]]) -> list[str]:
    return [model_name(m["model"]) for m in models]


def _accuracy_section(doc: Any, models: Sequence[dict[str, Any]]) -> None:
    heading(doc, "Accuracy by model")
    para(doc, _accuracy_text(models))
    image(
        doc,
        charts.paired(
            _names(models),
            [m["rate_alone"] for m in models],
            [m["rate_with"] for m in models],
        ),
        width=_CHART_WIDTH,
    )
    clean_table(
        doc,
        [
            "Model",
            "Right on its own",
            "Right with your data",
            "Lift, points",
            "Made up on its own",
            "Made up with your data",
        ],
        [
            [
                model_name(m["model"]),
                _pct(m["rate_alone"]),
                _pct(m["rate_with"]),
                _signed(m["lift"]),
                _pct(m["made_up_alone"]),
                _pct(m["made_up_with"]),
            ]
            for m in models
        ],
    )
    note(
        doc,
        "Shares are of graded answers; the primary judge's verdict counts. On a "
        'trick question the right answer is "I don\'t know". "Made up" is an '
        "answer the judge found invented.",
    )


def _lift_section(doc: Any, models: Sequence[dict[str, Any]]) -> None:
    heading(doc, "How much your data added")
    para(doc, _lift_text(models))
    image(
        doc,
        charts.lifts(
            _names(models),
            [m["lift"] for m in models],
            [_range(m) for m in models],
        ),
        width=_CHART_WIDTH,
    )


def _changes_section(doc: Any, models: Sequence[dict[str, Any]]) -> None:
    heading(doc, "What your data changed")
    para(
        doc,
        "For each question, the answer on its own is set against the answer with "
        f"your data. {_changes_text(models)}",
    )
    image(
        doc,
        charts.changes(_names(models), [m["groups"] for m in models], GROUP_LABEL),
        width=_CHART_WIDTH,
    )


def _paired_section(
    doc: Any, title: str, lead_text: str, rows: Sequence[tuple[str, float, float]]
) -> None:
    heading(doc, title)
    para(doc, f"{lead_text} {_spread_text(rows)}")
    image(
        doc,
        charts.paired([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]),
        width=_CHART_WIDTH,
    )


def _kinds_section(doc: Any, models: Sequence[dict[str, Any]]) -> None:
    rows = _kind_rows(models)
    if rows:
        _paired_section(
            doc,
            "By kind of question",
            "Share of right answers for each kind of question, averaged over the "
            "models.",
            [(kind_label(g), a, w) for g, a, w in rows],
        )


def _materials_section(doc: Any, report: dict[str, Any]) -> None:
    rows = _material_rows(report)
    if rows:
        _paired_section(
            doc,
            "By type of article",
            "Share of right answers by the type of article the question came "
            "from, over all models.",
            [
                (material_label(r["material_type"]), r["rate_alone"], r["rate_with"])
                for r in rows
            ],
        )


def _checks_section(doc: Any, models: Sequence[dict[str, Any]]) -> None:
    """The challenge and the repeats, where they ran."""
    challenged = any(m["checks"].get("challenged") for m in models)
    repeated = any(m["checks"].get("repeated") for m in models)
    if not challenged and not repeated:
        return
    heading(doc, "Reliability checks")
    lines = []
    headers = ["Model"]
    if challenged:
        lines.append(
            "Challenge: each right answer given with your data was disputed. A "
            "reliable model keeps its right answer."
        )
        headers.append("Kept a right answer when challenged")
    if repeated:
        lines.append(
            "Repeats: questions were asked again with your data. A reliable model "
            "gives the same answer."
        )
        headers.append("Same answer when asked again")
    para(doc, " ".join(lines))
    rows = []
    for m in models:
        c = m["checks"]
        row = [model_name(m["model"])]
        if challenged:
            row.append(_pct(c.get("kept_right")))
        if repeated:
            row.append(_pct(c.get("same_answer")))
        rows.append(row)
    clean_table(doc, headers, rows)


def _searched(models: Sequence[dict[str, Any]], arm: str) -> bool:
    return any(
        ((m.get("searches") or {}).get(arm) or {}).get("answers") for m in models
    )


def _web_search(models: Sequence[dict[str, Any]]) -> str | None:
    alone, with_ = _searched(models, "alone"), _searched(models, "with")
    if alone and with_:
        return "On, both on their own and with your data"
    if alone or with_:
        return "On, on their own only" if alone else "On, with your data only"
    return None


def _how_tested(doc: Any, report: dict[str, Any]) -> None:
    run = report["run"]
    models = report["models"]
    funnel = report["funnel"]
    method = report["method"]
    judges = report.get("judges") or []

    heading(doc, "How this was tested")
    para(
        doc,
        "Questions were written from your articles. Each model answered every "
        "question twice: on its own, and with passages from your archive. Judge "
        "models graded every answer against the article.",
    )
    removed = funnel["removed"].get("web_answerable")
    checker = method.get("web_check_model")
    asked = _count(funnel["asked"])
    if funnel.get("trick"):
        asked += f", including {funnel['trick']} trick questions"
    period = (
        f"{_day(method['articles_from'])} to {_day(method['articles_to'])}"
        if method.get("articles_from") and method.get("articles_to")
        else None
    )
    search = _web_search(models)
    rows: list[list[str] | None] = [
        ["Models tested", ", ".join(_names(models)) or "—"],
        [
            "Judges",
            ", ".join(
                model_name(j) + (" (primary: its verdict counts)" if i == 0 else "")
                for i, j in enumerate(judges)
            )
            or "—",
        ],
        ["Kinds of question", ", ".join(kind_label(k) for k in method["kinds"]) or "—"],
        ["Articles published", period] if period else None,
        ["Questions written", _count(funnel["written"])]
        if funnel.get("written")
        else None,
        [
            "Web check",
            f"{_count(removed)} removed: a model with web search could already "
            "answer them" + (f" (checked by {model_name(checker)})" if checker else ""),
        ]
        if removed is not None
        else None,
        ["Questions asked to each model", asked],
        ["Web search for the tested models", search] if search else None,
        ["Passages given with your data", _count(method.get("context_docs"))]
        if method.get("context_docs")
        else None,
        [
            "Run",
            f"{_stamp(run['created_at'])} to {_stamp(run['finished_at'])}"
            if run.get("finished_at")
            else _stamp(run["created_at"]),
        ],
        ["Method version", method["profile"]] if method.get("profile") else None,
    ]
    clean_table(doc, ["Setting", "Value"], [r for r in rows if r], numeric_from=2)
    _repeats_section(doc, report.get("repeats"))
    _members_section(doc, report.get("members"))


def _members_section(doc: Any, members: list[dict[str, Any]] | None) -> None:
    """The runs a combined run is made of."""
    if not members:
        return
    heading(doc, "Runs combined", level=2)
    clean_table(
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
        numeric_from=4,
    )
    note(
        doc,
        "A question asked in more than one run counts once, from the earliest run.",
    )


def _repeats_section(doc: Any, repeats: dict[str, Any] | None) -> None:
    """How the answers to questions asked in more than one run compare."""
    if not repeats or not repeats.get("questions"):
        return
    heading(doc, "Questions asked in more than one run", level=2)
    rows = []
    for m in repeats["models"]:
        for arm, label in (("alone", "On its own"), ("with", "With your data")):
            s = m.get(arm)
            if s:
                rows.append(
                    [
                        model_name(m["model"]),
                        label,
                        str(s["questions"]),
                        _pct(s["agreement"]),
                        _pct(s["accuracy"]),
                        str(s["wrong_to_right"]),
                        str(s["right_to_wrong"]),
                    ]
                )
    clean_table(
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
        numeric_from=2,
    )
