"""Checks on what the question writer sees and writes (review of Tempo,
29.11–02.12): the article text without the page's inserts, "two truths and a
lie" without a lie that retells a true statement, and no question whose
answer is an unanswered request for comment.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from syft_benchmark.generation import article_text, newsroom
from syft_benchmark.generation.abstractive import (
    LIE_PAIRED,
    TTIL_SYSTEM,
    clean_ttil,
    paired_truth,
)
from syft_benchmark.generation.generators import GENERATORS, writer_passage
from syft_benchmark.generation.pair import Pair
from syft_benchmark.sources import Chunk, Document

# --- the article text the writer sees -----------------------------------------

TEMPO_PAGE = """\
Tampilkan Ringkasan Artikel

KONTEN berisi klaim bahwa tiga negara akan menggugat Indonesia beredar di \
Facebook [arsip], Threads, dan Instagram pada 16 November 2026.

"Kami tidak akan menggugat," kata [Duta Besar] Penny Williams.

Hammam 'Izzuddin berkontribusi dalam penulisan artikel ini.

** Punya informasi atau klaim yang ingin Anda cek faktanya? Hubungi ChatBot \
kami.

Bersama Menjaga Kualitas Jurnalisme

Artikel Terkait

•••
"""


def test_link_captions_and_inserts_are_gone() -> None:
    clean = article_text.clean(TEMPO_PAGE)
    assert "Facebook, Threads, dan Instagram pada 16 November 2026." in clean
    assert "[arsip]" not in clean
    for insert in (
        "Tampilkan Ringkasan",
        "berkontribusi",
        "Punya informasi",
        "Menjaga Kualitas",
        "Artikel Terkait",
        "•••",
    ):
        assert insert not in clean
    # An editor's insertion in a quote is the story's own text.
    assert "[Duta Besar] Penny Williams" in clean


def test_reading_time_and_paywall_lines_of_la_diaria_are_gone() -> None:
    page = (
        "Mauricio Panizza - 2 minutos de lectura\n\n"
        "El Frente Amplio obtuvo 450.000 votos en Montevideo.\n\n"
        "## Creá una cuenta gratuita o ingresá para continuar leyendo\n"
        "Contenido exclusivo con tu suscripción de pago"
    )
    assert article_text.clean(page) == (
        "El Frente Amplio obtuvo 450.000 votos en Montevideo."
    )


def test_a_text_without_inserts_is_left_as_is() -> None:
    text = "  First line.\n\n\n\nSecond line [sic].  "
    assert article_text.clean(text) is text


def test_the_writer_sees_the_cleaned_chunk() -> None:
    chunk = Chunk(
        chunk_id="tempo_0",
        doc_id="tempo",
        chunk_index=0,
        text=TEMPO_PAGE,
        file_name="tempo.md",
        headings="",
    )
    doc = Document(
        doc_id="tempo",
        title="Cek Fakta",
        url="",
        source="Tempo",
        file_name="tempo.md",
        chunks=[chunk],
        published_at=datetime(2026, 11, 23, tzinfo=UTC),
    )
    for passage in (writer_passage(doc, chunk), writer_passage(doc, None)):
        assert "[arsip]" not in passage
        assert "Artikel Terkait" not in passage
        assert "16 November 2026" in passage


# --- two truths and a lie without a pair --------------------------------------

# Tempo 01.12 #48: the lie gives the deadline of the true statement A.
SCHEDULED = (
    "Pelantikan wakil presiden oleh Majelis Permusyawaratan Rakyat (MPR) "
    "dijadwalkan pada 11 Desember 2026, sementara tim ad hoc MPR diberi waktu "
    "hingga 7 Desember 2026 untuk merampungkan tata cara persidangan."
)
PAIRED_LIE = (
    "Tim ad hoc Majelis Permusyawaratan Rakyat (MPR) diberi waktu hingga "
    "9 Desember 2026 untuk merampungkan tata cara persidangan."
)
CANDIDATES = (
    "Andi Amran Sulaiman dan Sugiono menandatangani pakta integritas di "
    "kompleks parlemen pada 2 Desember 2026."
)
LONE_LIE = (
    "Ketua Majelis Permusyawaratan Rakyat (MPR) Ahmad Muzani menyebut sidang "
    "paripurna akan dihadiri 580 anggota Dewan Perwakilan Rakyat."
)
# The Atlantic, December 2026: one count told twice.
FBI_TRUE = (
    "The Atlantic's Michael Feinberg said he had worked as a "
    "counterintelligence specialist at the FBI for 15 years."
)
FBI_LIE = (
    "The Atlantic's Michael Feinberg said he had worked as a "
    "counterintelligence specialist at the FBI for 20 years."
)
FBI_OTHER = (
    "The Atlantic's Michael Feinberg wrote that Nvidia hired a former Chinese "
    "state contractor to run its Shanghai research lab."
)
FBI_THIRD = (
    "The Atlantic's Michael Feinberg wrote that the Commerce Department opened "
    "an export review of Nvidia's H20 chips in November 2026."
)


def test_a_lie_that_retells_a_true_statement_is_paired() -> None:
    assert paired_truth([SCHEDULED, PAIRED_LIE, CANDIDATES], 1) == 0
    assert paired_truth([FBI_TRUE, FBI_OTHER, FBI_LIE], 2) == 0


def test_statements_on_three_facts_are_not_paired() -> None:
    assert paired_truth([SCHEDULED, LONE_LIE, CANDIDATES], 1) is None
    # The shared attribution is not a shared fact.
    assert paired_truth([FBI_OTHER, FBI_LIE, FBI_THIRD], 1) is None


def _items(*statements: tuple[str, str]) -> list[dict[str, str]]:
    return [
        {"statement": text, "label": label, "source_detail": text[:40]}
        for text, label in statements
    ]


def test_clean_ttil_drops_a_paired_lie() -> None:
    items = _items((SCHEDULED, "truth"), (PAIRED_LIE, "lie"), (CANDIDATES, "truth"))
    document = f"{SCHEDULED} {CANDIDATES}"
    good, dropped = clean_ttil(items, 1, document)
    assert good == []
    assert [d.reason for d in dropped] == [LIE_PAIRED]
    assert dropped[0].answer == PAIRED_LIE

    items = _items((SCHEDULED, "truth"), (LONE_LIE, "lie"), (CANDIDATES, "truth"))
    good, dropped = clean_ttil(items, 1, document)
    assert len(good) == 1 and dropped == []


def test_the_writer_is_told_to_build_on_three_facts() -> None:
    flat = " ".join(TTIL_SYSTEM.split())
    assert "Pick three DIFFERENT facts first" in flat
    assert "Neither true statement may tell the fact the lie is built on" in flat


# --- the newsroom's own work --------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # Tempo 01.12: the answer is the unanswered request.
        "Kantor Pertanahan Kota Mojokerto tidak memberikan tanggapan apa pun. "
        "Permintaan konfirmasi dari Tempo tak kunjung direspons.",
        "Direktur Jenderal Perhubungan Udara Lukman Laisa belum menjawab "
        "permintaan penjelasan Tempo.",
        "OpenAI did not respond to the request for comment.",
        "The ministry declined to comment.",
        "El Ministerio del Interior no respondió la consulta de la diaria.",
    ],
)
def test_an_unanswered_request_is_found(text: str) -> None:
    assert newsroom.unanswered_request(text)


@pytest.mark.parametrize(
    "text",
    [
        # Attribution to a source the outlet spoke to is the source's fact.
        "Según una especialista consultada por la diaria, la parte comercial "
        "del acuerdo está en vigencia.",
        "Saat dihubungi Tempo, Syafruddin Karimi menyebut harga minyak sebagai "
        "penentu beban fiskal.",
        # Not responding to something else is news.
        "Pemerintah tidak menanggapi tuntutan buruh soal upah minimum 2027.",
    ],
)
def test_a_source_quoted_through_the_newsroom_is_not(text: str) -> None:
    assert not newsroom.unanswered_request(text)


def test_screen_drops_the_unanswered_request_only() -> None:
    no_reply = Pair(
        "Bagaimana tanggapan Kantor Pertanahan Kota Mojokerto atas permintaan "
        "konfirmasi Tempo pada 30 November 2026?",
        "Kantor Pertanahan Kota Mojokerto tidak memberikan tanggapan apa pun.",
        [],
        {},
    )
    reply = Pair(
        "Apa yang disampaikan Kantor Pertanahan Kota Mojokerto pada 30 November "
        "2026?",
        "Kantor Pertanahan membantah adanya setoran uang.",
        [],
        {},
    )
    kept, dropped = newsroom.screen("qa", [no_reply, reply])
    assert kept == [reply]
    assert [d.reason for d in dropped] == [newsroom.NO_RESPONSE]
    # A made-up option is no fact of the question.
    mcq = Pair(
        "Bagaimana Kantor Pertanahan menanggapi tuduhan setoran?\n"
        "  A) Membantah\n  B) Tidak menanggapi permintaan konfirmasi",
        "A) Membantah",
        ["B) Tidak menanggapi permintaan konfirmasi"],
        {},
    )
    assert newsroom.screen("mcq", [mcq]) == ([mcq], [])


@pytest.mark.parametrize(
    "writer", sorted(key for key, spec in GENERATORS.items() if spec.system)
)
def test_every_writer_is_told_to_leave_the_newsroom_alone(writer: str) -> None:
    flat = " ".join(GENERATORS[writer].system.format(n=2).split())
    assert "Never ask about the newsroom's own work" in flat
    assert "declined the outlet's request for comment" in flat
