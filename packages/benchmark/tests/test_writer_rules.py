"""The writer rules from the la diaria review of 17.11: attributed claims, no
bylines or bios, tight gold answers, the outlet's own reporting, false
premises only on an explicit contradiction and with varied openings, and
the year in every date. And the rules that keep the quality check's
rejects from being written at all (Tempo 29.11–02.12, la diaria 3–7.12): news
rather than background, attributed forecasts, figures with their period,
fill-in blanks that no weekday or publish date gives away, false premises and
lies common knowledge does not catch, traps the whole story does not
answer.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest

from syft_benchmark.config import Settings
from syft_benchmark.generation import pipeline
from syft_benchmark.generation.extractive import COMBINED_SYSTEM
from syft_benchmark.generation.generators import (
    GENERATORS,
    Scope,
    document_prompt,
    user_prompt,
    user_prompt_parts,
)
from syft_benchmark.generation.wording import (
    ANCHOR_RULE,
    ATTRIBUTION_RULE,
    FILL_IN_DATE_RULE,
    FILL_IN_TIME_RULE,
    NAMING_RULE,
    NEWS_RULE,
    NO_BYLINE_RULE,
    OWN_JOURNALISM_RULE,
    PERIOD_RULE,
    TIGHT_ANSWER_RULE,
    WHOLE_STORY_RULE,
)
from syft_benchmark.llm.roles import Provider
from syft_benchmark.sources import Chunk, Document

PROMPTS = {
    key: spec.system.format(n=2) for key, spec in GENERATORS.items() if spec.system
}
PROMPTS["fill_in"] = COMBINED_SYSTEM.format(n=2)


@pytest.mark.parametrize("writer", sorted(PROMPTS))
def test_every_writer_skips_bylines_and_copy_from_others(writer: str) -> None:
    # Review T5, T6 (author bios) and 29, 41, 45, 60, 72 (another outlet's fact).
    assert NO_BYLINE_RULE in PROMPTS[writer]
    assert OWN_JOURNALISM_RULE in PROMPTS[writer]


@pytest.mark.parametrize(
    "writer",
    [
        "qa",
        "mcq",
        "two_truths_one_lie",
        "multihop_synthesis",
        "tiered_explanation",
        "false_premise",
    ],
)
def test_writers_of_claims_keep_them_attributed(writer: str) -> None:
    # Review 28, 33, 68: a claim written as fact.
    assert ATTRIBUTION_RULE in PROMPTS[writer]


@pytest.mark.parametrize(
    "writer", ["qa", "mcq", "false_premise", "unanswerable_property"]
)
def test_only_the_story_itself_is_never_named_as_a_source(writer: str) -> None:
    flat = " ".join(PROMPTS[writer].split())
    assert '"according to the article"' in flat
    assert '"according to ..."' not in flat


@pytest.mark.parametrize("writer", ["qa", "multihop_synthesis"])
def test_free_answers_hold_only_what_is_asked(writer: str) -> None:
    # Review 25, 46: the gold answer wider than the question.
    assert TIGHT_ANSWER_RULE in PROMPTS[writer]


def test_a_false_premise_needs_an_explicit_contradiction_and_varied_openings() -> None:
    flat = " ".join(PROMPTS["false_premise"].split())
    # Review 53: a premise the fragment does not refute.
    assert "states explicitly, in words that rule it out" in flat
    assert "nor on a claim that could be true alongside what the fragment says" in flat
    assert "return fewer questions" in flat
    # Every false premise of the review opened "¿Por qué…?".
    assert 'at most one may start with "Why" ("¿Por qué...?")' in flat
    assert "copies, verbatim, a sentence of the fragment" in flat


def test_every_date_carries_its_year() -> None:
    assert '"el 20 de octubre de 2026"' in " ".join(ANCHOR_RULE.split())
    assert '"el 20 de octubre"' in FILL_IN_TIME_RULE
    for writer, prompt in PROMPTS.items():
        if writer != "fill_in":
            assert ANCHOR_RULE in prompt, writer


def test_the_rules_hold_no_braces() -> None:
    for rule in (
        ANCHOR_RULE,
        ATTRIBUTION_RULE,
        FILL_IN_DATE_RULE,
        NAMING_RULE,
        WHOLE_STORY_RULE,
        NEWS_RULE,
        NO_BYLINE_RULE,
        OWN_JOURNALISM_RULE,
        PERIOD_RULE,
        TIGHT_ANSWER_RULE,
    ):
        assert not re.search(r"[{}]", rule)


def test_the_language_rule_closes_the_shared_rules() -> None:
    for key in ("qa", "mcq"):
        rules = GENERATORS[key].system.split("Rules:\n", 1)[1]
        assert "13. Write the question and the answer in the SAME language" in rules


# --- the quality check's rejects, prevented in the prompts ---------------------


def _flat(writer: str) -> str:
    return " ".join(PROMPTS[writer].split())


@pytest.mark.parametrize(
    "writer", ["fill_in", "qa", "mcq", "two_truths_one_lie", "multihop_synthesis"]
)
def test_writers_build_on_news_not_background(writer: str) -> None:
    # Quality check: obvious without the article, a background fact.
    assert NEWS_RULE in PROMPTS[writer]
    flat = " ".join(NEWS_RULE.split())
    assert "Never on background a reader could know before the publish date" in flat
    assert "who holds an office" in flat
    assert "must not know the answer, nor guess it from the wording" in flat


@pytest.mark.parametrize(
    "writer",
    [
        "fill_in",
        "qa",
        "mcq",
        "two_truths_one_lie",
        "multihop_synthesis",
        "false_premise",
        "unanswerable_property",
    ],
)
def test_figures_carry_their_period(writer: str) -> None:
    # Quality check: a figure without its period.
    assert PERIOD_RULE in PROMPTS[writer]
    assert '"unemployment in October 2026"' in PERIOD_RULE


def test_forecasts_stay_attributed_and_never_found_a_control() -> None:
    # Quality check: an opinion or a forecast as a fact.
    flat = " ".join(ATTRIBUTION_RULE.split())
    assert "forecast, prediction" in flat
    assert "never turn it into established fact or an outcome" in flat
    for writer in ("false_premise", "unanswerable_property"):
        assert "Never ask for, or build the question on, an opinion" in _flat(writer)
    assert (
        "opinions, assessments, predictions or forecasts the sentence does not "
        "attribute" in _flat("fill_in")
    )


def test_a_question_on_several_facts_asks_for_each() -> None:
    # Quality check: an answer broader than the question.
    flat = " ".join(TIGHT_ANSWER_RULE.split())
    assert "no time, place, amount, purpose or name the question does not" in flat
    assert "A question on several facts asks for each fact its answer gives." in flat


def test_false_premises_and_lies_escape_common_knowledge() -> None:
    # Quality check: obvious for a false premise and a two-truths lie.
    assert "must not spot the false detail from common knowledge" in _flat(
        "false_premise"
    )
    ttil = _flat("two_truths_one_lie")
    assert "neither the web nor common knowledge catches it" in ttil
    # The paired lie, with the example of Tempo 01.12.
    assert "Pick three DIFFERENT facts first" in ttil
    assert '"... until Dec 9, 2026" the lie' in ttil


def test_the_fill_in_blank_is_no_date_the_story_gives_away() -> None:
    assert FILL_IN_DATE_RULE in PROMPTS["fill_in"]
    flat = " ".join(FILL_IN_DATE_RULE.split())
    assert "Never blank only the year or the month of the Published date" in flat
    assert '"Peñarol es el campeón uruguayo ______" for 2026' in flat
    assert "Never blank a date, or a part of one, with a weekday next to it" in flat


# --- what the writer is shown ------------------------------------------------


def _chunk(index: int, text: str) -> Chunk:
    return Chunk(
        chunk_id=f"tempo_{index}",
        doc_id="tempo",
        chunk_index=index,
        text=text,
        file_name="tempo.md",
        headings="",
    )


# Tempo 01.12: 25 November 2026 is a Wednesday.
MISDATED = "Rapat paripurna DPR digelar pada Kamis, 25 November 2026."
DATED = "Rapat Badan Musyawarah DPR digelar pada Rabu, 2 Desember 2026."


def _doc(*chunks: Chunk) -> Document:
    return Document(
        doc_id="tempo",
        title="Pelantikan Wakil Presiden",
        url="",
        source="Tempo",
        file_name="tempo.md",
        chunks=list(chunks),
        published_at=datetime(2026, 12, 3, tzinfo=UTC),
    )


def test_the_writer_is_told_which_dates_have_a_wrong_weekday() -> None:
    chunk = _chunk(0, f"{MISDATED} {DATED}")
    doc = _doc(chunk)
    for prompt in (user_prompt(doc, chunk, 2), document_prompt(doc, 2)):
        note = prompt.split("contradicts; build nothing on the sentences", 1)
        assert len(note) == 2, prompt
        assert (
            '- "Kamis, 25 November 2026" (the calendar: Wednesday 2026-11-25)'
            in (note[1])
        )
        assert "Rabu, 2 Desember" not in note[1]
        assert prompt.endswith("Generate exactly 2 pairs.") or prompt.endswith(
            "Generate 2."
        )


def test_without_a_wrong_weekday_the_prompt_has_no_note() -> None:
    chunk = _chunk(0, DATED)
    doc = _doc(chunk)
    prompt = user_prompt(doc, chunk, 2)
    assert "calendar" not in prompt
    assert prompt.endswith(f'{DATED}\n"""\n\nGenerate exactly 2 pairs.')
    assert document_prompt(doc, 1).endswith(f'{DATED}\n"""\n\nGenerate 1.')


def test_every_chunk_writer_sees_the_whole_story() -> None:
    # A trap the rest of the article answers fails the gate; a fragment names
    # an event, an abbreviation or a person no better than the rest of the
    # story does (la diaria, The Atlantic 13-15.12: ambiguous entities).
    first = _chunk(0, DATED)
    rest = _chunk(1, "Ketua DPR Puan Maharani memimpin rapat itu.")
    doc = _doc(first, rest)
    for key, spec in GENERATORS.items():
        assert spec.whole_story is (spec.scope is Scope.CHUNK), key
    shown = user_prompt(doc, first, 2, whole_story=True)
    assert "The whole story:" in shown
    assert "Puan Maharani" in shown
    assert "Puan Maharani" not in user_prompt(doc, first, 2)
    assert "absent from the fragment and from the whole story" in _flat(
        "unanswerable_property"
    )


def test_the_whole_story_comes_first_and_the_fragment_last() -> None:
    # Calls on one article share everything up to the fragment, so a
    # provider's prompt cache can serve it (``writer_prompt_cache``).
    first = _chunk(0, DATED)
    second = _chunk(1, "Ketua DPR Puan Maharani memimpin rapat itu.")
    doc = _doc(first, second)
    shared, own = user_prompt_parts(doc, first, 2, whole_story=True)
    assert shared + own == user_prompt(doc, first, 2, whole_story=True)
    assert shared.startswith("Document: Pelantikan Wakil Presiden\n")
    assert "The whole story:" in shared and "Puan Maharani" in shared
    assert "Fragment:" not in shared
    assert own.index("Fragment:") < own.index(DATED)
    assert own.endswith(f'{DATED}\n"""\n\nGenerate exactly 2 pairs.')
    # Another passage, another count: the same shared part.
    other, mine = user_prompt_parts(doc, second, 3, whole_story=True)
    assert other == shared
    assert "Puan Maharani" in mine and DATED not in mine
    # Without the whole story nothing is shared.
    assert user_prompt_parts(doc, first, 2)[0] == ""


def _writer_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    users: list[str] = []

    def fake_chat(system: str, user: str, **_: object) -> tuple[str, dict]:
        users.append(user)
        return "[]", {}

    monkeypatch.setattr(pipeline, "chat", fake_chat)
    return users


def test_the_writer_calls_send_the_whole_story(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    users = _writer_calls(monkeypatch)
    first = _chunk(0, DATED)
    doc = _doc(first, _chunk(1, "Ketua DPR Puan Maharani memimpin rapat itu."))
    role = Provider(role="generator", url="http://llm/v1", api_key="", model="m")
    conf = Settings()
    pipeline._extractive_for_chunk(doc, first, ("named_entity_masking",), conf, role)
    pipeline._run_llm_generator(GENERATORS["mcq"], doc, first, conf, role)
    assert len(users) == 2
    for user in users:
        assert "The whole story:" in user
        assert "Puan Maharani" in user
    # Both calls repeat the same opening: the article, not the kind or passage.
    shared = user_prompt_parts(doc, first, 2, whole_story=True)[0]
    assert all(user.startswith(shared) for user in users)


# --- naming: people, abbreviations, events -------------------------------------


@pytest.mark.parametrize("writer", sorted(PROMPTS))
def test_every_writer_names_people_abbreviations_and_events(writer: str) -> None:
    # Quality check, ambiguous entity: "el partido", "la última encuesta",
    # Urupabol, a surname (la diaria, The Atlantic 13-15.12).
    assert NAMING_RULE in PROMPTS[writer]


def test_the_naming_rule_pins_events_and_skips_unexplained_abbreviations() -> None:
    flat = " ".join(NAMING_RULE.split())
    assert "Name a person by full name and role the first time" in flat
    assert '"Indonesian President Prabowo Subianto"' in flat
    assert "unless any reader abroad knows it (UN, NATO, FIFA)" in flat
    assert "(a match, tournament, poll or survey, meeting, session, election)" in flat
    assert "with its date, year included, and its competition or body" in flat
    assert '"la encuesta de Equipos Consultores de noviembre de 2026"' in flat
    assert 'never "el partido", "la última encuesta"' in flat
    assert "never spells out an abbreviation or leaves an event undated" in flat
    assert "build nothing on it" in flat
    # Stated once: the anchor rule keeps time and authorship only.
    assert "Prabowo" not in ANCHOR_RULE


@pytest.mark.parametrize(
    "writer",
    [
        key
        for key in sorted(PROMPTS)
        if key == "fill_in" or GENERATORS[key].scope is Scope.CHUNK
    ],
)
def test_chunk_writers_build_on_the_fragment_and_name_from_the_story(
    writer: str,
) -> None:
    assert WHOLE_STORY_RULE in PROMPTS[writer]
    flat = " ".join(WHOLE_STORY_RULE.split())
    assert 'The text under "The whole story" is context only' in flat
    assert "on the fragment alone, which is one part of it" in flat
    assert "an event's date and competition or body" in flat
    assert "to tell the news this story reports from the background" in flat


@pytest.mark.parametrize("writer", ["multihop_synthesis", "tiered_explanation"])
def test_document_writers_get_no_whole_story_rule(writer: str) -> None:
    assert WHOLE_STORY_RULE not in PROMPTS[writer]


def test_a_fill_in_adds_from_the_story_in_brackets_never_by_the_blank() -> None:
    flat = _flat("fill_in")
    assert "and the fragment or the whole story says more" in flat
    assert (
        '"el partido [Peñarol-Nacional del Torneo Clausura, 30 de noviembre de '
        '2026]"' in flat
    )
    assert "never next to the blank" in flat
    assert (
        "The sentence stays verbatim; whatever the whole story adds goes in "
        "square brackets." in flat
    )
