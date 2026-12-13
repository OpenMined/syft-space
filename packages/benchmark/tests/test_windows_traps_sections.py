"""Run windows pinned at the launch, the trap gate over the whole source
article, and URL sections left out of generation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from syft_benchmark.config import (
    PairStatus,
    Settings,
    StatusReason,
    excluded_section,
    stored_fields,
    url_sections,
)
from syft_benchmark.control.formfields import catalogue
from syft_benchmark.control.schemas import Probe
from syft_benchmark.db import QaPair
from syft_benchmark.generation import control, filter_stage, pipeline
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.generation.rotation import (
    fresh_ids,
    pin_window,
    window_bounds,
)
from syft_benchmark.llm import judge_provider
from syft_benchmark.report import job_params
from syft_benchmark.sources.chroma import Chunk, Document

from fakes import JudgeRecorder

_EVENING = datetime(2026, 12, 4, 17, 43, tzinfo=UTC)
_ONE_DAY = Settings(document_window_days=1)  # type: ignore[call-arg]


# --- run windows ---------------------------------------------------------------


def test_the_window_ends_at_the_launch_moment() -> None:
    """One day at 17:43 is the 24 hours before it, not a calendar day."""
    assert window_bounds(_ONE_DAY, now=_EVENING) == (
        datetime(2026, 12, 3, 17, 43, tzinfo=UTC),
        _EVENING,
    )
    two = Settings(document_window_days=2)  # type: ignore[call-arg]
    assert window_bounds(two, now=_EVENING) == (
        _EVENING - timedelta(hours=48),
        _EVENING,
    )


def test_an_article_is_in_the_last_24_hours() -> None:
    published = {
        "inside": _EVENING - timedelta(hours=23),
        "outside": _EVENING - timedelta(hours=25),
        "later": _EVENING + timedelta(minutes=5),
    }
    kept, _ = fresh_ids(published, _ONE_DAY, now=_EVENING)
    assert kept == {"inside", "later"}


def test_a_pinned_window_survives_a_long_launch() -> None:
    """Built at the start, rotated hours later: one window for the whole launch."""
    pinned = pin_window(_ONE_DAY, now=_EVENING)
    assert pinned.document_window_end == _EVENING
    after = _EVENING + timedelta(hours=7)
    assert window_bounds(pinned, now=after) == window_bounds(_ONE_DAY, now=_EVENING)
    # Pinned once: a second pin keeps the first.
    assert pin_window(pinned, now=after) is pinned


def test_no_window_is_not_pinned() -> None:
    none = Settings(document_window_days=0)  # type: ignore[call-arg]
    assert pin_window(none, now=_EVENING) is none
    assert window_bounds(none, now=_EVENING) is None


def test_the_launch_records_its_window() -> None:
    pinned = pin_window(
        Settings(document_window_days=2),  # type: ignore[call-arg]
        now=_EVENING,
    )
    assert job_params.dataset_snapshot(pinned) == {
        job_params.WINDOW_DAYS: 2,
        job_params.WINDOW_FROM: "2026-12-02T17:43:00+00:00",
        job_params.WINDOW_TO: "2026-12-04T17:43:00+00:00",
    }
    assert job_params.dataset_snapshot(pinned, scoped=True) == {
        job_params.WINDOW_DAYS: 0
    }
    assert {job_params.WINDOW_FROM, job_params.WINDOW_TO} <= job_params.SNAPSHOT_KEYS


def test_the_window_end_is_never_stored_or_hashed() -> None:
    assert "document_window_end" not in stored_fields()
    assert "document_window_end" in job_params.HASH_EXCLUDED
    names = {field["name"] for field in catalogue()["installation"]}
    assert "document_window_end" not in names


# --- URL sections ----------------------------------------------------------------


def test_sections_are_kept_as_paths_between_slashes() -> None:
    assert url_sections(
        [
            "opinion",
            "/Opinion/",
            "https://ladiaria.com.uy/le-monde-diplomatique/",
            " ",
        ]
    ) == ["/le-monde-diplomatique/", "/opinion/"]
    with pytest.raises(ValueError):
        url_sections(["/opinión de?x/"])


def test_a_section_matches_at_the_start_of_the_path() -> None:
    sections = ["/le-monde-diplomatique/", "/opinion/"]
    assert (
        excluded_section(
            "https://ladiaria.com.uy/opinion/articulo/2026/11/un-eco/", sections
        )
        == "/opinion/"
    )
    assert excluded_section("https://ladiaria.com.uy/opinion", sections) == "/opinion/"
    for kept in (
        "https://ladiaria.com.uy/politica/articulo/2026/11/x/",
        "https://ladiaria.com.uy/opinionx/a/",
        "https://ladiaria.com.uy/deporte/opinion/a/",
        "",
    ):
        assert excluded_section(kept, sections) == ""
    assert excluded_section("https://ladiaria.com.uy/opinion/a/", []) == ""


def test_sections_are_set_per_node_and_default_to_none() -> None:
    assert Settings().excluded_url_sections == []
    probe = Probe(excluded_url_sections=["opinion"])
    assert probe.excluded_url_sections == ["/opinion/"]
    with pytest.raises(ValidationError):
        Probe(excluded_url_sections=["a b"])
    fields = {field["name"]: field for field in catalogue()["probe"]}
    assert fields["excluded_url_sections"]["group"] == "dataset"
    assert "excluded_url_sections" in job_params.HASH_EXCLUDED


# --- the trap gate reads the whole source article -----------------------------

ARTICLE = (
    "The council met on Monday.\nIt approved the budget.\n"
    "The vote was 7 to 2, with the mayor abstaining."
)


def _trap() -> QaPair:
    return QaPair(
        id="trap-1",
        space="pytest-trap-article",
        generator="unanswerable_property",
        task_type="negative",
        doc_id="doc-1",
        question="What was the margin of the council's budget vote?",
        answer="The article does not say.",
        context="The council met on Monday.",
        status=PairStatus.PENDING.value,
        model="gen/model",
        question_hash="trap-1",
        meta={"missing": "the vote margin", "grading": "behavior"},
    )


def _screen(row: QaPair, retrieve: Any, articles: Any) -> Any:
    conf = Settings(judge_model="judge/model", judge_models=["judge/model"])
    return filter_stage._screen_pair(
        row,
        GENERATORS[row.generator],
        retrieve,
        conf,
        judge_provider(conf),
        articles=articles,
    )


def test_a_trap_the_source_article_answers_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retrieval missed the part that answers it; the article does not."""
    judge = JudgeRecorder('{"answered": true, "in": "article", "where": "7 to 2"}')
    monkeypatch.setattr(control, "chat", judge)

    status, reason, note, _ = _screen(
        _trap(), lambda _q: ["The council met on Monday."], {"doc-1": ARTICLE}.get
    )

    assert status is PairStatus.REJECTED
    assert reason is StatusReason.RETRIEVAL_GATE
    assert note.startswith("the source article answers the question")
    system, user = judge.prompts[0]
    assert system == control._GATE_SYSTEM
    assert "The vote was 7 to 2" in user


def test_the_article_is_read_even_when_retrieval_finds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    judge = JudgeRecorder('{"answered": false}')
    monkeypatch.setattr(control, "chat", judge)

    status, _, note, _ = _screen(_trap(), lambda _q: [], {"doc-1": ARTICLE}.get)

    assert status is PairStatus.ACTIVE
    assert note == "retrieval or the source article does not answer (0 chunks)"
    assert "(none found)" in judge.prompts[0][1]


def test_an_unreadable_article_leaves_the_trap_unchecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    judge = JudgeRecorder('{"answered": false}')
    monkeypatch.setattr(control, "chat", judge)

    def broken(_doc_id: str) -> str:
        raise RuntimeError("the index is down")

    status, _, note, meta = _screen(_trap(), lambda _q: ["x"], broken)

    assert status is PairStatus.REJECTED
    assert note.startswith("source article unreadable")
    assert meta["gate_checked"] is False
    assert judge.prompts == []


def test_without_an_article_source_only_retrieval_is_checked() -> None:
    status, _, note, _ = _screen(_trap(), lambda _q: [], None)
    assert status is PairStatus.ACTIVE
    assert note == "retrieval returned nothing"


def test_the_article_reader_takes_every_chunk_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Short chunks too, the overlap cut, the index read on first use only."""
    reads: list[int | None] = []

    def chunk(index: int, text: str) -> Chunk:
        return Chunk(f"doc-1_{index}", "doc-1", index, text, "a.md", "")

    class _Client:
        def __init__(self, *_a: Any) -> None:
            pass

        def collection_id(self, name: str) -> str | None:
            return "c" if name == "coll" else None

    def load(_client: Any, _cid: str, min_chars: int | None = None) -> list[Any]:
        reads.append(min_chars)
        chunks = [chunk(0, "Long opening.\nShared line"), chunk(1, "Shared line\nEnd.")]
        return [Document("doc-1", "T", "", "", "a.md", chunks)]

    monkeypatch.setattr(pipeline, "ChromaClient", _Client)
    monkeypatch.setattr(pipeline, "load_documents", load)
    read = pipeline.article_reader(None, Settings(), "coll")  # type: ignore[arg-type]
    assert reads == []
    assert read("doc-1") == "Long opening.\nShared line\nEnd."
    assert read("other") == ""
    assert reads == [0]
