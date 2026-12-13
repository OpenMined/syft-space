"""Weekdays next to dates: a hint in a fill-in, a mistake in the source.

Run after the years are added (``yearless.py``), before the paid checks:

* A fill-in whose blank is a date with a weekday next to it ("pada Rabu sore,
  ______" for "2 Desember 2026") is dropped: the weekday and the story's date
  give the answer away. So is one whose blank is only the publication year or
  month: a reader of the news guesses it.
* A question whose text, or a source sentence its gold rests on, gives a date
  with a weekday the calendar contradicts ("Kamis, 25 November 2026", a
  Wednesday) is dropped: the source is wrong about one of them, and which one
  is unknown.

A date without a year is wrong only if its weekday fits neither its last
occurrence by the publish date nor its next one; without a publish date it is
not checked. Weekday and month names of every
language in ``languages.WEEKDAYS`` and ``yearless.MONTHS`` are read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from syft_benchmark.generation import gold
from syft_benchmark.generation.extractive import FILL_IN_PREFIX
from syft_benchmark.generation.pair import Dropped, Pair
from syft_benchmark.generation.yearless import MONTHS, year_of
from syft_benchmark.languages import WEEKDAY_PATTERN, weekday
from syft_benchmark.sources import Document

# The drop reasons.
WEEKDAY_HINT = "a weekday next to a blanked date"
PUBLICATION_BLANK = "the blank is the publication year or month"
WRONG_WEEKDAY = "a date and a weekday that do not match"

_MASK = "______"
_FILL_INS = frozenset({"named_entity_masking", "numeric_masking", "temporal_masking"})
# The fields of ``meta`` that hold statements a reader or the judge sees.
_META_TEXTS = ("claims", "hop_facts", "key_facts", "source_detail")

_MONTH = "|".join(sorted(map(re.escape, MONTHS), key=len, reverse=True))
_YEAR_RE = r"(?:19|20)\d\d"
# "Rabu sore", "Monday morning": the part of the day after the weekday.
_PART_OF_DAY = r"(?:\s+(?:pagi|siang|sore|malam|morning|afternoon|evening|night))?"
# Between the weekday and the date: "Thursday, the 25th", "Donnerstag, den 25.".
_LINK = r"\s*,?\s*(?:(?:the|el|le|il|o|der|den|am|tanggal)\s+)?"

_DATED_RE = re.compile(
    rf"(?P<weekday>{WEEKDAY_PATTERN}){_PART_OF_DAY}{_LINK}"
    r"(?:"
    # "25 November 2026", "25 de noviembre de 2026", "25. November", "1er mars".
    r"(?P<day>[0-3]?\d)(?:st|nd|rd|th|er|º|°)?\.?\s+(?:de\s+|of\s+)?"
    rf"(?P<month>{_MONTH})\b(?:\s*,?\s+(?:de\s+)?(?P<year>{_YEAR_RE})\b)?"
    # "November 25, 2026".
    rf"|(?P<month2>{_MONTH})\.?\s+(?P<day2>[0-3]?\d)(?:st|nd|rd|th)?\b"
    rf"(?:\s*,?\s+(?P<year2>{_YEAR_RE})\b)?"
    r")",
    re.IGNORECASE,
)

# A weekday right before the blank, or right after it.
_BEFORE_BLANK = re.compile(
    rf"(?P<weekday>{WEEKDAY_PATTERN}){_PART_OF_DAY}{_LINK}$", re.IGNORECASE
)
_AFTER_BLANK = re.compile(rf"^[\s,(]*(?P<weekday>{WEEKDAY_PATTERN})", re.IGNORECASE)
# An answer that is (part of) a date: a month, a year, or a day number.
_DATE_PART = re.compile(
    rf"\b(?:{_MONTH})\b|\b{_YEAR_RE}\b|^[0-3]?\d(?:st|nd|rd|th|er|º)?\.?$",
    re.IGNORECASE,
)
_PUBLICATION_YEAR = re.compile(rf"^(?P<year>{_YEAR_RE})$")
_PUBLICATION_MONTH = re.compile(
    rf"^(?:(?:in|en|em|bulan)\s+)?(?P<month>{_MONTH})"
    rf"(?:\s*,?\s+(?:de\s+)?(?P<year>{_YEAR_RE}))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Mismatch:
    """A date with a weekday it does not fall on."""

    written: str
    actual: str


def mismatches(text: str, published: date | None) -> list[Mismatch]:
    """The dates in ``text`` whose weekday the calendar contradicts."""
    found: list[Mismatch] = []
    for match in _DATED_RE.finditer(text):
        stated = weekday(match.group("weekday"))
        month = MONTHS.get((match.group("month") or match.group("month2")).lower())
        if stated is None or month is None:
            continue
        day = int(match.group("day") or match.group("day2"))
        raw_year = match.group("year") or match.group("year2")
        if raw_year:
            years = [int(raw_year)]
        elif published is not None:
            # Either side of the publish date will do: "lunes 1 de marzo" in
            # a November story is next March.
            years = [
                year_of(month, day, published, -1),
                year_of(month, day, published, 1),
            ]
        else:
            continue
        try:
            dates = [date(year, month, day) for year in years]
        except ValueError:
            continue
        if all(when.weekday() != stated for when in dates):
            found.append(Mismatch(match.group(0), dates[0].strftime("%A %Y-%m-%d")))
    return found


def _bare(answer: str) -> str:
    return answer.strip().strip(" .,;:")


def weekday_hint(question: str, answer: str) -> bool:
    """Whether a fill-in's blank is a date with a weekday right next to it."""
    sentence = question.removeprefix(FILL_IN_PREFIX)
    if _MASK not in sentence or not _DATE_PART.search(_bare(answer)):
        return False
    before, _, after = sentence.partition(_MASK)
    for found in (_BEFORE_BLANK.search(before), _AFTER_BLANK.match(after)):
        if found is not None and weekday(found.group("weekday")) is not None:
            return True
    return False


def publication_blank(answer: str, published: date | None) -> bool:
    """Whether a fill-in's blank is only the publication year, or only the
    publication month (with its year or none)."""
    if published is None:
        return False
    text = _bare(answer)
    year = _PUBLICATION_YEAR.match(text)
    if year is not None:
        return int(year.group("year")) == published.year
    month = _PUBLICATION_MONTH.match(text)
    if month is None:
        return False
    same_year = month.group("year") is None or int(month.group("year")) == (
        published.year
    )
    return MONTHS[month.group("month").lower()] == published.month and same_year


def _strings(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)] if isinstance(value, str) else []


def _texts(key: str, pair: Pair, doc: Document | None, chunk_id: str) -> list[str]:
    """What the question shows and rests on: its text with the blank filled,
    answer, options, statements and the source sentences of its gold."""
    texts = [pair.question.replace(_MASK, pair.answer), pair.answer]
    texts += pair.distractors
    for name in _META_TEXTS:
        texts += _strings(pair.meta.get(name))
    if doc is not None:
        found = gold.build_gold(
            key, pair.question, pair.answer, pair.meta, doc, chunk_id, control=False
        )
        texts += [
            passage["text"]
            for item in found["evidence"]
            for passage in item["passages"]
        ]
    return texts


def screen(
    key: str,
    pairs: list[Pair],
    published: date | None,
    doc: Document | None = None,
    chunk_id: str = "",
) -> tuple[list[Pair], list[Dropped]]:
    """Drop one kind's questions with a weekday hint or a wrong weekday.

    ``doc`` and ``chunk_id`` locate the source sentences (``gold``); without
    ``doc`` only the question's own text is checked.
    """
    kept: list[Pair] = []
    dropped: list[Dropped] = []
    for pair in pairs:
        reason = ""
        if key in _FILL_INS:
            if weekday_hint(pair.question, pair.answer):
                reason = WEEKDAY_HINT
            elif publication_blank(pair.answer, published):
                reason = PUBLICATION_BLANK
        if not reason and any(
            mismatches(text, published) for text in _texts(key, pair, doc, chunk_id)
        ):
            reason = WRONG_WEEKDAY
        if reason:
            dropped.append(Dropped(reason, pair.question, pair.answer))
        else:
            kept.append(pair)
    return kept, dropped
