"""The repeated-fact check beyond one figure of one article (review of Tempo,
29.11–02.12): every statement of "two truths and a lie", a false premise by
the sentence it is built on, and questions of other articles — one schedule
was asked on 30.11 and again on 02.12 from two articles.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from syft_benchmark.config import PairStatus, Settings, StatusReason
from syft_benchmark.db import QaPair, session_scope
from syft_benchmark.generation import gold, pipeline, repeats
from syft_benchmark.generation.abstractive import TTIL_HEAD
from syft_benchmark.generation.extractive import FILL_IN_PREFIX
from syft_benchmark.generation.pair import Pair
from syft_benchmark.sources import Chunk, Document

SPACE = "pytest-repeats-wider"

VOTES = (
    "El Frente Amplio obtuvo 450.000 votos en Montevideo en las elecciones "
    "departamentales de 2025, según la Corte Electoral."
)
RAMBLA = (
    "Carolina Cosse, intendenta de Montevideo, anunció que la rambla se cerrará "
    "al tránsito los domingos de 2026."
)
PARK = (
    "La Intendencia de Montevideo plantará 300 árboles nuevos en el parque Rodó "
    "en marzo de 2026."
)

SESSION = (
    "MPR akan menggelar sidang paripurna pemilihan wakil presiden pada "
    "11 Desember 2026."
)
TEAM = (
    "Tim ad hoc MPR diberi waktu hingga 7 Desember 2026 untuk merampungkan tata "
    "cara persidangan dan pemungutan suara."
)
ANNOUNCED = (
    "Sidang Paripurna Majelis Permusyawaratan Rakyat (MPR) untuk memilih wakil "
    "presiden dijadwalkan digelar pada Jumat, 11 Desember 2026, menurut "
    "pengumuman di Kompleks Parlemen, Senayan."
)


def _document(doc_id: str, *sentences: str) -> Document:
    chunk = Chunk(
        chunk_id=f"{doc_id}_0",
        doc_id=doc_id,
        chunk_index=0,
        text=" ".join(sentences),
        file_name=f"{doc_id}.md",
        headings="",
    )
    return Document(
        doc_id=doc_id,
        title=doc_id,
        url="",
        source="outlet",
        file_name=f"{doc_id}.md",
        chunks=[chunk],
        published_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


LADIARIA = _document("ladiaria", VOTES, RAMBLA, PARK)
TEMPO_A = _document("tempo-a", SESSION, TEAM)
TEMPO_B = _document("tempo-b", ANNOUNCED)


def _fact(
    doc: Document, generator: str, question: str, answer: str, **meta: Any
) -> repeats.Fact:
    evidence = gold.build_gold(
        generator,
        question,
        answer,
        meta,
        doc,
        doc.chunks[0].chunk_id,
        control=generator == "false_premise",
    )["evidence"]
    fact = repeats.fact_of(
        generator, question, answer, meta, evidence, doc_id=doc.doc_id
    )
    assert fact is not None
    return fact


TTIL_VOTES_TRUE = (
    "El Frente Amplio obtuvo 450.000 votos en Montevideo en las elecciones "
    "departamentales de 2025."
)
TTIL_RAMBLA_TRUE = (
    "Carolina Cosse, intendenta de Montevideo, anunció que la rambla se cerrará "
    "al tránsito los domingos de 2026."
)
TTIL_LIE = (
    "La Intendencia de Montevideo plantará 500 árboles nuevos en el parque Rodó "
    "en marzo de 2026."
)


def _ttil() -> repeats.Fact:
    statements = [TTIL_VOTES_TRUE, TTIL_LIE, TTIL_RAMBLA_TRUE]
    listed = "\n".join(f"  {'ABC'[i]}) {s}" for i, s in enumerate(statements))
    return _fact(
        LADIARIA,
        "two_truths_one_lie",
        f"{TTIL_HEAD}\n{listed}",
        f"B) {TTIL_LIE}",
        claims=[TTIL_VOTES_TRUE, TTIL_RAMBLA_TRUE],
        source_detail="300 árboles nuevos",
    )


MCQ_VOTES = (
    "¿Cuántos votos obtuvo el Frente Amplio en Montevideo en las elecciones "
    "departamentales de 2025?\n  A) 450.000 votos\n  B) 350.000 votos"
)


def test_every_statement_of_two_truths_and_a_lie_is_compared() -> None:
    ttil = _ttil()
    mcq = _fact(LADIARIA, "mcq", MCQ_VOTES, "A) 450.000 votos")
    # The true statement on the votes, not only the lie's detail.
    assert repeats.repeated(mcq, ttil)
    assert repeats.repeated(ttil, mcq)
    park = _fact(
        LADIARIA,
        "qa",
        "¿Cuántos árboles nuevos plantará la Intendencia de Montevideo en el "
        "parque Rodó en marzo de 2026?",
        "300 árboles.",
    )
    assert repeats.repeated(park, ttil)


FILL_IN_RAMBLA = (
    f"{FILL_IN_PREFIX} Carolina Cosse, intendenta de Montevideo, anunció que la "
    "rambla se cerrará al tránsito los ______ de 2026."
)
PREMISE_RAMBLA = (
    "¿Por qué Carolina Cosse, intendenta de Montevideo, decidió cerrar la rambla "
    "al tránsito los sábados de 2026?"
)


def test_a_false_premise_is_compared_by_the_sentence_it_is_built_on() -> None:
    fill_in = _fact(LADIARIA, "temporal_masking", FILL_IN_RAMBLA, "domingos")
    # The correction does not repeat the day; the sentence it rests on does.
    premise = _fact(
        LADIARIA,
        "false_premise",
        PREMISE_RAMBLA,
        "No es así: la intendenta anunció el cierre para otro día de la semana.",
        claims=[RAMBLA],
    )
    assert repeats.repeated(premise, fill_in)
    votes = _fact(LADIARIA, "mcq", MCQ_VOTES, "A) 450.000 votos")
    assert not repeats.repeated(premise, votes)


FILL_IN_SESSION = (
    f"{FILL_IN_PREFIX} MPR akan menggelar sidang paripurna pemilihan wakil "
    "presiden pada ______."
)
MCQ_SESSION = (
    "Pada tanggal berapa Sidang Paripurna Majelis Permusyawaratan Rakyat (MPR) "
    "untuk memilih wakil presiden dijadwalkan digelar, menurut pengumuman di "
    "Kompleks Parlemen, Senayan, pada 2 Desember 2026?\n"
    "  A) Jumat, 11 Desember 2026\n  B) Jumat, 4 Desember 2026"
)


def test_one_schedule_asked_from_two_articles_is_one_fact() -> None:
    fill_in = _fact(TEMPO_A, "temporal_masking", FILL_IN_SESSION, "11 Desember 2026")
    mcq = _fact(TEMPO_B, "mcq", MCQ_SESSION, "A) Jumat, 11 Desember 2026")
    assert repeats.repeated(mcq, fill_in)


def test_another_date_of_the_same_story_in_another_article_is_not() -> None:
    team = _fact(
        TEMPO_A,
        "temporal_masking",
        f"{FILL_IN_PREFIX} Tim ad hoc MPR diberi waktu hingga ______ untuk "
        "merampungkan tata cara persidangan dan pemungutan suara.",
        "7 Desember 2026",
    )
    mcq = _fact(TEMPO_B, "mcq", MCQ_SESSION, "A) Jumat, 11 Desember 2026")
    assert not repeats.repeated(mcq, team)


def test_one_figure_on_another_subject_in_another_article_is_not() -> None:
    votes = _fact(
        LADIARIA,
        "qa",
        "¿Cuántos votos obtuvo el Frente Amplio en Montevideo en las elecciones "
        "departamentales de 2025, según la Corte Electoral?",
        "450.000 votos.",
    )
    fair = _document(
        "feria",
        "La Feria del Libro de Montevideo recibió 450.000 visitantes en 2025.",
    )
    other = _fact(
        fair,
        "qa",
        "¿Cuántos visitantes recibió la Feria del Libro de Montevideo en 2025?",
        "450.000 visitantes.",
    )
    assert not repeats.repeated(other, votes)


# --- stored questions ---------------------------------------------------------


def _stored(
    doc: Document,
    generator: str,
    question: str,
    answer: str,
    *,
    cohort: str = "c1",
    age: timedelta = timedelta(0),
) -> QaPair:
    meta = {
        gold.META: gold.build_gold(
            generator, question, answer, {}, doc, doc.chunks[0].chunk_id, control=False
        )
    }
    return QaPair(
        id=uuid.uuid4().hex,
        space=SPACE,
        cohort=cohort,
        collection="col",
        generator=generator,
        task_type="extractive",
        doc_id=doc.doc_id,
        chunk_id=doc.chunks[0].chunk_id,
        document_title=doc.title,
        file_name=doc.file_name,
        question=question,
        answer=answer,
        distractors=[],
        context=doc.chunks[0].text,
        expected_behavior="answer",
        meta=meta,
        status=PairStatus.ACTIVE.value,
        model="w",
        question_hash=pipeline.question_hash(question),
        created_at=datetime.now(UTC) - age,
    )


def _drop_mcq(ledger: repeats.Ledger | None = None) -> pipeline._Outcome:
    mcq = Pair(MCQ_SESSION, "A) Jumat, 11 Desember 2026", [], {})
    outcome = pipeline._Outcome(pairs={"mcq": ([mcq], [])})
    pipeline._drop_repeats(
        SPACE,
        "c1",
        TEMPO_B,
        TEMPO_B.chunks[0].chunk_id,
        outcome,
        Settings(),
        ledger,
    )
    return outcome


@pytest.mark.needs_db
@pytest.mark.parametrize(
    ("cohort", "age", "dropped"),
    [
        ("c1", timedelta(days=1), True),
        ("c1", timedelta(days=repeats.CROSS_ARTICLE_DAYS + 1), False),
        ("c0", timedelta(days=1), False),
    ],
)
def test_another_article_counts_within_the_cohort_and_the_week(
    clean: None, cohort: str, age: timedelta, dropped: bool
) -> None:
    from support import add_rows

    stored = _stored(
        TEMPO_A,
        "temporal_masking",
        FILL_IN_SESSION,
        "11 Desember 2026",
        cohort=cohort,
        age=age,
    )
    stored_id = stored.id
    add_rows(stored)

    outcome = _drop_mcq()

    kept, reasons = outcome.pairs["mcq"]
    if not dropped:
        assert len(kept) == 1 and reasons == []
        return
    assert kept == [] and reasons == [pipeline.REPEATED_FACT]
    (item,) = outcome.rejected["mcq"]
    assert item.reason is StatusReason.REPEATED_FACT
    assert item.pair.meta[repeats.META]["qa_id"] == stored_id


@pytest.mark.needs_db
def test_the_ledger_drops_a_question_rejected_since_it_was_read(clean: None) -> None:
    from support import add_rows

    stored = _stored(TEMPO_A, "temporal_masking", FILL_IN_SESSION, "11 Desember 2026")
    stored_id = stored.id
    add_rows(stored)
    ledger = repeats.Ledger(SPACE, "c1", Settings())
    assert [f.qa_id for f in ledger.facts(TEMPO_B.doc_id)] == [stored_id]

    with session_scope() as session:
        session.execute(
            update(QaPair)
            .where(QaPair.id == stored_id)
            .values(status=PairStatus.REJECTED.value)
        )

    kept, reasons = _drop_mcq(ledger).pairs["mcq"]
    assert len(kept) == 1 and reasons == []
