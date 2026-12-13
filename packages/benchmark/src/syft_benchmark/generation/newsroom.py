"""Questions whose fact is the newsroom's unanswered request for comment.

"Did not respond to Tempo's request for confirmation" is the outlet's own
work, not news: the review of Tempo (29.11–02.12) found such answers among the
questions about the newsroom. The writer rule (``wording.NO_BYLINE_RULE``)
asks not to write them; this check drops those it still writes. A question
is dropped when its text with its answer both says someone did not respond
and names the request, the message or the call they did not respond to.
"""

from __future__ import annotations

import re

from syft_benchmark.generation import gold
from syft_benchmark.generation.pair import Dropped, Pair

# The drop reason.
NO_RESPONSE = "the answer is an unanswered request for comment"

SKIPPED = frozenset({"tiered_explanation"})

_NO_RESPONSE = re.compile(
    "|".join(
        (
            # English
            r"\b(?:did|has|had|have|does|do)(?: not|n't)(?: immediately)?"
            r" (?:respond|reply|answer|return|comment)",
            r"\bdeclined to (?:comment|respond|answer|be interviewed)",
            r"\bcould not be reached",
            r"\bnot available for comment",
            # Spanish
            r"\bno (?:respondi|contest|devolvi|atendi|quis)\w*",
            r"\bsin respuesta\b",
            r"\bdeclin\w* (?:hacer )?(?:comentarios|declaraciones)",
            # Indonesian
            r"\b(?:tidak|tak|belum)(?: (?:kunjung|juga|bersedia|mau))?"
            r" (?:menanggapi|merespons?|direspons?|ditanggapi|menjawab|dijawab"
            r"|membalas|dibalas|berkomentar|mengangkat"
            r"|memberikan (?:tanggapan|jawaban|keterangan|respons|konfirmasi"
            r"|komentar))\b",
        )
    )
)

_REQUEST = re.compile(
    "|".join(
        (
            # English
            r"\b(?:request|comment|inquir|interview|reached|message|email"
            r"|call|question)",
            # Spanish
            r"\b(?:consulta|pedido|solicitud|llamad|mensaje|entrevista"
            r"|pregunta|declaraciones|comentario)",
            # Indonesian
            r"\b(?:permintaan|konfirmasi|tanggapan|penjelasan|wawancara"
            r"|klarifikasi|komentar|pertanyaan|pesan|dihubungi|telepon)",
        )
    )
)


def unanswered_request(text: str) -> bool:
    """Whether ``text`` says someone did not respond to a request."""
    plain = gold.normalize(text)
    return bool(_NO_RESPONSE.search(plain) and _REQUEST.search(plain))


def _told(kind: str, pair: Pair) -> str:
    """The text a question states its fact in."""
    if kind in ("two_truths_one_lie", "unanswerable_property"):
        return pair.question
    if kind == "mcq":
        # The wrong options are made up.
        return f"{pair.question.split(chr(10), 1)[0]}\n{pair.answer}"
    return f"{pair.question}\n{pair.answer}"


def screen(kind: str, pairs: list[Pair]) -> tuple[list[Pair], list[Dropped]]:
    """Drop the questions built on an unanswered request for comment. A tiered
    explanation retells the whole story and is not screened."""
    if kind in SKIPPED:
        return pairs, []
    kept: list[Pair] = []
    dropped: list[Dropped] = []
    for pair in pairs:
        if unanswered_request(_told(kind, pair)):
            dropped.append(Dropped(NO_RESPONSE, pair.question, pair.answer))
        else:
            kept.append(pair)
    return kept, dropped
