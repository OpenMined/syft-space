"""Whether a search result belongs to the gold: by article and by answer.

By article, a result counts when it comes from a gold file. By answer, it
counts when its text holds a gold passage. Both are independent of how the
dataset was chunked, so variants with different models and chunk sizes are
judged against the same gold.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher


@dataclass(frozen=True)
class MatchRule:
    """When a chunk holds a gold passage.

    A chunk holds a passage when the passage's tokens occur in it as one
    contiguous run. A passage split across a chunk boundary leaves each chunk
    only a part of it, so a contiguous run of at least ``overlap`` of the
    passage's tokens, and at least ``min_tokens`` tokens, also counts. With
    the default of one half, whichever chunk got the larger part matches.

    Attributes:
        overlap: The share of the passage's tokens the run must cover, in
            (0, 1]; 1 accepts only the whole passage
        min_tokens: The shortest partial run that counts, so that a common
            phrase shared by a short passage and an unrelated chunk does not
    """

    overlap: float = 0.5
    min_tokens: int = 8

    def __post_init__(self) -> None:
        if not 0 < self.overlap <= 1:
            raise ValueError(f"overlap must be in (0, 1], got {self.overlap}")
        if self.min_tokens < 1:
            raise ValueError(f"min_tokens must be positive, got {self.min_tokens}")


def normalize_text(text: str) -> str:
    """The text as it is compared: NFKC, case-folded, punctuation as spaces.

    Punctuation and symbols become spaces rather than vanish, so "co-founder"
    and "co founder" agree while two words never fuse into one. Format
    characters (soft hyphens, zero-width spaces) are dropped: they sit inside
    words.
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    out: list[str] = []
    for char in folded:
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        out.append(" " if category[0] in "PSZC" else char)
    return " ".join("".join(out).split())


def tokens(text: str) -> list[str]:
    """The normalized words of ``text``."""
    return normalize_text(text).split()


def longest_shared_run(passage: list[str], chunk: list[str]) -> int:
    """The length of the longest token run that occurs in both, in order."""
    if not passage or not chunk:
        return 0
    matcher = SequenceMatcher(None, passage, chunk, autojunk=False)
    return matcher.find_longest_match(0, len(passage), 0, len(chunk)).size


def passage_in_chunk(
    passage: list[str], chunk: list[str], rule: MatchRule | None = None
) -> bool:
    """Whether a tokenized chunk holds a tokenized passage under ``rule``."""
    rule = rule or MatchRule()
    size = len(passage)
    if size == 0:
        return False
    run = longest_shared_run(passage, chunk)
    if run == size:
        return True
    needed = max(rule.min_tokens, math.ceil(rule.overlap * size))
    return run >= needed


def same_file(left: str, right: str) -> bool:
    """Whether two file names name the same file.

    NFC, because the same accented name arrives composed from one system and
    decomposed from another. Case is kept: the corpus lives on a case-sensitive
    file system.
    """
    a = unicodedata.normalize("NFC", left.strip())
    b = unicodedata.normalize("NFC", right.strip())
    return bool(a) and a == b
