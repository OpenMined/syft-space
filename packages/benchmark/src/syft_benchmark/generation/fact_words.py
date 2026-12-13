"""The content words two statements of a fact are compared by.

Shared by the repeated-fact check (``repeats.py``) and the "two truths, one
lie" pair check (``abstractive.py``).
"""

from __future__ import annotations

import re

from syft_benchmark.generation import gold

_WORD = re.compile(r"\w+")
# Words this long are compared by their first letters, as in ``gold.py``.
_PREFIX = 5
# Shorter words are function words in most languages ("de", "los", "the");
# a number is content at any length.
_MIN_LETTERS = 4


def content_words(text: str) -> frozenset[str]:
    """A text's content words, cut to their first letters."""
    tokens = _WORD.findall(gold.normalize(text))
    return frozenset(
        token[:_PREFIX]
        for token in tokens
        if any(ch.isdigit() for ch in token) or len(token) >= _MIN_LETTERS
    )


def has_digit(word: str) -> bool:
    return any(ch.isdigit() for ch in word)
