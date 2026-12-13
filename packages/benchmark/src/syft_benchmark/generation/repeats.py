"""Questions that ask a fact another question already asks.

Each kind is written by its own call, so a fill-in, a choice question and an
open question can all come down to one figure of the same sentence; the
manual review of la diaria (17.11) found 7 such repeats in 93 questions. A
repeated fact weighs twice in the score and tells nothing new about the
corpus. The Tempo review (29.11–02.12) found more: a statement of "two truths
and a lie" against a choice question, a false premise against a fill-in, and
one schedule asked from two articles in two runs.

A question's fact is what its gold answer adds to the question (its content
words less the question's own) and the source sentences its gold evidence
(``gold.py``) puts it in. "Two truths and a lie" has three facts: the detail
its lie alters and each true statement. A false premise's fact is the
sentence it is built on: its correction and its grounds.

Two questions of one article repeat each other when they share an evidence
sentence and the smaller fact is at least ``MIN_SHARE`` inside the other;
when either was not located, only when the facts are near equal. Questions of
two articles rarely share a sentence: they repeat each other when their
answers agree (numbers included) and they say much the same thing as a whole
(``CROSS_SHARE``). An article's question is compared with every stored
question of its cohort from the same article, and with those of other
articles written in the last ``CROSS_ARTICLE_DAYS``: the daily runs a
combined run takes together build into one cohort.

The question written later is rejected as written; the earlier one stays.
Kinds without a fact of their own are not compared: an unanswerable question
has no answer, a tiered explanation covers the article's key facts by design.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select

from syft_benchmark.config import PairStatus, Settings
from syft_benchmark.db import QaPair, session_scope
from syft_benchmark.generation import gold
from syft_benchmark.generation.abstractive import TTIL_HEAD
from syft_benchmark.generation.extractive import FILL_IN_PREFIX
from syft_benchmark.generation.fact_words import content_words, has_digit

# The build's drop reason and the start of a rejected pair's note.
REPEATED_FACT = "repeated fact"
# ``meta`` key of a rejected repeat: the question it repeats.
META = "repeats"

SKIPPED = frozenset({"unanswerable_property", "tiered_explanation"})
_ROLES = frozenset({gold.ANSWER, gold.CORRECTION, gold.HOP})

# Share of the smaller fact's words the other must hold.
MIN_SHARE = 0.6
# Without a shared sentence to anchor them, facts must be near equal.
_NEAR_EQUAL = 0.8
# Questions of two articles: the share of the smaller answer's words the
# other must hold, and of the smaller statement (question and answer).
CROSS_FACT_SHARE = 0.5
CROSS_SHARE = 0.6
# A statement this short says too little to match across articles.
_MIN_STATEMENT = 5
# How far back questions of other articles are compared.
CROSS_ARTICLE_DAYS = 7
# Stored questions read per query.
_BATCH = 500

_YEAR = re.compile(r"^(19|20)\d\d$")


def _undated(words: frozenset[str]) -> frozenset[str]:
    """Less the years: one the anchor rule added says when, not what."""
    dated = frozenset(w for w in words if _YEAR.match(w))
    return words - dated if words - dated else words


@dataclass(frozen=True, slots=True)
class Part:
    """One fact a question tests: what its answer adds, all it states, and
    the source sentences it rests on."""

    words: frozenset[str]
    statement: frozenset[str] = frozenset()
    passages: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Fact:
    """One question's facts."""

    generator: str
    question: str
    parts: tuple[Part, ...]
    # The article; empty — not known, compared as the same article.
    doc_id: str = ""
    # Empty for a question not stored yet.
    qa_id: str = ""

    @property
    def words(self) -> frozenset[str]:
        """Every part's words."""
        return frozenset().union(*(part.words for part in self.parts))

    def record(self) -> dict[str, Any]:
        """What a rejected repeat keeps of the question it repeats."""
        return {
            "qa_id": self.qa_id or None,
            "generator": self.generator,
            "question": self.question,
        }

    def note(self) -> str:
        """``repeated fact: the answer of qa "…"``."""
        shown = (
            self.question if len(self.question) <= 160 else self.question[:157] + "…"
        )
        return f'{REPEATED_FACT}: the answer of {self.generator} "{shown}"'


def _passages(items: Iterable[dict[str, Any]]) -> frozenset[str]:
    return frozenset(
        gold.normalize(str(p.get("text") or ""))
        for item in items
        for p in item.get("passages") or []
        if isinstance(p, dict) and p.get("text")
    )


def _evidence(items: Iterable[Any], roles: frozenset[str]) -> list[dict[str, Any]]:
    return [i for i in items if isinstance(i, dict) and i.get("role") in roles]


def _part(asked: str, given: str, passages: frozenset[str]) -> Part | None:
    question = content_words(asked)
    answered = _undated(content_words(given))
    words = (answered - question) or answered
    if not words:
        return None
    return Part(words, _undated(question | answered), passages)


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _ttil_parts(
    answer: str, meta: dict[str, Any], evidence: list[Any]
) -> list[Part | None]:
    """The detail the lie alters, and each true statement."""
    detail = str(meta.get("source_detail") or "").strip()
    parts = [_part("", detail or answer, _passages(_evidence(evidence, _ROLES)))]
    claims = _evidence(evidence, frozenset({gold.CLAIM}))
    for claim in _strings(meta.get("claims")):
        own = [item for item in claims if item.get("target") == claim]
        parts.append(_part("", claim, _passages(own)))
    return parts


def _sides(generator: str, question: str, answer: str) -> tuple[str, str]:
    """What the question states and what its gold answer gives."""
    if generator == "mcq":
        stem = question.split("\n", 1)[0]
        head, sep, rest = answer.partition(") ")
        return stem, rest if sep and len(head) == 1 else answer
    if question.startswith(FILL_IN_PREFIX):
        return question[len(FILL_IN_PREFIX) :], answer
    return question, answer


def fact_of(
    generator: str,
    question: str,
    answer: str,
    meta: dict[str, Any],
    evidence: Iterable[dict[str, Any]],
    qa_id: str = "",
    doc_id: str = "",
) -> Fact | None:
    """The facts a question asks; None — a kind not compared, or no words."""
    if generator in SKIPPED:
        return None
    found = list(evidence)
    passages = _passages(_evidence(found, _ROLES))
    parts: list[Part | None]
    if generator == "two_truths_one_lie" or question.startswith(TTIL_HEAD):
        parts = _ttil_parts(answer, meta, found)
    elif generator == "false_premise":
        # The sentence the premise contradicts, less what the question says.
        grounds = " ".join(_strings(meta.get("claims")))
        parts = [_part(question, f"{answer} {grounds}", passages)]
    else:
        asked, given = _sides(generator, question, answer)
        parts = [_part(asked, given, passages)]
    kept = tuple(part for part in parts if part is not None)
    if not kept:
        return None
    return Fact(generator, question, kept, doc_id, qa_id)


def _share(a: frozenset[str], b: frozenset[str]) -> float:
    smaller = min(len(a), len(b))
    return len(a & b) / smaller if smaller else 0.0


def _numbers_agree(a: frozenset[str], b: frozenset[str]) -> bool:
    """Whether the numbers of one answer are among the other's."""
    x = frozenset(w for w in a if has_digit(w))
    y = frozenset(w for w in b if has_digit(w))
    return not x or not y or x <= y or y <= x


def _same_part(new: Part, old: Part, *, one_article: bool) -> bool:
    if not new.words & old.words:
        return False
    if new.passages & old.passages:
        # One sentence, in one article or copied into two.
        return _share(new.words, old.words) >= MIN_SHARE
    if not one_article:
        return (
            _numbers_agree(new.words, old.words)
            and _share(new.words, old.words) >= CROSS_FACT_SHARE
            and min(len(new.statement), len(old.statement)) >= _MIN_STATEMENT
            and _share(new.statement, old.statement) >= CROSS_SHARE
        )
    if new.passages and old.passages:
        return False
    if min(len(new.words), len(old.words)) < 2:
        return False
    return len(new.words & old.words) / len(new.words | old.words) >= _NEAR_EQUAL


def repeated(new: Fact, old: Fact) -> bool:
    """Whether ``new`` asks a fact ``old`` asks."""
    one_article = not new.doc_id or not old.doc_id or new.doc_id == old.doc_id
    return any(
        _same_part(a, b, one_article=one_article) for a in new.parts for b in old.parts
    )


def first_repeat(new: Fact, facts: Iterable[Fact]) -> Fact | None:
    """The earliest of ``facts`` that ``new`` repeats."""
    return next((old for old in facts if repeated(new, old)), None)


def _stored_fact(
    qa_id: str, doc_id: str, generator: str, question: str, answer: str, meta: Any
) -> Fact | None:
    meta = meta if isinstance(meta, dict) else {}
    found = meta.get(gold.META)
    evidence = found.get("evidence") if isinstance(found, dict) else None
    return fact_of(
        generator,
        question,
        answer,
        meta,
        evidence if isinstance(evidence, list) else [],
        qa_id,
        doc_id,
    )


class Ledger:
    """The stored facts one build compares its questions with: the cohort's
    questions not rejected, each read once and kept for the build.

    Which of them count is asked anew on every look: a question rejected
    meanwhile (by a check running beside the build) stops counting.
    """

    def __init__(
        self, space: str, cohort: str, conf: Settings, *, now: datetime | None = None
    ) -> None:
        self.space = space
        self.cohort = cohort
        self.conf = conf
        self.since = (now or datetime.now(UTC)) - timedelta(days=CROSS_ARTICLE_DAYS)
        # By question id; None — a question with no fact to compare.
        self._read: dict[str, Fact | None] = {}

    def facts(self, doc_id: str) -> list[Fact]:
        """The facts a new question of the article is compared with, oldest
        first: the article's own and other articles' recent ones."""
        with session_scope(self.conf) as session:
            live = (
                session.execute(
                    select(QaPair.id)
                    .where(
                        QaPair.space == self.space,
                        QaPair.cohort == self.cohort,
                        QaPair.status != PairStatus.REJECTED.value,
                        QaPair.generator.not_in(SKIPPED),
                        or_(QaPair.doc_id == doc_id, QaPair.created_at >= self.since),
                    )
                    .order_by(QaPair.created_at, QaPair.id)
                )
                .scalars()
                .all()
            )
            unread = [qa_id for qa_id in live if qa_id not in self._read]
            for start in range(0, len(unread), _BATCH):
                for row in session.execute(
                    select(
                        QaPair.id,
                        QaPair.doc_id,
                        QaPair.generator,
                        QaPair.question,
                        QaPair.answer,
                        QaPair.meta,
                    ).where(QaPair.id.in_(unread[start : start + _BATCH]))
                ):
                    self._read[row[0]] = _stored_fact(*row)
        return [fact for qa_id in live if (fact := self._read.get(qa_id)) is not None]


def stored_facts(space: str, cohort: str, doc_id: str, conf: Settings) -> list[Fact]:
    """The stored facts a new question of the article is compared with,
    oldest first (``Ledger.facts``)."""
    return Ledger(space, cohort, conf).facts(doc_id)
