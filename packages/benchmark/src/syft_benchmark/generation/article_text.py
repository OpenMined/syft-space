"""An article's text as the question writer sees it: without the page's
service inserts.

The collector keeps some of the page around the story: link captions
("Facebook [arsip]"), the outlet's subscription, feedback and related-story
blocks, contributor and reading-time lines. A question built on them asks
about the page, not the news (Tempo 02.12 #9 kept "[arsip]" in a question).
Only the writer's view is cleaned: the index the endpoint answers from keeps
the text as collected.
"""

from __future__ import annotations

import re

# A link caption in brackets: "[arsip]" (Tempo's archive links), "[archive]".
_CAPTION = re.compile(
    r"[ \t]*\[(?:arsip|archive[sd]?|archivo|arquivo|tautan|link)\]", re.IGNORECASE
)

# A whole line that is an insert, matched after its markdown marks.
_INSERT = re.compile(
    "|".join(
        (
            # Tempo
            r"tampilkan ringkasan artikel",
            r"berita tempo plus",
            r"artikel (?:terkait|terbaru|trending)",
            r"podcast (?:rekomendasi tempo|terkait|terbaru)",
            r"multimedia",
            r"bersama menjaga kualitas jurnalisme",
            r"kami percaya jurnalisme yang berkualitas .*",
            r"berlangganan tempo\+ .*",
            r"akses (?:edisi mingguan|penuh seluruh artikel) .*",
            r"baca dengan lebih sedikit gangguan iklan",
            r"fitur baca cepat .*",
            r"anda mendukung independensi jurnalisme .*",
            r"punya informasi atau klaim yang ingin anda cek faktanya\? .*",
            r"(?:baca juga|pilihan editor)\s*:.*",
            r".{0,200} berkontribusi dalam penulisan artikel ini\..*",
            r"[•·]{3,}",
            # la diaria
            r"cre[aá] una cuenta gratuita o ingres[aá] para continuar leyendo",
            r"contenido exclusivo con tu suscripci[oó]n de pago",
            r"(?:le[eé] tambi[eé]n|leer m[aá]s)\s*:.*",
            r".{0,80} - \d+ minutos? de lectura",
            # Any outlet
            r"advertisement",
            r"(?:read more|read also|related)\s*:.*",
        )
    ),
    re.IGNORECASE,
)
_MARKS = re.compile(r"^[\s#>*_\-]+|[\s*_]+$")
_BLANK_RUN = re.compile(r"\n{3,}")


def _insert(line: str) -> bool:
    return bool(_INSERT.fullmatch(_MARKS.sub("", line)))


def clean(text: str) -> str:
    """``text`` without link captions and insert lines; unchanged when it
    holds neither."""
    lines = text.split("\n")
    kept = [_CAPTION.sub("", line) for line in lines if not _insert(line)]
    if kept == lines:
        return text
    return _BLANK_RUN.sub("\n\n", "\n".join(kept)).strip()
