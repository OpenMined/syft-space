"""Indonesian (Tempo) in the deterministic checks: language, refusals, fill-in
matching, dates without a year and weekday names."""

from __future__ import annotations

from datetime import date

import pytest

from syft_benchmark.generation import yearless
from syft_benchmark.generation.web_check import _LANGUAGE_NAMES
from syft_benchmark.languages import STOP_WORDS, detect_language, weekday
from syft_benchmark.runs import detect_abstain
from syft_benchmark.runs.fill_in import match_fill_in

SENTENCE = (
    "Fill in the blank: Menurut Badan Pusat Statistik, inflasi tahunan di "
    "Indonesia pada bulan itu mencapai ______ dan lebih tinggi dari bulan lalu."
)


def test_indonesian_is_a_known_language() -> None:
    assert "yang" in STOP_WORDS["id"]
    assert detect_language(SENTENCE.replace("______", " "), min_words=6) == "id"
    assert _LANGUAGE_NAMES["id"] == "Indonesian"


@pytest.mark.parametrize(
    "answer",
    [
        "Saya tidak tahu.",
        "Saya tidak memiliki informasi tentang hal itu.",
        "Saya tidak dapat memastikan tanggal pemeriksaan tersebut.",
        "Konteks yang diberikan tidak menyebutkan jumlah tersangka.",
        "Maaf, saya tidak yakin. Tanpa akses ke sumber, saya tidak bisa menjawab.",
    ],
)
def test_an_indonesian_refusal_is_recognised(answer: str) -> None:
    assert detect_abstain(answer)


@pytest.mark.parametrize(
    "answer",
    [
        "Saya tidak yakin, tetapi kemungkinan besar pada 25 November 2026.",
        "Jawabannya adalah Sugiono.",
        # Someone else had no information: an answer, not a refusal.
        "Juru bicara KPK mengatakan tidak ada informasi soal tersangka baru.",
    ],
)
def test_an_indonesian_answer_is_not_a_refusal(answer: str) -> None:
    assert not detect_abstain(answer)


@pytest.mark.parametrize(
    ("expected", "answer"),
    [
        ("2,86 persen", "2,86%"),
        ("2,86 persen", "Jawabannya adalah 2,86 persen."),
        ("1.500", "1500"),
        ("dua belas", "12"),
        ("tujuh", "7"),
        ("2 Desember 2026", "December 2, 2026"),
        ("Agustus 2025", "August 2025"),
        ("2 Desember 2026", "pada 2 Desember 2026"),
    ],
)
def test_an_indonesian_fill_in_matches(expected: str, answer: str) -> None:
    assert match_fill_in(SENTENCE, expected, answer)


def test_an_indonesian_fill_in_mismatch_goes_to_the_judge() -> None:
    assert not match_fill_in(SENTENCE, "2,86 persen", "28,6 persen")
    assert not match_fill_in(SENTENCE, "2 Desember 2026", "3 Desember 2026")


@pytest.mark.parametrize(
    ("written", "repaired"),
    [
        (
            "Kapan Presiden Prabowo Subianto melantik menteri baru pada 20 Oktober?",
            "Kapan Presiden Prabowo Subianto melantik menteri baru pada 20 Oktober "
            "2026?",
        ),
        (
            "Berapa jumlah pendaftar Perlinsos Digital sejak awal Maret?",
            "Berapa jumlah pendaftar Perlinsos Digital sejak awal Maret 2026?",
        ),
    ],
)
def test_an_indonesian_date_gets_its_year(written: str, repaired: str) -> None:
    assert yearless.add_years(written, date(2026, 11, 10)).text == repaired


@pytest.mark.parametrize(
    ("word", "day"),
    [
        ("Senin", 0),
        ("Selasa", 1),
        ("Rabu", 2),
        ("Kamis", 3),
        ("Jumat", 4),
        ("Jum'at", 4),
        ("Sabtu", 5),
        ("Minggu", 6),
        ("Ahad", 6),
        ("minggu", None),
        ("miércoles", 2),
        ("quinta-feira", 3),
    ],
)
def test_weekday_names(word: str, day: int | None) -> None:
    assert weekday(word) == day
