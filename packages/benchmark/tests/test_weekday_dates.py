"""Weekdays next to dates: a fill-in whose blank the weekday gives away, and a
date whose weekday the calendar contradicts, are dropped before the checks.

Tempo 29.11–02.12: seven fill-ins blanked a date next to its weekday ("pada
Rabu sore, ______"), and one answer read "Kamis, 25 November 2026", a
Wednesday.
"""

from __future__ import annotations

from datetime import date

import pytest

from syft_benchmark.generation import weekdays
from syft_benchmark.generation.extractive import FILL_IN_PREFIX
from syft_benchmark.generation.pair import Pair
from syft_benchmark.sources import Chunk, Document

PUBLISHED = date(2026, 12, 1)


def _pair(question: str, answer: str, **meta: object) -> Pair:
    return Pair(question=question, answer=answer, distractors=[], meta=dict(meta))


def _fill_in(sentence: str, answer: str) -> Pair:
    return _pair(f"{FILL_IN_PREFIX} {sentence}", answer)


# --- the weekday next to the blank (1.3) ----------------------------------------


@pytest.mark.parametrize(
    ("sentence", "answer"),
    [
        (
            "Ketua MPR Ahmad Muzani mengatakan kedua menteri itu dijadwalkan "
            "hadir di kompleks parlemen pada Rabu sore, ______.",
            "2 Desember 2026",
        ),
        (
            "Namun permintaan konfirmasi itu tak kunjung direspons hingga Senin "
            "malam, ______.",
            "30 November 2026",
        ),
        ("The council approved the budget on Wednesday, ______.", "December 2"),
        ("El Parlamento aprobó la ley el miércoles ______.", "2 de diciembre"),
        ("Le Sénat a voté le texte mercredi ______.", "2 décembre 2026"),
        ("Der Bundestag stimmte am Mittwoch, den ______ zu.", "2. Dezember"),
        # The day alone, the month after the blank.
        ("Rapat digelar pada Kamis, ______ Desember 2026.", "3"),
        # The weekday after the blank.
        ("Rapat digelar pada ______ (Kamis) di Jakarta.", "3 Desember 2026"),
    ],
)
def test_a_blanked_date_next_to_its_weekday_is_dropped(
    sentence: str, answer: str
) -> None:
    kept, dropped = weekdays.screen(
        "temporal_masking", [_fill_in(sentence, answer)], PUBLISHED
    )
    assert not kept
    assert dropped[0].reason == weekdays.WEEKDAY_HINT


@pytest.mark.parametrize(
    ("sentence", "answer"),
    [
        # A name next to a weekday is not a date.
        (
            "Pada Senin, ______ menyerahkan dua nama calon wakil presiden.",
            "Prabowo Subianto",
        ),
        # The weekday is far from the blank.
        (
            "Pada Senin pagi rapat pimpinan MPR memutuskan mengundur jadwal "
            "rapat paripurna ke ______.",
            "11 Desember 2026",
        ),
        # "minggu" in lower case is "week".
        ("Proyek itu molor dua minggu ______.", "pada Oktober 2025"),
        ("Pembangunan flyover dimulai pada ______.", "Oktober 2025"),
    ],
)
def test_a_blank_without_a_weekday_hint_is_kept(sentence: str, answer: str) -> None:
    kept, dropped = weekdays.screen(
        "temporal_masking", [_fill_in(sentence, answer)], PUBLISHED
    )
    assert kept and not dropped


@pytest.mark.parametrize(
    ("answer", "dropped"),
    [
        ("2026", True),
        ("Desember 2026", True),
        ("diciembre", True),
        ("December 2026.", True),
        ("2025", False),
        ("November 2026", False),
        ("Desember 2025", False),
        ("2 Desember 2026", False),
    ],
)
def test_the_publication_year_or_month_as_the_blank_is_dropped(
    answer: str, dropped: bool
) -> None:
    pair = _fill_in("Peraturan itu diterbitkan pada ______ oleh Kementerian.", answer)
    _, out = weekdays.screen("temporal_masking", [pair], PUBLISHED)
    assert bool(out) is dropped
    if dropped:
        assert out[0].reason == weekdays.PUBLICATION_BLANK


def test_without_a_publish_date_the_year_blank_is_kept() -> None:
    pair = _fill_in("Peraturan itu diterbitkan pada ______ oleh Kementerian.", "2026")
    kept, _ = weekdays.screen("temporal_masking", [pair], None)
    assert kept == [pair]


def test_the_hint_checks_only_fill_ins() -> None:
    """A question asking for the date is no fill-in; its weekday is checked
    against the calendar only."""
    pair = _pair(
        "Pada tanggal berapa rapat paripurna MPR digelar?",
        "Rabu, 2 Desember 2026",
    )
    kept, dropped = weekdays.screen("qa", [pair], PUBLISHED)
    assert kept == [pair] and not dropped


# --- the weekday the calendar contradicts (1.4) ---------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Ia diperiksa pada Kamis, 25 November 2026.",
        "Ia diperiksa pada Kamis sore, 25 November 2026.",
        "Domingo 23 de noviembre de 2026",
        "He was questioned on Thursday, November 25, 2026.",
        "Il a été entendu le jeudi 25 novembre 2026.",
        "Er wurde am Donnerstag, den 25. November 2026 befragt.",
        "Foi ouvido na quinta-feira, 25 de novembro de 2026.",
        "È stato interrogato giovedì 25 novembre 2026.",
    ],
)
def test_a_date_on_another_weekday_is_found(text: str) -> None:
    assert weekdays.mismatches(text, PUBLISHED)


@pytest.mark.parametrize(
    "text",
    [
        "Ia diperiksa pada Rabu, 25 November 2026.",
        "SEJAK Senin pagi, 23 November 2026, sudah menggelinding kabar.",
        "He was questioned on Wednesday, November 25, 2026.",
        "el lunes 23 de noviembre de 2026",
        # No year: next March fits ("lunes 1º de marzo" of 2027).
        "Las clases empiezan el lunes 1º de marzo.",
        # "Minggu" is Sunday, "minggu" a week.
        "Pada Minggu, 29 November 2026, warga berkumpul.",
        "dua minggu 25 November 2026",
        # Not a date.
        "Pada Kamis, 25 orang ditangkap.",
    ],
)
def test_a_matching_or_unread_date_passes(text: str) -> None:
    assert not weekdays.mismatches(text, PUBLISHED)


def test_a_yearless_date_without_a_publish_date_is_not_checked() -> None:
    """25 November is a Wednesday in 2026 and a Thursday in 2027."""
    assert not weekdays.mismatches("pada Senin, 25 November", None)
    assert weekdays.mismatches("pada Senin, 25 November", PUBLISHED)
    assert not weekdays.mismatches("pada Kamis, 25 November", PUBLISHED)


def test_a_wrong_weekday_in_the_answer_drops_the_question() -> None:
    """Tempo 01.12 #62."""
    pair = _pair(
        "Pada tanggal berapa Ajun Komisaris Besar Syarif Muhammad Fitriansyah "
        "diperiksa penyidik Bareskrim Polri?",
        "Ia diperiksa pada Kamis, 25 November 2026.",
    )
    kept, dropped = weekdays.screen("qa", [pair], PUBLISHED)
    assert not kept
    assert dropped[0].reason == weekdays.WRONG_WEEKDAY


def test_a_wrong_weekday_in_a_statement_drops_the_question() -> None:
    pair = _pair(
        "Two truths and a lie",
        "B) x",
        claims=["Rapat digelar Kamis, 25 November 2026."],
    )
    _, dropped = weekdays.screen("two_truths_one_lie", [pair], PUBLISHED)
    assert dropped and dropped[0].reason == weekdays.WRONG_WEEKDAY


SOURCE = (
    "Direktur Tindak Pidana Umum Bareskrim Polri mengatakan Syarif diperiksa "
    "pada Kamis, 25 November 2026. Pemeriksaan itu berlangsung selama delapan "
    "jam di gedung Bareskrim. Rapat lain digelar pada Senin, 23 November 2026."
)
DOC = Document(
    doc_id="d1",
    title="Pemeriksaan",
    url="",
    source="Tempo",
    file_name="pemeriksaan.md",
    chunks=[
        Chunk(
            chunk_id="d1_0",
            doc_id="d1",
            chunk_index=0,
            text=SOURCE,
            file_name="pemeriksaan.md",
            headings="",
        )
    ],
)


def test_a_wrong_weekday_in_the_source_sentence_drops_the_question() -> None:
    """The question names no weekday; the sentence its answer comes from does.
    A question resting on another sentence of the passage is kept."""
    question = _pair(
        "Berapa lama pemeriksaan Syarif di gedung Bareskrim berlangsung?",
        "Pemeriksaan itu berlangsung selama delapan jam.",
    )
    kept, dropped = weekdays.screen("qa", [question], PUBLISHED, DOC, "d1_0")
    assert kept == [question] and not dropped

    asked = _pair(
        "Kapan Syarif diperiksa penyidik Bareskrim Polri?",
        "Syarif diperiksa pada 25 November 2026.",
    )
    kept, dropped = weekdays.screen("qa", [asked], PUBLISHED, DOC, "d1_0")
    assert not kept and dropped[0].reason == weekdays.WRONG_WEEKDAY
