"""The content fingerprint of an indexed document, scheme ``sha256-nfkc-nows``.

The benchmark computes the same fingerprint from the chunks it reads out of
Chroma (``syft_benchmark.sources.chroma.text_fingerprint``) and stores it with
each question's gold article. Both sides must agree bit for bit: a question
whose article no longer hashes the same is marked "article changed". The
shared test vectors in ``tests/fixtures/content_fingerprint_vectors.json``
pin the two implementations to one output.

The scheme: the document's chunk texts in ``chunk_index`` order, the overlap
prefix cut off each chunk after the first, an ETL header left at the start of
chunk 0 cut off when the source did not lift it into ``doc_*`` metadata,
concatenated, NFKC-normalised, every whitespace character removed, sha256 hex.
"""

from __future__ import annotations

import hashlib
import itertools
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, Final

FINGERPRINT_SCHEME: Final = "sha256-nfkc-nows"

# Chunk metadata keys written at ingest.
CONTENT_SHA256_KEY: Final = "syft_content_sha256"
CONTENT_SCHEME_KEY: Final = "syft_content_scheme"

# The front matter the local file source lifts into chunk metadata.
_DOC_PREFIX: Final = "doc_"
_NOT_HEADER: Final = frozenset({"doc_id"})

# The ETL header keys the benchmark's ``strip_header`` recognises.
_HEADER_KEYS: Final = frozenset(
    {
        "title",
        "source",
        "author",
        "url",
        "published_date",
        "ingested_at",
        "method",
        "tags",
        "category",
        "updated_at",
        "type",
        "feed_id",
    }
)


def without_overlap(texts: Sequence[str]) -> list[str]:
    """Chunk texts with the overlap cut off.

    With overlap, each chunk after the first starts with the tail of the one
    before it and a line break (``tail\\nown text``); the longest such prefix
    that ends the previous chunk is cut.
    """
    found = list(texts[:1])
    for previous, text in itertools.pairwise(texts):
        cut = 0
        at = text.find("\n")
        while 0 < at <= len(previous):
            if previous.endswith(text[:at]):
                cut = at + 1
            at = text.find("\n", at + 1)
        found.append(text[cut:])
    return found


def strip_header(text: str) -> str:
    """Chunk 0 without leading ``key: "value"`` header lines and ``---`` fences."""
    body: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        key, sep, _ = stripped.partition(":")
        if sep and not body and key.strip().lower() in _HEADER_KEYS:
            continue
        if not body and stripped in ("---", ""):
            continue
        body.append(line)
    return "\n".join(body).strip()


def _as_text(value: Any) -> str:
    if isinstance(value, list | tuple):
        return ", ".join(str(item).strip() for item in value if str(item).strip())
    return "" if value is None else str(value).strip()


def header_lifted(metadata: Mapping[str, Any]) -> bool:
    """Whether the chunk metadata carries a lifted header (non-empty ``doc_*``)."""
    return any(
        key.startswith(_DOC_PREFIX) and key not in _NOT_HEADER and _as_text(value)
        for key, value in metadata.items()
    )


def text_fingerprint(texts: Sequence[str]) -> str:
    """sha256 hex of the chunk texts, overlap cut, NFKC, whitespace removed."""
    joined = unicodedata.normalize("NFKC", "".join(without_overlap(texts)))
    body = "".join(joined.split())
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def document_fingerprint(texts: Sequence[str], *, lifted: bool) -> str:
    """The fingerprint of one document's chunk texts in ``chunk_index`` order.

    ``lifted``: the header went into ``doc_*`` metadata, so chunk 0 is body
    text as is; otherwise a header at its start is cut off first.
    """
    if not texts:
        return text_fingerprint([])
    first = texts[0] if lifted else strip_header(texts[0])
    return text_fingerprint([first, *texts[1:]])


def chunks_fingerprint(chunks: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    """``document_fingerprint`` of stored ``(text, metadata)`` chunks, any order."""
    ordered = sorted(chunks, key=lambda chunk: int(chunk[1].get("chunk_index") or 0))
    lifted = any(header_lifted(meta) for _, meta in ordered)
    return document_fingerprint([text or "" for text, _ in ordered], lifted=lifted)


__all__ = [
    "CONTENT_SCHEME_KEY",
    "CONTENT_SHA256_KEY",
    "FINGERPRINT_SCHEME",
    "chunks_fingerprint",
    "document_fingerprint",
    "header_lifted",
    "strip_header",
    "text_fingerprint",
    "without_overlap",
]
