"""The material type: one short call per article before generation, cached by
the article's text; excluded types are not written from; columns and reviews
get the attribution rule and no control kinds.

Regression cases: la diaria 15.12 (summer travel guides in /cotidiana/ whose
background facts were rejected en masse), The Atlantic (podcast pages and
first-person columns asked about the newsroom's own work).
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select

from syft_benchmark.config import MaterialType, Settings, SpaceConfig
from syft_benchmark.control.schemas import Probe
from syft_benchmark.db import MaterialTypeCache, QaPair, session_scope
from syft_benchmark.generation import material, pipeline
from syft_benchmark.generation.generators import (
    EXTRACTIVE_KEYS,
    GENERATORS,
    document_prompt,
    user_prompt,
)
from syft_benchmark.llm import LLMError, Provider
from syft_benchmark.report import export_xlsx
from syft_benchmark.sources import Chunk, Document

from fakes import ChromaStub

SPACE = "pytest-material-type"
JOB = "pytest-material-job"

PROVIDER = Provider(
    role="generator", url="http://ollama:11434/v1", api_key="", model="w"
)

GUIDE = (
    "Cabo Polonio es un pueblo sin calles ni luz eléctrica en la costa de "
    "Rocha. Para llegar hay que tomar un camión desde la ruta 10. En verano "
    "conviene reservar con anticipación."
)
NEWS = (
    "El Parlamento aprobó el miércoles 9 de diciembre de 2026 la ley de "
    "presupuesto con 52 votos a favor, según informó la presidencia de la "
    "Cámara de Representantes."
)


def _doc(doc_id: str, text: str, **fields: Any) -> Document:
    chunk = Chunk(
        chunk_id=f"{doc_id}_0",
        doc_id=doc_id,
        chunk_index=0,
        text=text,
        file_name=f"{doc_id}.md",
        headings="",
    )
    base: dict[str, Any] = {
        "doc_id": doc_id,
        "title": doc_id.title(),
        "url": f"https://ladiaria.com.uy/cotidiana/{doc_id}/",
        "source": "la diaria",
        "file_name": f"{doc_id}.md",
        "chunks": [chunk],
        "fingerprint": f"fp-{doc_id}-{len(text)}",
    }
    return Document(**{**base, **fields})


class _Namer:
    """The material type call, stubbed: a type per title word."""

    def __init__(self, types: dict[str, str] | Exception) -> None:
        self.types = types
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, system: str, user: str, **kwargs: Any
    ) -> tuple[str, dict[str, Any]]:
        self.calls.append({"system": system, "user": user, **kwargs})
        if isinstance(self.types, Exception):
            raise self.types
        found = next(
            (code for word, code in self.types.items() if word in user), "news"
        )
        return json.dumps({"type": found, "why": "stub"}), {"cost_usd": 0.0001}


def _settings(**kwargs: Any) -> Settings:
    base: dict[str, Any] = {
        "document_window_days": 0,
        "pairs_per_chunk": 1,
        "max_consecutive_failures": 5,
        "entity_check": False,
        "quality_check": False,
        "concurrency": 2,
    }
    return Settings(**{**base, **kwargs})


@pytest.fixture
def no_cache() -> Any:
    """Nothing cached for the test's fingerprints, before and after."""

    def wipe() -> None:
        with session_scope() as session:
            session.execute(
                delete(MaterialTypeCache).where(
                    MaterialTypeCache.fingerprint.like("fp-%")
                )
            )

    wipe()
    yield
    wipe()


# --- the reply -----------------------------------------------------------------


def test_a_reply_names_one_of_the_types() -> None:
    assert material.parse('{"type": "Guide", "why": "where to go"}') == (
        "guide",
        "where to go",
    )


def test_a_type_outside_the_list_is_no_answer() -> None:
    with pytest.raises(LLMError):
        material.parse('{"type": "obituary"}')


def test_the_prompt_shows_the_saver_hints_and_the_section() -> None:
    doc = _doc("cabo", GUIDE, reprint_of="EFE", contributors="Ana Pérez")
    prompt = material.user_prompt(doc)
    assert "Section: /cotidiana/" in prompt
    assert "Reprint of: EFE" in prompt
    assert "Contributors: Ana Pérez" in prompt
    assert GUIDE in prompt


# --- naming --------------------------------------------------------------------


def test_the_opinion_hint_names_a_column_without_a_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    namer = _Namer({})
    monkeypatch.setattr(material, "chat", namer)
    doc = _doc("col", NEWS, kind="opinion")
    types = material.classify([doc], _settings(), PROVIDER)
    assert types["col"].material_type == MaterialType.COLUMN
    assert types["col"].by == "header"
    assert namer.calls == []


def test_the_check_off_names_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    namer = _Namer({})
    monkeypatch.setattr(material, "chat", namer)
    types = material.classify(
        [_doc("cabo", GUIDE)], _settings(material_type_check=False), PROVIDER
    )
    assert types["cabo"].material_type == material.UNKNOWN
    assert namer.calls == []


def test_the_model_is_the_material_type_model_else_the_quality_check_model() -> None:
    conf = _settings(quality_check_model="q")
    assert material.provider(conf, PROVIDER).model == "q"
    conf = _settings(quality_check_model="q", material_type_model="m")
    assert material.provider(conf, PROVIDER).model == "m"
    assert material.provider(_settings(), PROVIDER).model == "w"


@pytest.mark.needs_db
def test_a_named_type_is_cached_by_the_text(
    monkeypatch: pytest.MonkeyPatch, no_cache: None
) -> None:
    namer = _Namer({"Cabo": "guide"})
    monkeypatch.setattr(material, "chat", namer)
    first = material.classify([_doc("cabo", GUIDE)], _settings(), PROVIDER)
    assert first["cabo"].material_type == "guide"
    assert first["cabo"].by == "model"
    assert namer.calls[0]["role"] == "writer"

    # The same text under another id: from the cache, no second call.
    again = replace(_doc("cabo", GUIDE), doc_id="other")
    second = material.classify([again], _settings(), PROVIDER)
    assert second["other"].material_type == "guide"
    assert second["other"].by == "cache"
    assert len(namer.calls) == 1


@pytest.mark.needs_db
def test_a_failed_call_leaves_the_type_unknown_and_uncached(
    monkeypatch: pytest.MonkeyPatch, no_cache: None
) -> None:
    monkeypatch.setattr(material, "chat", _Namer(LLMError("boom")))
    types = material.classify([_doc("cabo", GUIDE)], _settings(), PROVIDER)
    assert types["cabo"].material_type == material.UNKNOWN
    assert types["cabo"].by == "failed"
    with session_scope() as session:
        assert session.get(MaterialTypeCache, "fp-cabo-" + str(len(GUIDE))) is None


# --- columns and reviews -------------------------------------------------------


def test_a_column_gets_the_attribution_rule_in_every_writer_prompt() -> None:
    doc = _doc("col", NEWS, author="Ana Pérez", material_type="column")
    chunk_prompt = user_prompt(doc, doc.chunks[0], 2)
    whole_prompt = document_prompt(doc, 1)
    for prompt in (chunk_prompt, whole_prompt):
        assert "Material type: column or opinion" in prompt
        assert "in Ana Pérez's column published in la diaria" in prompt
        assert "metaphors, jokes, personal episodes" in prompt
        assert '"de la diaria"' in prompt


def test_a_news_report_gets_no_extra_rule() -> None:
    doc = _doc("news", NEWS, material_type="news")
    prompt = user_prompt(doc, doc.chunks[0], 2)
    assert "Material type: news report" in prompt
    assert "metaphors" not in prompt


def test_no_control_kind_is_built_on_a_column_or_a_review() -> None:
    column = _doc("col", NEWS, material_type="column")
    review = _doc("rev", NEWS, material_type="review")
    news = _doc("news", NEWS, material_type="news")
    for kind in ("false_premise", "unanswerable_property"):
        assert not material.allows(kind, column)
        assert not material.allows(kind, review)
        assert material.allows(kind, news)
    # Two truths and a lie stays allowed.
    assert material.allows("two_truths_one_lie", column)


def test_no_fill_in_is_built_on_a_column_or_a_review() -> None:
    """The attribution rule turns a blanked sentence of a column into a quote
    (The Atlantic, 16.12: 22 fill-ins dropped as quotes)."""
    assert set(EXTRACTIVE_KEYS) == material.FILL_IN_KINDS
    column = _doc("col", NEWS, material_type="column")
    review = _doc("rev", NEWS, material_type="review")
    news = _doc("news", NEWS, material_type="news")
    unknown = _doc("unk", NEWS)
    for kind in EXTRACTIVE_KEYS:
        assert not material.allows(kind, column)
        assert not material.allows(kind, review)
        assert material.allows(kind, news)
        assert material.allows(kind, unknown)
    assert material.allows("qa", column)


def test_fill_ins_skip_columns_and_reviews_without_a_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pipeline, "_processed_ids", lambda *a: set())
    docs = [
        _doc("col", NEWS, material_type="column"),
        _doc("rev", NEWS, material_type="review"),
        _doc("news", NEWS, material_type="news"),
        _doc("unk", NEWS),
    ]
    specs = [GENERATORS[key] for key in (*EXTRACTIVE_KEYS, "qa")]
    report = pipeline.GenerationReport(space=SPACE, cohort="c1")
    for spec in specs:
        report.kinds[spec.key] = pipeline.KindStats(kind=spec.key, unit="passage")

    queues = pipeline._queues(
        SPACE, specs, EXTRACTIVE_KEYS, docs, "c1", _settings(), report
    )

    built_from = {q.label: {doc.doc_id for doc, _ in q.units} for q in queues}
    assert built_from["masking"] == {"news", "unk"}
    assert built_from["qa"] == {"col", "rev", "news", "unk"}
    skipped = {k: s.as_dict()["articles_skipped"] for k, s in report.kinds.items()}
    assert skipped == {**dict.fromkeys(EXTRACTIVE_KEYS, 2), "qa": 0}
    assert (
        "masking: 2 column/review article(s) skipped (not built on that "
        "material type)" in report.notes
    )


# --- settings ------------------------------------------------------------------


def test_nothing_is_excluded_by_default() -> None:
    assert Settings().excluded_material_types == []


def test_a_node_names_the_types_to_exclude() -> None:
    assert Probe(excluded_material_types=["guide", "transcript"]).model_dump()[
        "excluded_material_types"
    ] == [MaterialType.GUIDE, MaterialType.TRANSCRIPT]
    with pytest.raises(ValidationError):
        Probe(excluded_material_types=["obituary"])


# --- the build -----------------------------------------------------------------


class _NoRotation:
    notes: list[str] = []

    def line(self) -> str:
        return ""


@pytest.mark.needs_db
def test_an_excluded_type_is_not_written_from_and_the_type_is_kept(
    monkeypatch: pytest.MonkeyPatch, clean: None, no_cache: None
) -> None:
    namer = _Namer({"Cabo": "guide"})
    writes: list[str] = []

    def chat(system: str, user: str, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        writes.append(user)
        title = "parlamento" if "Parlamento" in user else "cabo"
        question = f"¿Cuántos votos obtuvo la ley de presupuesto en {title} en 2026?"
        return json.dumps([{"question": question, "answer": "52 votos."}]), {}

    docs = [_doc("cabo", GUIDE), _doc("parlamento", NEWS)]
    monkeypatch.setattr(material, "chat", namer)
    monkeypatch.setattr(pipeline, "ChromaClient", ChromaStub)
    monkeypatch.setattr(pipeline, "load_documents", lambda *_: docs)
    monkeypatch.setattr(pipeline, "chat", chat)
    monkeypatch.setattr(pipeline, "rotate", lambda *a, **k: _NoRotation())

    report = pipeline.generate_for_space(
        SpaceConfig(key=SPACE, url="http://space:8080", endpoint="ep"),
        generators=("qa",),
        settings=_settings(
            excluded_material_types=["guide"], max_questions_per_article=3
        ),
        job=JOB,
    )

    assert len(namer.calls) == 2
    assert all("Cabo Polonio" not in user for user in writes)
    records = {r["doc_id"]: r for r in report.articles}
    assert records["cabo"]["material_type"] == "guide"
    assert records["cabo"]["excluded"] is True
    assert records["parlamento"]["material_type"] == "news"
    assert records["parlamento"]["excluded"] is False
    assert any("excluded material types (guide)" in n for n in report.notes)
    # The budget is sized over the articles that go to generation only.
    assert report.plan["articles"] == 1
    assert report.kinds["qa"].budget == 3  # 1 article x 3, not 2 x 3
    with session_scope() as session:
        metas = list(session.scalars(select(QaPair.meta).where(QaPair.space == SPACE)))
    assert metas, report.kinds["qa"].dropped
    assert all(meta["material_type"] == "news" for meta in metas)


def test_the_run_sheet_counts_articles_per_type() -> None:
    rows = export_xlsx._material_rows(
        [
            {"material_type": "news", "excluded": False},
            {"material_type": "news", "excluded": False},
            {"material_type": "guide", "excluded": True},
        ]
    )
    assert rows == [
        ["Material type: news report", 2],
        ["Material type: travel guide or reference piece", 1],
        ["Excluded material type: travel guide or reference piece", 1],
    ]
