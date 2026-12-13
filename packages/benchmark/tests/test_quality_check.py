"""The quality check: one model call per unit, with the article, judges each
question in its own language; a question that fails is rejected as written.

The English patterns of quality.py still drop drafts first; this check is
what screens a Spanish corpus. A failed call keeps the questions.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import select

from syft_benchmark.config import PairStatus, Settings, SpaceConfig, StatusReason
from syft_benchmark.db import Job, QaPair, session_scope
from syft_benchmark.generation import decisions, pipeline, quality_check
from syft_benchmark.generation.extractive import FILL_IN_PREFIX
from syft_benchmark.generation.generators import GENERATORS
from syft_benchmark.generation.pair import Pair
from syft_benchmark.generation.quality import reject_reason
from syft_benchmark.llm import LLMError, Provider, cost
from syft_benchmark.report import filter_view
from syft_benchmark.sources import Chunk, Document

from fakes import ChromaStub

SPACE = "pytest-quality-check"
JOB = "pytest-quality-job"

ARTICLE = (
    "El intendente de Montevideo, Mario Bergara, anunció el miércoles 4 de "
    "noviembre de 2026 un nuevo plan de transporte que reduce el boleto a 30 "
    "pesos para estudiantes. «Es una medida de justicia», dijo Bergara. "
    "«Vamos a ampliar las líneas nocturnas», agregó. El plan comenzará a regir "
    "el 1 de marzo de 2027 y costará 450 millones de pesos al año, según la "
    "Intendencia de Montevideo."
)

# Regression cases of the la diaria review, 17.11.2026.
SOURCE_REF = "Según el artículo, ¿cuánto costará el plan de transporte al año?"
PRONOUN = "¿Qué anunció él el miércoles sobre el boleto para estudiantes?"
SEVERAL = "¿Qué dijo Mario Bergara, intendente de Montevideo, sobre el plan?"
GOOD = (
    "¿A cuánto reduce el boleto para estudiantes el plan de transporte anunciado "
    "por el intendente de Montevideo, Mario Bergara, en noviembre de 2026?"
)
QUOTE_FILL = f"{FILL_IN_PREFIX} «Es una medida de ______», dijo Bergara."

REPLY = json.dumps(
    [
        {"index": 1, "fails": {"source_reference": "'Según el artículo'"}},
        {"index": 2, "fails": {"unanchored": "'él' names no one"}},
        {
            "index": 3,
            "fails": {"several_answers": "Bergara says two things in the article"},
        },
        {"index": 4, "fails": {}},
    ]
)

PROVIDER = Provider(
    role="generator", url="http://ollama:11434/v1", api_key="", model="w"
)


def _settings(**kwargs: Any) -> Settings:
    base: dict[str, Any] = {
        "document_window_days": 0,
        "pairs_per_chunk": 4,
        "max_consecutive_failures": 5,
        "entity_check": False,
        "quality_check": True,
    }
    return Settings(**{**base, **kwargs})


def _doc(text: str = ARTICLE) -> Document:
    chunk = Chunk(
        chunk_id="ladiaria_0",
        doc_id="ladiaria",
        chunk_index=0,
        text=text,
        file_name="ladiaria.md",
        headings="",
    )
    return Document(
        doc_id="ladiaria",
        title="Nuevo plan de transporte",
        url="",
        source="la diaria",
        file_name="ladiaria.md",
        chunks=[chunk],
    )


def _pair(question: str, answer: str = "30 pesos") -> Pair:
    return Pair(question=question, answer=answer, distractors=[], meta={})


class _Checker:
    """The quality check call, stubbed: what it was asked, what it says."""

    def __init__(self, reply: str | Exception = REPLY) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, system: str, user: str, **kwargs: Any
    ) -> tuple[str, dict[str, Any]]:
        self.calls.append({"system": system, "user": user, **kwargs})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply, {"cost_usd": 0.003, "latency_s": 2.5}


def _screen(
    made: dict[str, list[Pair]], checker: _Checker, **kwargs: Any
) -> tuple[dict[str, list[Pair]], dict[str, list[tuple[Pair, str]]], dict[str, Any]]:
    doc = _doc()
    return quality_check.screen(
        made,
        doc,
        doc.chunks[0],
        language="es",
        conf=_settings(**kwargs),
        provider=PROVIDER,
        chat=checker,
        headroom=100,
    )


# --- the English patterns pass Spanish, which is why the check exists ----------


@pytest.mark.parametrize("question", [SOURCE_REF, PRONOUN, SEVERAL])
def test_the_english_patterns_pass_the_spanish_regressions(question: str) -> None:
    assert reject_reason(question, ARTICLE, task_type="abstractive") is None


# --- the prompt -----------------------------------------------------------------


def test_every_kind_has_its_checks() -> None:
    assert set(quality_check.CHECKS) == set(GENERATORS)
    for checks in quality_check.CHECKS.values():
        assert {quality_check.SOURCE_REFERENCE, quality_check.UNANCHORED} <= set(checks)
        assert set(checks) <= set(quality_check.LABELS)


def test_answer_checks_are_for_ordinary_kinds_only() -> None:
    for key, spec in GENERATORS.items():
        checks = set(quality_check.CHECKS[key])
        if spec.is_control or key in ("two_truths_one_lie", "tiered_explanation"):
            assert not checks & {
                quality_check.UNSUPPORTED,
                quality_check.SEVERAL_ANSWERS,
                quality_check.BROADER,
            }
        if spec.task_type == "extractive":
            assert quality_check.QUOTE in checks
            assert quality_check.UNSUPPORTED not in checks


def test_the_new_checks_go_to_their_kinds() -> None:
    checks = {key: set(c) for key, c in quality_check.CHECKS.items()}
    known = {quality_check.OBVIOUS, quality_check.BACKGROUND}
    stated = {quality_check.OPINION, quality_check.NO_PERIOD}
    for key, has in checks.items():
        assert quality_check.NEWSROOM in has
        # An explanation is judged by its topic; nothing else is asked of it.
        assert (stated <= has) == (key != "tiered_explanation")
    # Known without the article: every kind with an answer, the correction of
    # a false premise and the lie of a two-truths item included.
    with_known = {k for k, has in checks.items() if known <= has}
    assert with_known == set(GENERATORS) - {
        "tiered_explanation",
        "unanswerable_property",
    }
    # Only a free-form answer can say more than its question asks.
    broader = {k for k, has in checks.items() if quality_check.BROADER in has}
    assert broader == {"qa", "multihop_synthesis"}


def test_the_prompt_names_the_language_the_checks_and_the_article() -> None:
    doc = _doc()
    user = quality_check.user_prompt(
        doc,
        doc.chunks[0],
        [
            ("qa", _pair(GOOD)),
            ("unanswerable_property", _pair(PRONOUN, "not in the corpus")),
        ],
        "es",
    )
    assert "Language: Spanish" in user
    assert "Outlet: la diaria" in user
    assert ARTICLE in user
    assert (
        "1. Checks: source_reference, unanchored, newsroom, unsupported_wording" in user
    )
    assert "Answer: 30 pesos" in user
    # A trap has no answer to judge: its wording only, no answer shown.
    assert (
        "2. Checks: source_reference, unanchored, newsroom, opinion_as_fact, "
        "no_period\n" in user
    )
    assert "not in the corpus" not in user
    for code in quality_check.LABELS:
        assert f"- {code}:" in quality_check.SYSTEM


def test_a_passage_past_the_cut_is_still_shown() -> None:
    long_text = "x " * 7000 + "Pasaje final con el dato."
    doc = _doc(long_text)
    shown = quality_check.article(doc, doc.chunks[0])
    assert shown.endswith(doc.chunks[0].text[:6000])


# --- the reply -----------------------------------------------------------------


def test_the_reply_is_parsed_by_question() -> None:
    asked = [quality_check.CHECKS["qa"]] * 4
    verdicts = quality_check.parse(REPLY, asked)
    assert [verdicts[i].ok for i in range(4)] == [False, False, False, True]
    assert verdicts[1].note() == "quality check: no antecedent ('él' names no one)"


def test_a_check_not_asked_is_ignored() -> None:
    reply = '[{"index": 1, "fails": {"obvious": "general knowledge"}}]'
    verdicts = quality_check.parse(
        reply, [quality_check.CHECKS["unanswerable_property"]]
    )
    assert verdicts[0].ok


def test_an_unreadable_reply_is_no_verdict() -> None:
    with pytest.raises(LLMError):
        quality_check.parse("No puedo evaluar.", [("unanchored",)])
    with pytest.raises(LLMError):
        quality_check.parse('[{"index": 7, "fails": {}}]', [("unanchored",)])


# --- the check on a unit --------------------------------------------------------


def test_the_spanish_regressions_are_rejected_and_the_good_one_is_kept() -> None:
    checker = _Checker()
    kept, rejected, call = _screen(
        {"qa": [_pair(SOURCE_REF), _pair(PRONOUN), _pair(SEVERAL), _pair(GOOD)]},
        checker,
    )
    assert [p.question for p in kept["qa"]] == [GOOD]
    assert [p.question for p, _ in rejected["qa"]] == [SOURCE_REF, PRONOUN, SEVERAL]
    notes = [note for _, note in rejected["qa"]]
    assert notes[0] == "quality check: refers to the source ('Según el artículo')"
    assert notes[2].startswith("quality check: several correct answers")

    record = rejected["qa"][1][0].meta[quality_check.META]
    assert record["outcome"] == decisions.REMOVED
    assert record["language"] == "es"
    assert record["checks"]["unanchored"] == "fail"
    assert record["checks"]["source_reference"] == "pass"
    assert record["reasons"] == {"unanchored": "'él' names no one"}
    good = kept["qa"][0].meta[quality_check.META]
    assert good["outcome"] == decisions.KEPT
    assert set(good["checks"].values()) == {"pass"}

    # One call for the unit, to the writer's provider, charged to the writer.
    (asked,) = checker.calls
    assert asked["provider"] is PROVIDER
    assert asked["role"] == cost.WRITER
    assert asked["max_tokens"] == quality_check.TOKENS_PER_QUESTION * 4 + 100
    assert not asked.get("web_search")
    assert call["model"] == "w" and call["reply"] == REPLY
    assert call["cost_usd"] == 0.003


def test_a_quoted_fill_in_is_rejected() -> None:
    reply = '[{"index": 1, "fails": {"quote": "Bergara\'s own words"}}]'
    kept, rejected, _ = _screen(
        {"named_entity_masking": [_pair(QUOTE_FILL, "justicia")]}, _Checker(reply)
    )
    assert kept["named_entity_masking"] == []
    (pair, note), *_ = rejected["named_entity_masking"]
    assert note == "quality check: a quote (Bergara's own words)"


# Regression cases of the la diaria review (3-7.12.2026) and the Tempo review
# (29.11-2.12.2026), as they were asked. The model's verdict is stubbed: these
# pin that each new check is asked of the kind and its failure rejects.
TTIL_DEBT = (
    "One of the following three statements is FALSE. Identify which one.\n"
    "  A) Según Nicasio del Castillo, columnista de la diaria, el ingreso per "
    "cápita de Uruguay es de 27.600 dólares, el más alto de América Latina.\n"
    "  B) Nicasio del Castillo sostuvo que la deuda pública uruguaya, de 65,7% "
    "del PIB, es inferior a la de Austria (80,5%) y Francia (116%).\n"
    "  C) Nicasio del Castillo afirmó que la deuda pública uruguaya, de 65,7% "
    "del PIB, es incluso inferior a la de Alemania, que ubicó en 68,9%."
)
TTIL_DEBT_LIE = (
    "C) Nicasio del Castillo afirmó que la deuda pública uruguaya, de 65,7% del "
    "PIB, es incluso inferior a la de Alemania, que ubicó en 68,9%."
)
PREMISE_MALANG = (
    "Mengapa Pemerintah Kota Malang, Jawa Barat, menunda pembangunan pasar "
    "induk yang diumumkan pada November 2026?"
)
CENSUS = (
    f"{FILL_IN_PREFIX} Según los resultados definitivos del censo de 2023 en "
    "Uruguay, el ______ de la población declaró tener ascendencia afro o negra."
)
VIRAL_LOAD = (
    f"{FILL_IN_PREFIX} Entre quienes reciben tratamiento antirretroviral contra "
    "el VIH en Uruguay, el ______ alcanzó una carga viral indetectable."
)
FORECAST = (
    "¿Qué apoyo partidario puede obtener todavía el candidato del Partido "
    "Nacional a la intendencia de Cerro Largo?"
)
NO_REPLY = (
    "¿Cómo respondió el Ministerio de Economía y Finanzas a la consulta de la "
    "diaria sobre la deuda de la Intendencia de Cerro Largo en diciembre de 2026?"
)
TRIPLE_CROWN = (
    "El Boca Juniors del entrenador Rodolfo Arruabarrena buscaba la triple "
    "corona en diciembre de 2026. ¿A qué equipo había vencido en la final de la "
    "Copa Sudamericana y contra qué rival estaba programada su semifinal del "
    "Torneo Clausura del 6 de diciembre de 2026?"
)
TRIPLE_CROWN_GOLD = (
    "Boca Juniors había ganado la Copa Sudamericana frente a Atlético Mineiro. "
    "Su semifinal del Torneo Clausura estaba programada contra Rosario Central, "
    "como visitante, a las 22.00."
)

NEW_CHECK_CASES = [
    (
        "two_truths_one_lie",
        TTIL_DEBT,
        TTIL_DEBT_LIE,
        quality_check.OBVIOUS,
        "Germany's public debt is about 63% of GDP, widely known",
        "obvious without the article",
    ),
    (
        "false_premise",
        PREMISE_MALANG,
        "Malang terletak di Jawa Timur, bukan Jawa Barat.",
        quality_check.OBVIOUS,
        "Malang is in East Java, commonly known",
        "obvious without the article",
    ),
    (
        "numeric_masking",
        CENSUS,
        "10,4%",
        quality_check.BACKGROUND,
        "census 2023 results were published before the article",
        "a background fact known before the article",
    ),
    (
        "numeric_masking",
        VIRAL_LOAD,
        "83%",
        quality_check.NO_PERIOD,
        "no year for the viral load share",
        "a figure without its period",
    ),
    (
        "qa",
        FORECAST,
        "Todavía puede obtener el apoyo del Frente Amplio.",
        quality_check.OPINION,
        "'puede obtener todavía' is an analyst's forecast, not attributed",
        "an opinion or forecast as a fact",
    ),
    (
        "qa",
        NO_REPLY,
        "No respondió a la consulta.",
        quality_check.NEWSROOM,
        "the answer is that the ministry did not reply to la diaria",
        "about the outlet's own work",
    ),
    (
        "multihop_synthesis",
        TRIPLE_CROWN,
        TRIPLE_CROWN_GOLD,
        quality_check.BROADER,
        "'como visitante, a las 22.00' is not asked",
        "answer broader than the question",
    ),
]


@pytest.mark.parametrize(
    ("kind", "question", "answer", "code", "why", "label"), NEW_CHECK_CASES
)
def test_the_new_checks_reject_the_review_cases(
    kind: str, question: str, answer: str, code: str, why: str, label: str
) -> None:
    assert code in quality_check.CHECKS[kind]
    reply = json.dumps([{"index": 1, "fails": {code: why}}])
    checker = _Checker(reply)
    kept, rejected, _ = _screen({kind: [_pair(question, answer)]}, checker)
    assert kept[kind] == []
    ((pair, note),) = rejected[kind]
    assert note == f"quality check: {label} ({why})"
    record = pair.meta[quality_check.META]
    assert record["outcome"] == decisions.REMOVED
    assert record["checks"][code] == "fail"
    # The check is named in the prompt with what it needs to judge.
    (asked,) = checker.calls
    assert f"- {code}:" in asked["system"]
    assert code in asked["user"].split("Questions:", 1)[1]
    if code in (quality_check.OBVIOUS, quality_check.BACKGROUND, quality_check.BROADER):
        assert answer in asked["user"]


def test_a_lie_and_a_correction_are_shown_as_such() -> None:
    doc = _doc()
    user = quality_check.user_prompt(
        doc,
        doc.chunks[0],
        [
            ("two_truths_one_lie", _pair(TTIL_DEBT, TTIL_DEBT_LIE)),
            ("false_premise", _pair(PREMISE_MALANG, "Malang está en Java Oriental.")),
        ],
        "id",
    )
    assert "Language: Indonesian" in user
    assert "Statements:\n  A) Según Nicasio" in user
    assert f"Lie: {TTIL_DEBT_LIE}" in user
    assert "Correction: Malang está en Java Oriental." in user
    assert "Answer:" not in user


def test_a_new_check_not_asked_of_the_kind_is_ignored() -> None:
    # Only free-form answers are judged broader; a trap has no answer to know.
    reply = json.dumps(
        [
            {"index": 1, "fails": {"broader_answer": "lists two facts"}},
            {"index": 2, "fails": {"background_fact": "public statistic"}},
        ]
    )
    verdicts = quality_check.parse(
        reply,
        [quality_check.CHECKS["mcq"], quality_check.CHECKS["unanswerable_property"]],
    )
    assert verdicts[0].ok and verdicts[1].ok


@pytest.mark.parametrize("reply", [LLMError("down"), "not json at all"])
def test_a_failed_check_keeps_the_questions(reply: str | Exception) -> None:
    kept, rejected, _ = _screen({"qa": [_pair(PRONOUN), _pair(GOOD)]}, _Checker(reply))
    assert len(kept["qa"]) == 2 and rejected["qa"] == []
    for pair in kept["qa"]:
        record = pair.meta[quality_check.META]
        assert record["outcome"] == decisions.FAILED and record["error"]
        assert set(record["checks"].values()) == {"unchecked"}


def test_the_setting_turns_the_check_off() -> None:
    checker = _Checker()
    kept, rejected, call = _screen(
        {"qa": [_pair(PRONOUN)]}, checker, quality_check=False
    )
    assert checker.calls == [] and call == {}
    assert kept["qa"][0].meta == {} and rejected["qa"] == []


def test_the_model_setting_swaps_the_model_not_the_address() -> None:
    chosen = quality_check.provider(
        _settings(quality_check_model="google/gemini-flash-lite"), PROVIDER
    )
    assert chosen.model == "google/gemini-flash-lite"
    assert (chosen.url, chosen.role) == (PROVIDER.url, PROVIDER.role)
    assert quality_check.provider(_settings(), PROVIDER) is PROVIDER


# --- through a build -------------------------------------------------------------


@pytest.mark.needs_db
def test_a_build_stores_the_rejects_with_their_verdicts(
    monkeypatch: pytest.MonkeyPatch, clean: None
) -> None:
    written = json.dumps(
        [
            {"question": SOURCE_REF, "answer": "450 millones de pesos al año."},
            {"question": GOOD, "answer": "A 30 pesos."},
        ]
    )
    reply = json.dumps(
        [
            {"index": 1, "fails": {"source_reference": "'Según el artículo'"}},
            {"index": 2, "fails": {}},
        ]
    )
    checker = _Checker(reply)

    def chat(system: str, user: str, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        if system == quality_check.SYSTEM:
            return checker(system, user, **kwargs)
        return written, {"cost_usd": 0.01}

    monkeypatch.setattr(pipeline, "ChromaClient", ChromaStub)
    monkeypatch.setattr(pipeline, "load_documents", lambda *_: [_doc()])
    monkeypatch.setattr(pipeline, "chat", chat)
    monkeypatch.setattr(pipeline, "rotate", lambda *a, **k: _NoRotation())

    report = pipeline.generate_for_space(
        SpaceConfig(key=SPACE, url="http://space:8080", endpoint="ep"),
        generators=("qa",),
        settings=_settings(),
        job=JOB,
    )

    assert len(checker.calls) == 1
    assert "Language: Spanish" in checker.calls[0]["user"]
    assert report.kinds["qa"].written == 1
    assert report.kinds["qa"].dropped == {"quality check": 1}
    with session_scope() as session:
        rows = {
            row.question: row
            for row in session.execute(
                select(QaPair).where(QaPair.space == SPACE)
            ).scalars()
        }
        for row in rows.values():
            session.expunge(row)
    bad, good = rows[SOURCE_REF], rows[GOOD]
    assert bad.status == PairStatus.REJECTED.value
    assert bad.status_reason == StatusReason.QUALITY.value
    assert bad.status_note == (
        "quality check: refers to the source ('Según el artículo')"
    )
    assert bad.meta[quality_check.META]["checks"]["source_reference"] == "fail"
    assert good.status == PairStatus.PENDING.value
    # The call's texts sit on one pair of the unit, its id on both.
    records = [r.meta[quality_check.META] for r in (bad, good)]
    assert records[0]["call"] == records[1]["call"]
    assert sum("system" in r for r in records) == 1

    with session_scope() as session:
        listed = filter_view.job_filter(session, Job(id=JOB, target=SPACE))
    (decision,) = listed["items"]
    assert decision["reason_code"] == StatusReason.QUALITY.value
    assert decision["stage"] == decisions.WRITING
    assert decision["outcome"] == decisions.REMOVED


class _NoRotation:
    notes: list[str] = []

    def line(self) -> str:
        return ""
