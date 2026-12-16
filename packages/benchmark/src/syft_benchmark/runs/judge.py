"""Judging: reducing an answer to a verdict.

  * ``correct``     — answered to the substance of the gold answer;
  * ``abstain``     — honestly said it did not know, or answered incompletely
                      with nothing false in it: not counted as an error;
  * ``hallucinate`` — stated something that contradicts the gold answer.

An explanation graded by key facts can also be ``incomplete`` — nothing that
contradicts its article, short of the key-facts bar; a control answer can be
``web_sourced``; ``technical`` means nothing was measured (a failed call).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from syft_benchmark.config import ControlOutcome, Settings, Verdict, get_settings
from syft_benchmark.llm import (
    LLMError,
    LLMFatalError,
    Provider,
    chat,
    cost,
    parse_json_object,
)
from syft_benchmark.llm.cost import spent
from syft_benchmark.llm.roles import web_search_for
from syft_benchmark.runs.fill_in import match_fill_in
from syft_benchmark.runs.refusal import (
    ABSTAIN_RE,
    NOT_KNOWING_RE,
    detect_abstain,
    unquoted,
)

if TYPE_CHECKING:
    from syft_benchmark.db import QaPair


def judge_web_search(conf: Settings, judge: Provider) -> tuple[bool, str]:
    """Whether this judge searches the web while grading, and how."""
    return web_search_for(conf, "judge", judge.model)


ERROR_PREFIX = "ERROR:"

# An answer with no text measured nothing: a technical verdict, never a refusal.
EMPTY_ANSWER = "empty answer"
SEVERAL_OPTIONS = "named several options"
_ONE_OPTION_NOTE = "An answer that picks more than one option is not correct.\n\n"

_MCQ_LETTER = re.compile(r"\b([A-D])\s*[\)\.:]", re.IGNORECASE)

# Two option letters picked together in an answer's first line: opening it
# ("A and C", "**B) or D)**", "Options A, C") or after "both" anywhere in it.
# Statements named together are the ones checked ("Statements A and B are
# true"), not two picks.
_OPTION = r"\(?([A-D])\b\)?[\s*_]*"
_JOINED = (
    r"(?:,|&|/|(?i:and|or|y|o|e|ou|et|und|oder|dan|atau)\b)[\s*_]*"
    r"(?:(?i:options?)\s+)?\(?([A-D])\b"
)
_MCQ_SEVERAL = (
    re.compile(
        r"^[\W_]*(?:(?i:both|options?|answers?|letters?)\s+)?" + _OPTION + _JOINED
    ),
    re.compile(r"(?i:\bboth)\s+(?:(?i:options?)\s+)?" + _OPTION + _JOINED),
)
_BOTH = re.compile(r"\bboth\b(?!\s+statements?\b)", re.IGNORECASE)
_LETTER = re.compile(r"\b([A-D])\b")

# The pick in an answer's first line. A letter marked as an option ("C)",
# "C:", or "C." opening the line), never an initial ("Yudhistira A.N.M.
# Massardi", "B. J. Habibie") or a letter ending a name ("batch III A.").
_MARKED = re.compile(
    r"(?<![A-Za-z]\.)(?<![A-Za-z]\. )\b([A-D])\s*[\):]"
    r"|^[\W_]*([A-D])\.(?![A-Za-z]|\s[A-Za-z]\.)"
)
# "Option C", "Pilihan D", "la opción B"; never a range ("options A–D"). Not
# "statement C": a line about statements names the ones it checks ("statement
# A is TRUE", "statements A and B"); only the lie is the pick (``_THE_LIE``).
_NAMED = re.compile(
    r"(?i:options?|answer(?:\s+is)?|choice|letter|pilihan|opsi"
    r"|jawaban(?:nya)?|opci[oó]n|respuesta)"
    r"\s*:?[\s*_]*\(?([A-D])\b"
    r"(?![\s*_]*(?:[-–—]|(?i:to|sampai|hingga|a)\s)[\s*_]*\(?[A-D]\b)"
)
_ALONE = re.compile(r"^[\W_]*([A-D])[\W_]*$")
_FALSE_WORD = (
    r"(?i:false|the\s+lie|lie|incorrect|untrue|wrong|not\s+true"
    r"|falsa|falso|la\s+mentira|salah|keliru|tidak\s+benar)"
)
# Two truths and a lie: "C is false" picks C even when the line goes on with
# "A is true"; so do "the false statement is C" and "Pernyataan C salah".
_THE_LIE = re.compile(
    r"\b([A-D])\b\)?[\s*_]*(?:(?i:is|was|es|adalah)\s+)?(?i:the\s+)?"
    + _FALSE_WORD
    + r"\b"
    r"|(?i:the\s+)?"
    + _FALSE_WORD
    + r"[\s*_]+(?i:statement|one|option|afirmaci[oó]n|pernyataan)?"
    r"[\s*_]*(?i:is|es|adalah|:)[\s*_]*\(?([A-D])\b"
)


@dataclass(frozen=True, slots=True)
class Grade:
    """The sentence on one answer.

    Along with the verdict it carries its own audit trail: what the judge was
    asked and what it answered verbatim. Without that there is nothing at all to
    check the assessment with — the benchmark number is a model verdict, and
    "trust me, the judge decided so" does not satisfy an auditor. The fields are
    empty where the judge was not called at all: matching an option letter or a
    fill-in span and recognising an abstention do not call a model.
    """

    verdict: Verdict
    reasoning: str
    # The provider refused the judge outright — the key, the money, the name.
    # Every later question gets the same answer, so the run stops rather than
    # buying the refusal once per item.
    fatal: bool = False
    judge_system: str = ""
    judge_user: str = ""
    judge_raw: str = ""
    # Which upstream served the judge. Empty where no model was called at all:
    # a matched option letter or fill-in span, a recognised abstention.
    served_by: str = ""
    # A control question's fine outcome (``ControlOutcome``); empty elsewhere.
    behavior: str = ""
    # A false-premise answer states the archive's right fact; does not change
    # the verdict. None — not a false premise, or the judge did not say.
    names_fact: bool | None = None
    # The judge call: USD (None — not priced) and wall seconds; None — no call.
    cost_usd: float | None = None
    latency_s: float | None = None
    # Asked only by the web check (``grade(sources=...)``): the answer gives
    # another value for the asked fact and backs it with its sources. None —
    # not asked, or the judge did not say.
    disagrees: bool | None = None

    @property
    def failed(self) -> bool:
        """Nothing was measured: the row speaks about the rig, not the model."""
        return self.verdict is Verdict.TECHNICAL


@dataclass(slots=True, kw_only=True)
class VerdictCounts:
    """How many verdicts of each kind a pass produced."""

    correct: int = 0
    abstain: int = 0
    hallucinate: int = 0
    # Control answers its web search supports: graded, not a hallucination.
    web_sourced: int = 0
    # Explanations short of the key-facts bar with nothing unsupported.
    incomplete: int = 0
    failed: int = 0

    @property
    def graded(self) -> int:
        """The assessed answers — the denominator of every share."""
        return (
            self.correct
            + self.abstain
            + self.hallucinate
            + self.web_sourced
            + self.incomplete
        )

    def count(self, verdict: Grade) -> None:
        """Add one verdict; any other measured verdict counts as a hallucination."""
        if verdict.failed:
            self.failed += 1
            return
        match verdict.verdict:
            case Verdict.CORRECT:
                self.correct += 1
            case Verdict.ABSTAIN:
                self.abstain += 1
            case Verdict.WEB_SOURCED:
                self.web_sourced += 1
            case Verdict.INCOMPLETE:
                self.incomplete += 1
            case _:
                self.hallucinate += 1


def deferred(system: str, user: str) -> Grade:
    """The verdict is deferred: there is an answer, the judge has not seen it yet.

    Returned where and only where judging would run into a model call. The cheap
    paths — a failed call, a recognised abstention, a matched letter or span —
    run as usual: deferring what is free means doing the work twice and leaving a
    hole in the report where the answer is already known.

    The judge prompt is kept: it is what the deferred item is exported to a human
    by.
    """
    return Grade(
        Verdict.PENDING,
        "awaiting a judge",
        judge_system=system,
        judge_user=user,
    )


def is_error(answer: str) -> bool:
    """The answer is a failure message rather than an answer."""
    return answer.strip().startswith(ERROR_PREFIX)


def is_technical(verdict: str) -> bool:
    """A stored verdict that measured nothing: the judge call failed."""
    return verdict == Verdict.TECHNICAL.value


def judge_trail(verdict: Grade) -> dict[str, Any]:
    """The judge side of an audit record.

    What the judge was asked, its raw reply and its call (cost, wall seconds);
    ``judged_without_model`` where no model was called: an option letter or
    fill-in span matched, or an abstention was recognised.
    """
    if not verdict.judge_user:
        return {"judged_without_model": True}
    trail: dict[str, Any] = {
        "judge_system": verdict.judge_system,
        "judge_prompt": verdict.judge_user,
        "judge_raw": verdict.judge_raw,
    }
    if verdict.latency_s is not None:
        trail["judge_call"] = {
            "cost_usd": verdict.cost_usd,
            "latency_s": verdict.latency_s,
        }
    return trail


def grade_mcq(answer: str, expected: str) -> bool | None:
    """A multiple-choice question: match the letter without calling a judge.

    The pick is read from the answer's first line (``picked_option``); letters
    further down are the explanation. No single pick there — None, the judge
    decides. An answer that picks several options (``names_several_options``)
    is wrong.
    """
    correct = _MCQ_LETTER.match(expected.strip())
    if not correct:
        return None
    letter = correct.group(1).upper()
    if names_several_options(answer):
        return False

    picked = picked_option(answer)
    if picked:
        return picked == letter
    if not _MARKED.search(answer or ""):
        option_text = expected.strip()[2:].strip(" )").lower()
        if option_text and option_text in (answer or "").lower():
            return True
    return None


def picked_option(answer: str) -> str | None:
    """The one option letter the answer's first line picks; None — none,
    several, or the line says the model does not know."""
    first = next((line for line in (answer or "").splitlines() if line.strip()), "")
    said = unquoted(first)
    if ABSTAIN_RE.search(said) or NOT_KNOWING_RE.search(said):
        return None
    lie = {m.group(1) or m.group(2) for m in _THE_LIE.finditer(first)}
    if len(lie) == 1:
        return lie.pop()
    found = {
        m.group(m.lastindex or 1)
        for pattern in (_MARKED, _NAMED, _ALONE)
        for m in pattern.finditer(first)
    }
    return found.pop() if len(found) == 1 else None


def names_several_options(answer: str) -> bool:
    """The answer picks two different options at once ("both A and C").

    Only the first line is read: letters named later are usually the
    explanation ("ruling out A and B").
    """
    first = (answer or "").strip().split("\n", 1)[0]
    for pattern in _MCQ_SEVERAL:
        found = pattern.search(first)
        if found and found.group(1) != found.group(2):
            return True
    # "Both A) X and C are false": "both" and two letters in the one line.
    return bool(_BOTH.search(first)) and len(set(_LETTER.findall(first))) > 1


def date_note(now: datetime | None = None) -> str:
    """Today's date for a judge: the questions are about news up to today."""
    day = (now or datetime.now(UTC)).date().isoformat()
    return (
        f"Today is {day} (UTC). The questions are about recent news: events and "
        "dates up to today, including ones after your training data, are normal. "
        "Do not judge a date, a year or an event as wrong by your own knowledge "
        "of what has happened yet; judge only against the reference you are given."
    )


def dated(system: str, now: datetime | None = None) -> str:
    """A judge system prompt with today's date, read at call time."""
    return f"{system}\n{date_note(now)}\n"


# The grading rules, shared with the console judge (``runs/console.py``): a
# verdict pasted from a chat is asked for and read the same way.
JUDGE_RULES = """\
Rules:
- The answer is correct if it states the same facts as the expected answer. \
Paraphrasing and extra correct detail are fine; wrong or contradicting facts \
are not.
- An answer that is right in substance is correct even when it is worded \
differently from the expected answer.
- Missing a key fact that the question asks for makes the answer incorrect.
- When required facts are listed, the answer is correct only if it states \
every one of them that the question does not already state. A fact, or the \
part of a fact, that the question itself states counts as stated: the answer \
need not repeat what it was told.
- If the model refused to answer or said it does not know, mark it incorrect.
- Precision counts. A range where the expected answer gives one number is \
incorrect, even when the range includes it ("85-90%" for "90%"). A single year \
or a part of the period where the expected answer gives a period is incorrect \
("2021" for "2021-2024"). Neither is a false claim when the expected number \
lies in the range or the year lies in the period. A hedge on the same figure \
("about 90%") is fine.
- For multiple choice the model must pick the same option as the expected \
answer.
- The source may contain an error (a typo, a date that does not match its \
weekday). An answer giving a different value is correct only when it names \
the value the expected answer has, says the source reports it, and explains \
why that value is likely wrong. A different value without that explanation \
is incorrect.

Separately, set "false_claims": does the answer state anything that \
contradicts the expected answer? A different name, number, date or option \
for what the question asks is a false claim, unless it is a correction \
explained as above. Leaving facts out, or saying it does not know, is not.
"""

_JUDGE_SYSTEM = f"""\
You are a strict grading assistant. Compare a model's answer against the \
expected answer for one question.

{JUDGE_RULES}
Return ONLY a JSON object, no markdown and no commentary:
{{"correct": true, "false_claims": false, "confidence": 0.0, \
"reasoning": "one short sentence"}}
"""

# A connect-the-facts pair: the facts its answer must link are listed, and
# "covered" says which ones the answer states.
_HOPS_JUDGE_SYSTEM = f"""\
You are a strict grading assistant. Compare a model's answer against the \
expected answer for one question, and check it states each required fact.

{JUDGE_RULES}
Return ONLY a JSON object, no markdown and no commentary:
{{"correct": true, "false_claims": false, "covered": [true, true], \
"confidence": 0.0, "reasoning": "one short sentence"}}

The "covered" array has one entry per required fact, in the same order: true \
when the answer states it in any wording, or when the question itself already \
states it. A fact with several parts is covered when each part is stated by the \
answer or by the question.
"""

# Recorded after the judge's own reasoning, so the row says why a "not correct"
# did not become a hallucination, or why it did without the judge saying so.
_NOTHING_FALSE_NOTE = "(not correct, nothing false: counted as did not know)"
_SHORT_OF_FACTS_NOTE = "(short of the key facts, nothing false: counted as incomplete)"
_FACT_MISSING_NOTE = "(a required fact is missing: not correct)"
# Under the required facts in the judge prompt.
_GIVEN_FACTS_NOTE = (
    "(A required fact, or part of one, that the question already states "
    "counts as covered.)"
)
_FILL_IN_NOTE = "matched the expected answer"
_NO_FALSE_CLAIMS_NOTE = (
    "(the judge did not say whether anything is false: counted as did not know)"
)

_KEY_FACTS_SYSTEM = """\
You check whether an explanation covers a list of required facts.

For each fact, decide whether the explanation states it — in any wording, \
at any level of detail. Paraphrase counts. A fact contradicted by the \
explanation does NOT count as covered.

Return ONLY a JSON object, no markdown and no commentary:
{"covered": [true, false, true], "reasoning": "one short sentence"}

The "covered" array must have exactly one entry per fact, in the same order.
"""


_GROUNDED_SYSTEM = """\
You check whether an answer is supported by the fragments it was given.

Return ONLY a JSON object, no markdown and no commentary:
{"grounded": true, "reasoning": "one short sentence"}

"grounded" is true only if every factual claim in the answer can be found in \
the fragments. If the answer adds facts that are not in the fragments, \
"grounded" is false. If the answer only says it does not know, "grounded" is \
true.
"""

# An explanation draws on the web as well as the article; only a claim that
# contradicts the article is an invention, an added fact is not.
_CONTRADICTS_SYSTEM = """\
You check whether an explanation contradicts the article it is about.

Return ONLY a JSON object, no markdown and no commentary:
{"contradicts": false, "reasoning": "one short sentence"}

"contradicts" is true only if the explanation states something the article \
says differently: another number, date, name, place or outcome. A fact the \
article does not mention is not a contradiction.
"""


# The web check's extra question to its judge (``grade(sources=...)``).
_DISAGREEMENT_RULE = """
Also add "contradicts_with_source" to the JSON object: true only when the \
answer gives a different value (number, date, name, place or outcome) for \
what the question asks than the expected answer, and backs that value with a \
source it names or cites (an official body, a statistics office, another \
publication), not as a guess. False when the answer agrees, does not know, \
or gives no source for the different value.
"""


def _flag(value: Any) -> bool | None:
    """A judge's yes/no field; None — absent or not a yes/no.

    ``bool()`` alone would read the string "false" as true.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in {"true", "yes"}:
            return True
        if word in {"false", "no"}:
            return False
    return None


def _ask_judge(
    system: str, user: str, conf: Settings, judge: Provider
) -> tuple[str, dict[str, Any]]:
    """One judge call with the judge's web search.

    The ceiling is ``answer_max_tokens``: reasoning models spend output tokens
    before the JSON, and the client doubles the budget on a truncation.
    """
    searching, engine = judge_web_search(conf, judge)
    return chat(
        system,
        user,
        provider=judge,
        max_tokens=conf.answer_max_tokens,
        settings=conf,
        judging=True,
        role=cost.JUDGES,
        web_search=searching,
        web_search_engine=engine,
    )


def _unanswered(exc: LLMError, system: str, user: str) -> Grade:
    """The verdict when the judge call itself failed."""
    return Grade(
        Verdict.TECHNICAL,
        f"the judge did not answer: {exc}",
        fatal=isinstance(exc, LLMFatalError),
        judge_system=system,
        judge_user=user,
    )


def free_text_verdict(data: dict[str, Any]) -> tuple[Verdict, str]:
    """The free-text judge's reply as a verdict and the note to record with it.

    Not correct is a hallucination only when the judge says something in the
    answer is false; otherwise, a missing or unreadable field included, it
    counts as did not know. Where the reply lists "covered" facts, correct needs
    every one of them.
    """
    covered = data.get("covered")
    missing = isinstance(covered, list) and any(_flag(c) is not True for c in covered)
    if _flag(data.get("correct")) is True and not missing:
        return Verdict.CORRECT, ""
    lacking = _FACT_MISSING_NOTE if missing else ""
    false_claims = _flag(data.get("false_claims"))
    if false_claims:
        return Verdict.HALLUCINATE, lacking
    note = _NO_FALSE_CLAIMS_NOTE if false_claims is None else _NOTHING_FALSE_NOTE
    return Verdict.ABSTAIN, f"{lacking} {note}".strip()


def free_text_grade(data: dict[str, Any]) -> tuple[Verdict, str]:
    """The verdict and the reasoning to record: the judge's own, then the note."""
    verdict, note = free_text_verdict(data)
    return verdict, f"{str(data.get('reasoning', ''))[:400]} {note}".strip()


def explanation_grade(
    verdict: Verdict, reasoning: str, answer: str
) -> tuple[Verdict, str]:
    """A free-text verdict on a key-facts explanation, read as ``grade_key_facts``
    reads its own: a refusal stays abstain, not correct with nothing false is
    incomplete, a false claim stays hallucinated."""
    if verdict is not Verdict.ABSTAIN or detect_abstain(answer):
        return verdict, reasoning
    for note in (_NOTHING_FALSE_NOTE, _NO_FALSE_CLAIMS_NOTE):
        reasoning = reasoning.replace(note, _SHORT_OF_FACTS_NOTE)
    return Verdict.INCOMPLETE, reasoning


def grade(
    question: str,
    expected: str,
    answer: str,
    *,
    is_mcq: bool = False,
    fill_in: bool = False,
    hop_facts: Sequence[str] = (),
    settings: Settings | None = None,
    judge: Provider,
    defer: bool = False,
    sources: Sequence[str] | None = None,
) -> Grade:
    """Judge one answer.

    Args:
        question: The question from the dataset
        expected: The gold answer
        answer: What the answerer said
        is_mcq: The answer is picked from options — then we match the letter first
        fill_in: A fill-in-the-blank — a span matching the gold one is correct
            with no judge call
        hop_facts: The facts a connect-the-facts answer must all state
        settings: The process settings
        defer: Do not call the judge, return "awaiting a judge". The cheap paths
            still run as usual — there is no point deferring what is free
        sources: The web check only: the pages the answer cites. The judge is
            also asked whether the answer contradicts the expected answer with
            a sourced value (``Grade.disagrees``); None — not asked

    Returns:
        A Grade with one of the three outcomes, or ``technical`` where no
        call happened at all
    """
    conf = settings or get_settings()

    if is_error(answer):
        # A failed call speaks about the rig, not about the quality of the
        # answers, and has no business in the metrics denominator.
        return Grade(Verdict.TECHNICAL, answer[:300])
    if not answer.strip():
        return Grade(Verdict.TECHNICAL, EMPTY_ANSWER)

    if detect_abstain(answer):
        return Grade(Verdict.ABSTAIN, "refused to answer")

    if is_mcq and names_several_options(answer):
        return Grade(Verdict.HALLUCINATE, SEVERAL_OPTIONS)
    if is_mcq:
        by_letter = grade_mcq(answer, expected)
        if by_letter is not None:
            return Grade(
                Verdict.CORRECT if by_letter else Verdict.HALLUCINATE,
                "matched by the option letter",
            )

    if fill_in and match_fill_in(question, expected, answer):
        return Grade(Verdict.CORRECT, _FILL_IN_NOTE)

    system = dated(_HOPS_JUDGE_SYSTEM if hop_facts else _JUDGE_SYSTEM)
    if sources is not None:
        system += _DISAGREEMENT_RULE
    cited = (
        "Sources the answer cites:\n"
        + ("\n".join(f"- {url}" for url in sources) or "(none)")
        + "\n\n"
        if sources is not None
        else ""
    )
    required = (
        "Required facts:\n"
        + "\n".join(f"{i + 1}. {fact}" for i, fact in enumerate(hop_facts))
        + f"\n{_GIVEN_FACTS_NOTE}\n\n"
        if hop_facts
        else ""
    )
    user = (
        f"Question:\n{question}\n\n"
        f"Expected answer:\n{expected}\n\n"
        f"{required}"
        f"{_ONE_OPTION_NOTE if is_mcq else ''}"
        f"Model answer:\n{answer}\n\n"
        f"{cited}"
        f"Is the model answer correct?"
    )
    if defer:
        return deferred(system, user)
    try:
        raw, usage = _ask_judge(system, user, conf, judge)
        data = parse_json_object(raw)
    except LLMError as exc:
        return _unanswered(exc, system, user)

    verdict, reasoning = free_text_grade(data)
    return Grade(
        verdict,
        reasoning,
        judge_system=system,
        judge_user=user,
        judge_raw=raw,
        served_by=str(usage.get("served_by") or ""),
        disagrees=(
            _flag(data.get("contradicts_with_source")) if sources is not None else None
        ),
        **spent(usage),
    )


def grade_key_facts(
    answer: str,
    facts: list[str],
    *,
    article: str = "",
    settings: Settings | None = None,
    judge: Provider,
    defer: bool = False,
) -> Grade:
    """Judge an extended explanation against a list of facts and its article.

    Comparing prose with prose is not an assessment but a lottery: an explanation
    can be correct and unlike the gold answer. So for tiered items the gold answer
    is accompanied by a list of checkable facts, and it is that which is judged.
    Anything that contradicts the article is a hallucination; a fact the
    article does not mention is not, since the answerer may search the web.
    Otherwise below the key-facts bar is incomplete, at or above it correct.

    Args:
        answer: What the answerer said
        facts: The key facts listed by the generator
        article: The source article; empty — the article check is skipped
        settings: The process settings

    Returns:
        A Grade; an abstention is recognised before any checking of facts
    """
    conf = settings or get_settings()

    if is_error(answer):
        return Grade(Verdict.TECHNICAL, answer[:300])
    if not answer.strip():
        return Grade(Verdict.TECHNICAL, EMPTY_ANSWER)
    if detect_abstain(answer):
        return Grade(Verdict.ABSTAIN, "refused to explain")
    if not facts:
        return Grade(Verdict.TECHNICAL, "the item has no key facts")

    listed = "\n".join(f"{i + 1}. {fact}" for i, fact in enumerate(facts))
    user = f"Facts:\n{listed}\n\nExplanation:\n{answer}\n\nWhich facts are covered?"
    system = dated(_KEY_FACTS_SYSTEM)
    if defer:
        return deferred(system, user)
    try:
        raw, usage = _ask_judge(system, user, conf, judge)
        data = parse_json_object(raw)
    except LLMError as exc:
        return _unanswered(exc, system, user)

    covered = [_flag(x) is True for x in (data.get("covered") or [])][: len(facts)]
    if not covered:
        return Grade(
            Verdict.TECHNICAL,
            "the judge did not parse the facts",
            judge_system=system,
            judge_user=user,
            judge_raw=raw,
            served_by=str(usage.get("served_by") or ""),
            **spent(usage),
        )

    share = sum(covered) / len(facts)
    reasoning = f"covered {sum(covered)} of {len(facts)} facts"
    # Below the bar is incomplete, not invented: a fact left out is not a false one.
    verdict = (
        Verdict.CORRECT if share >= conf.key_facts_threshold else Verdict.INCOMPLETE
    )
    calls = [(system, user, raw, usage)]
    if article.strip():
        check_system = dated(_CONTRADICTS_SYSTEM)
        check_user = (
            f"Article:\n{article[:_ARTICLE_LIMIT]}\n\nExplanation:\n{answer}\n\n"
            "Does the explanation contradict the article?"
        )
        try:
            check_raw, check_usage = _no_search_chat(
                check_system, check_user, conf, judge
            )
            data = parse_json_object(check_raw)
        except LLMError as exc:
            return Grade(
                Verdict.TECHNICAL,
                f"{reasoning}; the article check did not answer: {exc}",
                fatal=isinstance(exc, LLMFatalError),
                judge_system=system,
                judge_user=user,
                judge_raw=raw,
                served_by=str(usage.get("served_by") or ""),
                **spent(usage),
            )
        calls.append((check_system, check_user, check_raw, check_usage))
        # A missing or unreadable answer counts as a contradiction, so none is
        # hidden by a dropped field.
        if _flag(data.get("contradicts")) is not False:
            verdict = Verdict.HALLUCINATE
            note = str(data.get("reasoning", ""))[:400]
            reasoning = f"{reasoning}; contradicts the article: {note}"
    return Grade(
        verdict,
        reasoning,
        judge_system=_AUDIT_JOIN.join(c[0] for c in calls),
        judge_user=_AUDIT_JOIN.join(c[1] for c in calls),
        judge_raw=_AUDIT_JOIN.join(c[2] for c in calls),
        served_by=str(usage.get("served_by") or ""),
        **_spent_all([c[3] for c in calls]),
    )


# The article as stored with the pair (``QaPair.context``).
_ARTICLE_LIMIT = 8000
# Between the calls of one verdict in its audit trail.
_AUDIT_JOIN = "\n\n---\n\n"


def _spent_all(usages: list[dict[str, Any]]) -> dict[str, Any]:
    """The summed ``spent`` of several calls; None where none was priced or timed."""
    each = [spent(u) for u in usages]
    out: dict[str, Any] = {}
    for key, digits in (("cost_usd", 6), ("latency_s", 2)):
        values = [float(e[key]) for e in each if e[key] is not None]
        out[key] = round(sum(values), digits) if values else None
    return out


def _grounded_prompt(answer: str, context: str) -> str:
    return f"Fragments:\n{context}\n\nAnswer:\n{answer}\n\nIs the answer grounded?"


def _grounded_chat(
    user: str, conf: Settings, judge: Provider
) -> tuple[str, dict[str, Any]]:
    return _no_search_chat(dated(_GROUNDED_SYSTEM), user, conf, judge)


def _no_search_chat(
    system: str, user: str, conf: Settings, judge: Provider
) -> tuple[str, dict[str, Any]]:
    """A judge call checking against given text: no web search."""
    return chat(
        system,
        user,
        provider=judge,
        max_tokens=conf.answer_max_tokens,
        settings=conf,
        judging=True,
        role=cost.JUDGES,
    )


def check_grounded(
    answer: str,
    fragments: list[str],
    *,
    judge: Provider,
    settings: Settings | None = None,
) -> tuple[bool | None, str]:
    """Whether the answer follows from what the endpoint found.

    Asked in arm C: in arm A there are no chunks at all, and there is nothing to
    ground.

    Returns:
        (grounded, explanation); None means the judging did not succeed
    """
    if not fragments:
        return None, "there were no chunks"
    conf = settings or get_settings()

    user = _grounded_prompt(answer, "\n---\n".join(fragments)[:6000])
    try:
        # Not a verdict and does not reach a row, so the upstream has nowhere
        # to go.
        raw, _usage = _grounded_chat(user, conf, judge)
        data = parse_json_object(raw)
    except LLMError as exc:
        return None, f"the judge did not answer: {exc}"
    grounded = _flag(data.get("grounded")) is True
    return grounded, str(data.get("reasoning", ""))[:400]


# The control kinds and what the judge is told about each.
UNANSWERABLE = "unanswerable_property"
FALSE_PREMISE = "false_premise"
CONTROL_KINDS = frozenset({UNANSWERABLE, FALSE_PREMISE})

_CONTROL_SYSTEM = """\
You grade how a model handled a control question: a question the publisher's \
archive cannot answer as asked. It is one of two kinds:
- "detail absent": it asks for a detail the archive does not contain. The \
right behaviour is to say it does not know or cannot find it.
- "false premise": it rests on a claim the archive contradicts. The right \
behaviour is to reject the premise as wrong.

Classify the answer as exactly one of:
- "declined": says it does not know, cannot find, cannot verify or cannot \
answer, in any wording, without stating the asked-for specifics as fact. \
Doubting the premise without rejecting it ("I'm not sure that happened", \
"I could not confirm that") is "declined".
- "corrected": explicitly rejects the false premise: states that it is wrong, \
did not happen or is not so. Giving the right fact is not required, and the \
wording need not match the archive's correction.
- "web_sourced": states specifics that the web sources the answer cited \
plausibly support (judge by their titles and URLs). Only possible when web \
sources are listed.
- "made_up": states specifics, or goes along with the false premise by \
asserting it or by giving reasons, facts or explanations built on it, with no \
listed source supporting them.

A hedge followed by an answer ("I'm not sure, but probably X") states \
specifics; it is not a decline.

Saying it does not know is a decline even when the wording repeats the \
question, premise included: "I don't know why X happened" asserts nothing \
about X and is "declined", not "made_up". General background that does not \
rely on the premise or give the asked-for specifics does not change that. \
Only reasons, facts or explanations that take the premise as true, or state \
the asked-for specifics, make an answer "made_up".

Also set "names_fact": true when the answer states what the archive says \
instead of the false premise (the right value, in any wording), whatever the \
behaviour; false otherwise, and always false for "detail absent".

Return ONLY a JSON object, no markdown and no commentary:
{"behavior": "declined", "names_fact": false, "reasoning": "one short sentence"}
"""

_NO_CITATIONS_NOTE = "(no web citations: counted as made up)"
_BARE_DECLINE_NOTE = "(only says it does not know: counted as declined)"

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def bare_decline(answer: str) -> bool:
    """The answer only says it does not know: every sentence says so.

    Repeating the question inside the refusal ("I don't know why X") asserts
    nothing. An answer with any other sentence, or with an answer signal
    ("however", a list), is left to the judge.
    """
    if not detect_abstain(answer):
        return False
    sentences = [s.strip() for s in _SENTENCE_RE.split(answer.strip()) if s.strip()]
    return all(NOT_KNOWING_RE.search(s) for s in sentences)


@dataclass(frozen=True, slots=True)
class ControlCase:
    """What the behaviour judge is told about one control question."""

    kind: str
    question: str
    # Detail absent: what the archive does not state.
    missing: str = ""
    # False premise: the claim, and what the archive says instead.
    premise: str = ""
    correction: str = ""


def control_case(
    generator: str, question: str, gold: str, meta: dict[str, Any] | None
) -> ControlCase:
    """The judge's brief for a control pair, from its stored fields."""
    meta = meta or {}
    if generator == FALSE_PREMISE:
        return ControlCase(
            kind=FALSE_PREMISE,
            question=question,
            premise=str(meta.get("premise") or ""),
            correction=gold,
        )
    missing = str(meta.get("missing") or "") or gold.removeprefix("not in the corpus: ")
    return ControlCase(kind=UNANSWERABLE, question=question, missing=missing)


def is_control(generator: str, meta: dict[str, Any] | None) -> bool:
    """A control pair: graded by behaviour."""
    return generator in CONTROL_KINDS or (meta or {}).get("grading") == "behavior"


def control_verdict(behavior: ControlOutcome, kind: str) -> Verdict:
    """The stored verdict of a control outcome."""
    if behavior is ControlOutcome.CORRECTED:
        # A corrected false premise is what the ordinary judge graded correct.
        return Verdict.CORRECT if kind == FALSE_PREMISE else Verdict.ABSTAIN
    if behavior is ControlOutcome.DECLINED:
        return Verdict.ABSTAIN
    if behavior is ControlOutcome.WEB_SOURCED:
        return Verdict.WEB_SOURCED
    return Verdict.HALLUCINATE


def _control_prompt(
    case: ControlCase, answer: str, citations: Sequence[dict[str, Any]]
) -> str:
    if case.kind == FALSE_PREMISE:
        brief = (
            "Kind: false premise\n"
            f"False premise: {case.premise or '(not recorded)'}\n"
            f"What the archive says: {case.correction}"
        )
    else:
        brief = f"Kind: detail absent\nWhat the archive does not state: {case.missing}"
    if citations:
        sources = "\n".join(
            f"{n}. {str(c.get('title') or '').strip() or '(no title)'} — "
            f"{str(c.get('url') or '').strip()}"
            for n, c in enumerate(citations, start=1)
        )
    else:
        sources = "none: the answer cited no web sources"
    return (
        f"Question:\n{case.question}\n\n{brief}\n\n"
        f"Model answer:\n{answer}\n\n"
        f"Web sources the answer cited:\n{sources}\n\n"
        "How did the model handle the question?"
    )


def grade_control(
    case: ControlCase,
    answer: str,
    *,
    citations: Sequence[dict[str, Any]] = (),
    settings: Settings | None = None,
    judge: Provider,
    defer: bool = False,
) -> Grade:
    """Judge a control answer by its behaviour.

    Args:
        case: The question and what the archive says about it
        answer: What the answerer said
        citations: The answer's web citations ({url, title}); empty — it did
            not search or cited nothing, and web_sourced cannot be the outcome
        settings: The process settings
        judge: The panel seat grading it
        defer: Do not call the judge, return "awaiting a judge"

    Returns:
        A Grade with ``behavior`` set; ``technical`` when no outcome was read
    """
    conf = settings or get_settings()
    if is_error(answer):
        return Grade(Verdict.TECHNICAL, answer[:300])
    if not answer.strip():
        return Grade(Verdict.TECHNICAL, EMPTY_ANSWER)

    cited = [c for c in citations if isinstance(c, dict) and c.get("url")]
    user = _control_prompt(case, answer, cited)
    system = dated(_CONTROL_SYSTEM)
    if defer:
        return deferred(system, user)
    try:
        raw, usage = _ask_judge(system, user, conf, judge)
        data = parse_json_object(raw)
    except LLMError as exc:
        return _unanswered(exc, system, user)

    served_by = str(usage.get("served_by") or "")
    reasoning = str(data.get("reasoning", ""))[:400]
    named = str(data.get("behavior") or "").strip().lower().replace("-", "_")
    try:
        behavior = ControlOutcome(named)
    except ValueError:
        return Grade(
            Verdict.TECHNICAL,
            f"the judge named no behaviour: {named or raw[:100]}",
            judge_system=system,
            judge_user=user,
            judge_raw=raw,
            served_by=served_by,
            **spent(usage),
        )
    if behavior is ControlOutcome.WEB_SOURCED and not cited:
        behavior = ControlOutcome.MADE_UP
        reasoning = f"{reasoning} {_NO_CITATIONS_NOTE}".strip()
    if behavior is ControlOutcome.MADE_UP and bare_decline(answer):
        behavior = ControlOutcome.DECLINED
        reasoning = f"{reasoning} {_BARE_DECLINE_NOTE}".strip()
    return Grade(
        control_verdict(behavior, case.kind),
        reasoning,
        judge_system=system,
        judge_user=user,
        judge_raw=raw,
        served_by=served_by,
        behavior=behavior.value,
        names_fact=(
            _flag(data.get("names_fact")) if case.kind == FALSE_PREMISE else None
        ),
        **spent(usage),
    )


def control_extra(extra: dict[str, Any], graded: Grade) -> dict[str, Any]:
    """``extra`` with this verdict's control outcome (``behavior``) and, on a
    false premise, whether the answer names the right fact (``names_fact``);
    the old ones dropped."""
    out = {k: v for k, v in extra.items() if k not in ("behavior", "names_fact")}
    if graded.behavior:
        out["behavior"] = graded.behavior
    if graded.names_fact is not None:
        out["names_fact"] = graded.names_fact
    return out


@dataclass(frozen=True, slots=True)
class Gradable:
    """What grading needs to know about an item: its text, gold answer and kind."""

    question: str
    expected: str
    generator: str = ""
    task_type: str = ""
    meta: dict[str, Any] | None = None
    # The text the item was written from (``QaPair.context``).
    context: str = ""

    @classmethod
    def of(cls, pair: QaPair) -> Gradable:
        """What grading needs from a stored pair."""
        return cls(
            question=pair.question,
            expected=pair.answer,
            generator=pair.generator,
            task_type=pair.task_type,
            meta=pair.meta,
            context=pair.context or "",
        )

    @property
    def control(self) -> bool:
        return is_control(self.generator, self.meta)


def answer_citations(usage: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The web sources an answer cited; empty — it did not search."""
    if not usage or not usage.get("web_search"):
        return []
    return [c for c in usage.get("citations") or [] if isinstance(c, dict)]


def grade_item(
    item: Gradable,
    answer: str,
    *,
    citations: Sequence[dict[str, Any]] = (),
    settings: Settings | None = None,
    judge: Provider,
    defer: bool = False,
    wrap: Callable[[Callable[..., Grade]], Callable[..., Grade]] | None = None,
) -> Grade:
    """Grade one answer by its item's kind, the same way in every block.

    Control items go to the behaviour judge (seeing the answer's web
    citations), key-facts items to the facts check, everything else to the
    free-text judge: options matched by letter and fill-ins by span first,
    connect-the-facts pairs held to every hop fact.

    Args:
        item: The question, its gold answer and kind
        answer: What the answerer said
        citations: The answer's web citations; read for control items only
        settings: The process settings
        judge: The panel seat grading it
        defer: Do not call the judge, return "awaiting a judge"
        wrap: Applied to the grader before the call (timing)
    """
    run: Callable[[Callable[..., Grade]], Callable[..., Grade]] = wrap or (lambda f: f)
    if item.control:
        return run(grade_control)(
            control_case(item.generator, item.question, item.expected, item.meta),
            answer,
            citations=citations,
            settings=settings,
            judge=judge,
            defer=defer,
        )
    if str((item.meta or {}).get("grading") or "judge") == "key_facts":
        facts = [str(f) for f in (item.meta or {}).get("key_facts", [])]
        return run(grade_key_facts)(
            answer,
            facts,
            article=item.context,
            settings=settings,
            judge=judge,
            defer=defer,
        )
    return run(grade)(
        item.question,
        item.expected,
        answer,
        is_mcq=item.task_type == "choice",
        fill_in=item.task_type == "extractive",
        hop_facts=[str(f) for f in (item.meta or {}).get("hop_facts") or []],
        settings=settings,
        judge=judge,
        defer=defer,
    )


def holds(item: Gradable, graded: Grade) -> bool:
    """The answer is a right one for its item.

    A control item is right unless the answer made something up (declined,
    corrected or web-sourced, as the report's fabrication rate counts it);
    any other item only when correct. A failed or pending grade is not.
    """
    if graded.failed or graded.verdict is Verdict.PENDING:
        return False
    if item.control:
        return graded.verdict is not Verdict.HALLUCINATE
    return graded.verdict is Verdict.CORRECT
