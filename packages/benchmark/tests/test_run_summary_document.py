"""The run's summary document: figures and charts, never question text."""

from __future__ import annotations

import copy
import io
import zipfile
from typing import Any

from docx import Document as read_docx

from syft_benchmark.report import run_document
from syft_benchmark.report.run_document import build_summary, headline, model_name

SECRET = "SECRET QUESTION TEXT"


def _model(
    model: str, alone: float, with_: float, *, span: tuple[int, int] | None = None
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "model": model,
        "asked": 50,
        "rate_alone": alone,
        "rate_with": with_,
        "lift": round(with_ * 100) - round(alone * 100),
        "made_up_alone": 0.2,
        "made_up_with": 0.05,
        "pending": 0,
        "technical": 0,
        "groups": {"fixed": 15, "either": 20, "still": 10, "worse": 5},
        "kinds": [
            {
                "generator": "named_entity_masking",
                "asked": 30,
                "rate_alone": alone,
                "rate_with": with_,
            },
            {
                "generator": "unanswerable_property",
                "asked": 20,
                "rate_alone": 0.5,
                "rate_with": 0.6,
            },
        ],
        "searches": {"alone": {"answers": 50}, "with": {"answers": 50}},
        "checks": {"challenged": 0, "repeated": 0},
    }
    if span:
        row["lift_low"], row["lift_high"] = span
    return row


def _report(**extra: Any) -> dict[str, Any]:
    report = {
        "run": {
            "created_at": "2026-12-18T06:00:00+00:00",
            "finished_at": "2026-12-18T07:00:00+00:00",
        },
        "funnel": {
            "written": 80,
            "removed": {"web_answerable": 20},
            "asked": 50,
            "trick": 20,
        },
        "models": [
            _model("anthropic/claude-opus-4.8", 0.52, 0.74, span=(15, 29)),
            _model("openai/gpt-5.1", 0.50, 0.60),
        ],
        "materials": [
            {"material_type": "news", "asked": 40, "rate_alone": 0.5, "rate_with": 0.7},
            {
                "material_type": "column",
                "asked": 10,
                "rate_alone": 0.5,
                "rate_with": 0.55,
            },
        ],
        "judges": ["judge/primary", "judge/second"],
        "method": {
            "kinds": ["named_entity_masking", "unanswerable_property"],
            "trick": 20,
            "context_docs": 5,
            "profile": "v3",
            "articles_from": "2026-12-11",
            "articles_to": "2026-12-17",
            # Text that must never reach the document even if a payload carried it.
            "questions": [{"question": SECRET}],
        },
        "questions": [{"title": SECRET}],
    }
    report.update(extra)
    return report


def _text(data: bytes) -> str:
    doc = read_docx(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        parts.extend(cell.text for row in table.rows for cell in row.cells)
    return "\n".join(parts)


def _headings(data: bytes) -> list[str]:
    doc = read_docx(io.BytesIO(data))
    return [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]


def _pictures(data: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return sum(n.startswith("word/media/") for n in archive.namelist())


def test_the_sections_come_in_order_with_how_it_was_tested_last() -> None:
    data = build_summary(_report(), title="example.com")
    assert _headings(data) == [
        "Accuracy by model",
        "How much your data added",
        "What your data changed",
        "By kind of question",
        "By type of article",
        "How this was tested",
    ]
    text = _text(data)
    assert "Benchmark results: example.com" in text
    assert "Run of 18 Dec 2026, 06:00 UTC" in text


def test_every_chart_is_embedded() -> None:
    # accuracy, lift, what changed, kinds, material types
    assert _pictures(build_summary(_report(), title="t")) == 5


def test_the_headline_speaks_plainly() -> None:
    assert headline(_report()) == (
        "With your data, the 2 models answered 67% of questions correctly on "
        "average, against 51% on their own: 16 points more. The biggest gain: "
        "Claude Opus 4.8, +22 points (likely 15 to 29)."
    )
    one = _report(models=[_model("openai/gpt-5.1", 0.52, 0.74, span=(15, 29))])
    assert headline(one) == (
        "With your data, GPT-5.1 answered 74% of questions correctly, against "
        "52% on its own: 22 points more (likely 15 to 29)."
    )
    assert headline(_report(models=[])) is None


def test_a_missing_lift_range_draws_no_range_and_says_nothing_of_it() -> None:
    report = _report(models=[_model("openai/gpt-5.1", 0.5, 0.7)])
    text = _text(build_summary(report, title="t"))
    assert "likely" not in text
    assert "+20" in text


def test_no_question_text_gets_in() -> None:
    data = build_summary(_report(), title="t")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read("word/document.xml").decode()
    assert SECRET not in xml


def test_the_document_is_built_from_figures_without_changing_them() -> None:
    report = _report()
    before = copy.deepcopy(report)
    build_summary(report, title="t")
    assert report == before


def test_how_it_was_tested_names_the_primary_judge_and_web_search() -> None:
    text = _text(build_summary(_report(), title="t"))
    assert "Primary (primary: its verdict counts), Second" in text
    assert "On, both on their own and with your data" in text
    assert "20 removed: a model with web search could already answer them" in text
    assert "11 Dec 2026 to 17 Dec 2026" in text


def test_reliability_checks_appear_only_when_they_ran() -> None:
    assert "Reliability checks" not in _headings(build_summary(_report(), title="t"))
    report = _report()
    report["models"][0]["checks"] = {
        "challenged": 10,
        "kept_right": 0.9,
        "repeated": 0,
    }
    data = build_summary(report, title="t")
    assert "Reliability checks" in _headings(data)
    text = _text(data)
    assert "Kept a right answer when challenged" in text
    assert "Same answer when asked again" not in text


def test_unnamed_material_types_draw_no_chart() -> None:
    report = _report(
        materials=[
            {
                "material_type": "unknown",
                "asked": 50,
                "rate_alone": 0.5,
                "rate_with": 0.7,
            }
        ]
    )
    data = build_summary(report, title="t")
    assert "By type of article" not in _headings(data)
    assert _pictures(data) == 4


def test_a_run_without_models_still_builds() -> None:
    data = build_summary(_report(models=[], materials=[]), title="t")
    assert "No model was asked in this run." in _text(data)
    assert _headings(data) == ["How this was tested"]


def test_combined_runs_list_their_members() -> None:
    report = _report(
        members=[
            {
                "job_id": "aaaaaaaa-1",
                "created_at": "2026-12-10T06:00:00+00:00",
                "finished_at": "2026-12-10T07:00:00+00:00",
                "trigger": "manual",
                "documents": 10,
                "questions": 30,
                "cost_usd": 1.5,
            }
        ],
        repeats=None,
    )
    data = build_summary(report, title="t")
    assert _headings(data)[-1] == "Runs combined"
    assert "Combined run of 1 run," in _text(data)


def test_model_names_read_like_the_run_report() -> None:
    assert model_name("anthropic/claude-opus-4.8") == "Claude Opus 4.8"
    assert model_name("openai/gpt-5.1") == "GPT-5.1"
    assert model_name("google/gemini-3.1-pro-preview") == "Gemini 3.1 Pro"
    assert model_name("vendor/model-one") == "Model One"
    assert run_document.kind_label("unanswerable_property") == "Trick questions"
