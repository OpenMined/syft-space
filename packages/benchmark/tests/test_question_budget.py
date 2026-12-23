"""The question budget: generation walks the window and stops on questions.

Every passage in the window is eligible; the walk goes round-robin across the
documents and stops when the budget in questions is met, not after a passage
count, so a lean passage reads more of them and a kind that writes nothing
gives up.
"""

from __future__ import annotations

import dataclasses
import itertools
import uuid
from typing import Any

import pytest

from syft_benchmark.config import Settings, SpaceConfig, StatusReason
from syft_benchmark.generation import pipeline
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.generation.pair import Dropped, Pair
from syft_benchmark.sources import Chunk, Document

from fakes import ChromaStub

SPACE = "pytest-question-budget"


def _space() -> SpaceConfig:
    return SpaceConfig(key=SPACE, url="http://space:8080", endpoint="ep")


def _documents(count: int, chunks: int) -> list[Document]:
    docs = []
    for d in range(count):
        doc_id = f"doc{d}"
        docs.append(
            Document(
                doc_id=doc_id,
                title=f"Doc {d}",
                url="",
                source="",
                file_name=f"{doc_id}.md",
                chunks=[
                    Chunk(
                        chunk_id=f"{doc_id}_{c}",
                        doc_id=doc_id,
                        chunk_index=c,
                        text=f"Passage {c} of document {d}.",
                        file_name=f"{doc_id}.md",
                        headings="",
                    )
                    for c in range(chunks)
                ],
            )
        )
    return docs


def _stub_generation(
    monkeypatch: pytest.MonkeyPatch,
    documents: list[Document],
    *,
    per_unit: int,
) -> list[str]:
    """Each unit yields ``per_unit`` distinct pairs; returns the units read."""
    read: list[str] = []

    def fake_chat(system: str, user: str, **_: Any) -> tuple[str, dict[str, Any]]:
        read.append(user)
        # A tag per unit keeps questions distinct when units run in parallel.
        # Digits only: hex letters read as words to the language check.
        item = f'{{"unit": "{uuid.uuid4().int}"}}'
        # tiered answers with an object, the rest with an array.
        return (item if "Generate 1." in user else f"[{item}]"), {}

    def clean(items: Any, n: int, whole: str) -> tuple[list[Pair], list[Dropped]]:
        unit = items[0]["unit"]
        made = [
            Pair(question=f"Q{unit}-{i}?", answer="A", distractors=[], meta={})
            for i in range(per_unit)
        ]
        return made, []

    monkeypatch.setattr(pipeline, "ChromaClient", ChromaStub)
    monkeypatch.setattr(pipeline, "load_documents", lambda *_: documents)
    monkeypatch.setattr(pipeline, "chat", fake_chat)
    for key in ("qa", "tiered_explanation"):
        spec = dataclasses.replace(GENERATORS[key], clean=clean)
        monkeypatch.setitem(GENERATORS, key, spec)
    return read


def _settings(**kwargs: Any) -> Settings:
    return Settings(
        **{
            "document_window_days": 0,
            "pairs_per_chunk": 2,
            "max_consecutive_failures": 3,
            # The entity and quality checks are writer calls of their own:
            # test_entity_check.py, test_quality_check.py.
            "entity_check": False,
            "quality_check": False,
            **kwargs,
        }
    )


@pytest.mark.needs_db
def test_the_walk_stops_on_the_question_budget(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = _stub_generation(monkeypatch, _documents(5, 4), per_unit=2)
    report = pipeline.generate_for_space(
        _space(), generators=("qa",), settings=_settings(chunks_per_run=3)
    )
    assert report.by_generator == {"qa": 6}
    assert len(read) == 3


@pytest.mark.needs_db
def test_a_lean_passage_does_not_shrink_the_set(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Budget in questions: one pair per passage reads twice the passages."""
    read = _stub_generation(monkeypatch, _documents(5, 4), per_unit=1)
    report = pipeline.generate_for_space(
        _space(), generators=("qa",), settings=_settings(chunks_per_run=3)
    )
    assert report.by_generator == {"qa": 6}
    assert len(read) == 6


@pytest.mark.needs_db
def test_every_passage_in_the_window_is_eligible(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = _stub_generation(monkeypatch, _documents(5, 4), per_unit=2)
    # One at a time, so the order the passages are read in is the walk's.
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(chunks_per_run=100, concurrency=1),
    )
    assert len(read) == 20
    assert report.by_generator == {"qa": 40}
    # Round-robin: the first pass touches every document before going deeper.
    assert all(any(f"Doc {d}" in unit for unit in read[:5]) for d in range(5))


@pytest.mark.needs_db
def test_document_kinds_follow_the_same_budget(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tiered_explanation writes one per document, so it reads more documents."""
    read = _stub_generation(monkeypatch, _documents(6, 1), per_unit=1)
    report = pipeline.generate_for_space(
        _space(),
        generators=("tiered_explanation",),
        settings=_settings(chunks_per_run=2),
    )
    assert report.by_generator == {"tiered_explanation": 4}
    assert len(read) == 4


@pytest.mark.needs_db
def test_a_kind_that_writes_nothing_gives_up(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = _stub_generation(monkeypatch, _documents(5, 4), per_unit=0)
    report = pipeline.generate_for_space(
        _space(), generators=("qa",), settings=_settings(chunks_per_run=3)
    )
    assert len(read) == 3
    assert any("in a row wrote nothing" in note for note in report.notes)


# --- the per-article cap ------------------------------------------------------


def _asked_per_doc(read: list[str], docs: int) -> list[int]:
    """Units read per document, from the writer prompts."""
    return [sum(f"Doc {d}" in unit for unit in read) for d in range(docs)]


@pytest.mark.needs_db
def test_few_articles_write_fewer_questions(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two articles, a budget of 100 per kind: the per-article cap sizes the run."""
    read = _stub_generation(monkeypatch, _documents(2, 10), per_unit=2)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(chunks_per_run=50, max_questions_per_article=6),
    )
    # Six asked of each article: three passages of two questions.
    assert _asked_per_doc(read, 2) == [3, 3]
    assert report.by_generator == {"qa": 12}
    assert report.kinds["qa"].budget == 12
    # The articles are short: each gets the cap's floor, held to the cap.
    assert report.plan == {
        "articles": 2,
        "article_cap": 6,
        "article_cap_per_1000_chars": 4.0,
        "article_cap_min": 8,
        "article_caps_total": 12,
        "kind_budget_before_cap": 100,
        "kind_budget": 12,
        "planned": 12,
    }


@pytest.mark.needs_db
def test_the_cap_holds_across_kinds(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Passage and article kinds share one article's cap; each kind's budget
    is its even share of the run's."""
    read = _stub_generation(monkeypatch, _documents(2, 10), per_unit=2)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa", "tiered_explanation"),
        settings=_settings(chunks_per_run=50, max_questions_per_article=5),
    )
    # 2 articles x 5 = 10 asked, at most 5 per kind.
    assert {k: s.budget for k, s in report.kinds.items()} == {
        "qa": 5,
        "tiered_explanation": 5,
    }
    asked = [
        2 * sum(f"Doc {d}" in u and "Generate 1." not in u for u in read)
        + sum(f"Doc {d}" in u and "Generate 1." in u for u in read)
        for d in range(2)
    ]
    assert all(n <= 5 for n in asked)
    assert report.pairs_made <= 10


@pytest.mark.needs_db
def test_a_kind_stops_on_the_article_cap(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five asked per article fits two units of two: the budget of ten is
    not reached, and the kind says why."""
    read = _stub_generation(monkeypatch, _documents(2, 10), per_unit=2)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(chunks_per_run=50, max_questions_per_article=5),
    )
    assert _asked_per_doc(read, 2) == [2, 2]
    assert report.by_generator == {"qa": 8}
    assert report.kinds["qa"].budget == 10
    assert report.kinds["qa"].stopped == pipeline.ARTICLE_CAP


def _article(chars: int) -> Document:
    text = "x" * chars
    chunk = Chunk(
        chunk_id="a_0",
        doc_id="a",
        chunk_index=0,
        text=text,
        file_name="a.md",
        headings="",
    )
    return Document(
        doc_id="a", title="A", url="", source="", file_name="a.md", chunks=[chunk]
    )


@pytest.mark.parametrize(
    ("chars", "cap"),
    [
        (500, 8),  # a short article gets the floor
        (2_000, 8),
        (2_001, 9),  # rounded up
        (5_000, 20),
        (10_000, 40),
        (30_000, 40),  # a long one is held to the maximum
    ],
)
def test_an_article_cap_grows_with_its_length(chars: int, cap: int) -> None:
    assert pipeline.article_cap(_article(chars), Settings()) == cap


def test_an_article_cap_without_a_rate_or_a_maximum() -> None:
    article = _article(30_000)
    flat = Settings(questions_per_1000_chars=0, max_questions_per_article=15)
    assert pipeline.article_cap(article, flat) == 15
    assert pipeline.article_cap(article, Settings(max_questions_per_article=0)) is None
    # A floor above the maximum gives way to it.
    low = Settings(max_questions_per_article=5, min_questions_per_article=8)
    assert pipeline.article_cap(_article(100), low) == 5


def test_the_plan_sums_the_article_caps() -> None:
    caps = {"qa": 100, "mcq": 100}
    plan = pipeline.plan_budget(caps, {"a": 8, "b": 40, "c": 21}, Settings())
    assert caps == {"qa": 35, "mcq": 35}
    assert plan["article_caps_total"] == 69
    assert plan["planned"] == 70


@pytest.mark.needs_db
def test_a_long_article_is_asked_for_more(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 3000-character article gets 12, a short one the floor of 4."""
    docs = _documents(2, 10)
    long_chunks = [
        dataclasses.replace(chunk, text=f"Passage {chunk.chunk_index}. " + "y" * 289)
        for chunk in docs[0].chunks
    ]
    docs[0] = dataclasses.replace(docs[0], chunks=long_chunks)
    read = _stub_generation(monkeypatch, docs, per_unit=2)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(
            chunks_per_run=50,
            max_questions_per_article=40,
            min_questions_per_article=4,
        ),
    )
    assert _asked_per_doc(read, 2) == [6, 2]
    assert report.by_generator == {"qa": 16}
    assert report.plan["article_caps_total"] == 16


@pytest.mark.needs_db
def test_no_cap_keeps_the_kind_budget(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = _stub_generation(monkeypatch, _documents(2, 10), per_unit=2)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(chunks_per_run=8, max_questions_per_article=0),
    )
    assert len(read) == 8
    assert report.by_generator == {"qa": 16}
    assert report.plan["kind_budget"] == report.plan["kind_budget_before_cap"] == 16


# --- the cap counts questions written ------------------------------------------


def _stub_writes(
    monkeypatch: pytest.MonkeyPatch, documents: list[Document], writes: Any
) -> list[str]:
    """Each unit keeps ``writes(n)`` of its drafts (n — the unit's number
    from 0) and drops the rest as a quote; returns the units read."""
    read = _stub_generation(monkeypatch, documents, per_unit=0)
    count = itertools.count()

    def clean(items: Any, n: int, whole: str) -> tuple[list[Pair], list[Dropped]]:
        unit = items[0]["unit"]
        kept = writes(next(count))
        made = [
            Pair(question=f"Q{unit}-{i}?", answer="A", distractors=[], meta={})
            for i in range(kept)
        ]
        dropped = [Dropped("a quote", f"D{unit}-{i}?", "A") for i in range(n - kept)]
        return made, dropped

    monkeypatch.setitem(
        GENERATORS, "qa", dataclasses.replace(GENERATORS["qa"], clean=clean)
    )
    return read


@pytest.mark.needs_db
def test_dropped_drafts_give_the_cap_back(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three units whose drafts are all dropped spend none of the article's
    four: the next two write them (The Atlantic, 16.12: fill-ins dropped as
    quotes drained every article's cap)."""
    read = _stub_writes(monkeypatch, _documents(1, 10), lambda n: 0 if n < 3 else 2)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(
            chunks_per_run=50,
            max_questions_per_article=4,
            max_consecutive_failures=5,
            concurrency=1,
        ),
    )
    assert report.by_generator == {"qa": 4}
    assert len(read) == 5


@pytest.mark.parametrize("concurrency", [1, 4])
@pytest.mark.needs_db
def test_the_cap_counts_the_questions_written(
    clean: None, monkeypatch: pytest.MonkeyPatch, concurrency: int
) -> None:
    """Each unit is asked for two and writes one: a cap of four is spent on
    three written, units in flight included, not on two units asked."""
    read = _stub_writes(monkeypatch, _documents(1, 10), lambda _: 1)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(
            chunks_per_run=50, max_questions_per_article=4, concurrency=concurrency
        ),
    )
    assert report.by_generator == {"qa": 3}
    assert len(read) == 3
    assert report.kinds["qa"].stopped == pipeline.ARTICLE_CAP


@pytest.mark.needs_db
def test_units_that_write_nothing_stop_on_the_failure_streak(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Units whose drafts are all dropped no longer drain the cap: the kind
    stops on the failure streak, as before the cap."""
    read = _stub_writes(monkeypatch, _documents(1, 10), lambda _: 0)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(
            chunks_per_run=50, max_questions_per_article=4, concurrency=1
        ),
    )
    assert report.by_generator == {}
    assert len(read) == 3
    assert report.kinds["qa"].stopped == pipeline.FAILURE_STREAK
    assert any("in a row wrote nothing" in note for note in report.notes)


@pytest.mark.needs_db
def test_questions_rejected_as_written_count_against_the_cap(
    clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each unit writes two, one rejected as written and stored rejected: a cap
    of four is spent on two units, four questions stored (The Atlantic, 22.12:
    92 stored for an article capped at 40, half rejected by the quality check)."""
    read = _stub_generation(monkeypatch, _documents(1, 10), per_unit=2)

    def reject_one(
        pairs: list[Pair], _document: str
    ) -> tuple[list[Pair], list[pipeline._Rejected]]:
        refused = [
            pipeline._Rejected(
                pair, pipeline.WRONG_LANGUAGE, StatusReason.WRONG_LANGUAGE, "x"
            )
            for pair in pairs[1:]
        ]
        return pairs[:1], refused

    monkeypatch.setattr(pipeline, "_drop_wrong_language", reject_one)
    report = pipeline.generate_for_space(
        _space(),
        generators=("qa",),
        settings=_settings(
            chunks_per_run=50, max_questions_per_article=4, concurrency=1
        ),
    )
    assert len(read) == 2
    assert report.by_generator == {"qa": 2}
    assert report.rejected_as_written == 2
    assert report.kinds["qa"].stopped == pipeline.ARTICLE_CAP
