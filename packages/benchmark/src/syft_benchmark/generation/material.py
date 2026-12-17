"""The material type: what kind of piece an article is, named before any
question is written from it.

One short call per article (``classify``) names one ``MaterialType``: a news
report, a story built on a press release, a column, a review, a listing, a
travel guide, a transcript, an advertorial, fiction, a piece about the
newsroom, a digest, a wire reprint, satire. What it is for:

- ``excluded_material_types``: an article of an excluded type is not written
  from at all (nothing is excluded by default);
- columns and reviews (``ATTRIBUTED``): the writer is told to ask only about
  the facts and figures the author reports, attributed to the piece
  (``writer_rule``), and neither the control kinds — false premises and
  unanswerable properties — nor the fill-ins are built on them (``allows``);
- the report: the type is kept on every question (``meta.material_type``) and
  on the run's article records, so results can be read by type.

The article saver's header hints come first: ``kind: opinion`` (the page's
opinion disclaimer) names a column without a call; ``reprint_of`` and
``contributors`` are shown to the model. A named type is cached by the
article's text fingerprint (``material_types``), so a re-run pays nothing. A
failed call leaves the type unknown: nothing is excluded or changed for it.

The call sees the article, so it goes to the question writer's address
(``material_type_model``, else ``quality_check_model``, only swaps the model).
Its cost is the writer's.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlparse

from loguru import logger
from sqlalchemy import select

from syft_benchmark.config import MaterialType, Settings
from syft_benchmark.db import MaterialTypeCache, session_scope
from syft_benchmark.generation import article_text
from syft_benchmark.llm import LLMError, Provider, chat, cost, parse_json_object
from syft_benchmark.sources import Document

# ``meta`` key of a question's material type, and of an article record.
META = "material_type"
# The type of an article no call named (off, failed, or stopped).
UNKNOWN = "unknown"

# The classifier prompt's version: a cached type of another one is named again.
PROMPT_VERSION = "1"

# How the report names each type.
LABELS: dict[str, str] = {
    MaterialType.NEWS: "news report",
    MaterialType.PRESS_RELEASE: "story based on a briefing or press release",
    MaterialType.COLUMN: "column or opinion",
    MaterialType.REVIEW: "review",
    MaterialType.LISTING: "listing or announcement",
    MaterialType.GUIDE: "travel guide or reference piece",
    MaterialType.TRANSCRIPT: "podcast or transcript",
    MaterialType.ADVERTORIAL: "advertorial or sponsored",
    MaterialType.FICTION: "fiction",
    MaterialType.NEWSROOM: "piece about the newsroom",
    MaterialType.DIGEST: "digest or newsletter",
    MaterialType.WIRE: "wire reprint or agency round-up",
    MaterialType.SATIRE: "satire",
    UNKNOWN: "unknown",
}

# The author's own piece: questions only on the facts the author reports,
# attributed, and no control kinds built on it.
ATTRIBUTED = frozenset({MaterialType.COLUMN.value, MaterialType.REVIEW.value})
# The kinds not built on an ``ATTRIBUTED`` piece: a false premise or a missing
# property on someone's opinion is a trick question about the author.
NO_CONTROL_ON = ATTRIBUTED
CONTROL_KINDS = frozenset({"false_premise", "unanswerable_property"})
# Nor the fill-ins: the attribution the rule asks for turns a blanked
# sentence of a column or a review into a quote.
NO_FILL_IN_ON = ATTRIBUTED
FILL_IN_KINDS = frozenset(
    {"named_entity_masking", "numeric_masking", "temporal_masking"}
)

# What the call reads of the article: its start, and its end where it is
# longer (an agency line or "originally published in" sits there).
_HEAD_CHARS = 3500
_TAIL_CHARS = 600
_MAX_TOKENS = 120
# Answer tokens a reasoning model spends before it prints the JSON.
_HEADROOM = 800

SYSTEM = """\
You sort news-site articles by the kind of piece they are, before benchmark \
questions are written from them. Read the header and the text and pick \
exactly one type:

- news: a news report the outlet's own journalists wrote: events, \
decisions, data, reporting.
- press_release: a story built mostly on one briefing, press release or \
official announcement, retelling what one organisation says about itself.
- column: a column, opinion, editorial, analysis signed as opinion, letter or \
essay: the author's own view, first-person experience or argument.
- review: a review of a film, book, album, series, show, restaurant or game.
- listing: a listing or announcement: agenda, what's on, event hours, \
schedule, menu, programme, prices, a list of winners.
- guide: a travel guide, a how-to or a reference piece: where to go, what to \
see, background explainers with no news in them.
- transcript: a podcast page, interview transcript or show notes.
- advertorial: sponsored or paid content, a branded piece, a product promotion.
- fiction: a story, poem or serial fiction.
- newsroom: a piece about the outlet itself: its staff, prizes, \
subscriptions, events, corrections, how it works.
- digest: a digest or newsletter: a round-up of several unrelated short \
items or links.
- wire: a reprint from a news agency or another outlet, or an agency \
round-up of several stories (EFE, AP, AFP, Reuters, ANTARA...).
- satire: satire or parody.

The header's hints, where given, come from the page: "Marked as: opinion" \
means the page carries an opinion disclaimer; "Reprint of" names the agency \
or outlet the piece came from; "Contributors" are credited by the page.

Return ONLY a JSON object, no markdown:
{"type": "news", "why": "a short reason in English"}
"""


@dataclass(frozen=True, slots=True)
class Typed:
    """An article's material type and how it was named.

    ``by``: header (the saver's hint), cache, model, failed, off (the check is
    off and the header had no hint), stopped (the build was called off).
    """

    material_type: str
    by: str
    model: str = ""
    reason: str = ""
    cost_usd: float | None = None
    error: str = ""


def label(material_type: str) -> str:
    """How the report names a type; an unknown code as it is."""
    return LABELS.get(material_type, material_type or LABELS[UNKNOWN])


def provider(conf: Settings, writer: Provider) -> Provider:
    """The writer's provider, with ``material_type_model`` or else
    ``quality_check_model`` when one is set."""
    model = conf.material_type_model or conf.quality_check_model
    return replace(writer, model=model) if model else writer


def header_hint(doc: Document) -> str:
    """The type the article saver's header settles without a call; "" — none."""
    if doc.kind.strip().lower() == "opinion":
        return MaterialType.COLUMN.value
    return ""


def section_of(url: str) -> str:
    """The address's path without its last part ("/cotidiana/"); "" — none."""
    parts = [part for part in urlparse(url.strip()).path.split("/") if part]
    return "/" + "/".join(parts[:-1]) + "/" if len(parts) > 1 else ""


def user_prompt(doc: Document) -> str:
    """The header with the saver's hints and the article's start and end."""
    lines = [f"Title: {doc.title}"]
    for name, value in (
        ("Outlet", doc.source),
        ("Author", doc.author),
        ("Address", doc.url),
        ("Section", section_of(doc.url)),
        ("Marked as", doc.kind),
        ("Reprint of", doc.reprint_of),
        ("Contributors", doc.contributors),
    ):
        if value.strip():
            lines.append(f"{name}: {value.strip()}")
    text = article_text.clean("\n\n".join(chunk.text for chunk in doc.chunks))
    if len(text) > _HEAD_CHARS + _TAIL_CHARS:
        text = f"{text[:_HEAD_CHARS]}\n\n[...]\n\n{text[-_TAIL_CHARS:]}"
    return "\n".join(lines) + f'\n\nText:\n"""\n{text}\n"""'


def parse(raw: str) -> tuple[str, str]:
    """The type code and the reason.

    Raises:
        LLMError: no object, or a type that is not one of the list
    """
    data = parse_json_object(raw)
    code = str(data.get("type") or "").strip().lower()
    try:
        found = MaterialType(code)
    except ValueError as exc:
        raise LLMError(f"not a material type: {code!r}") from exc
    return found.value, str(data.get("why") or "").strip()


def _cached(fingerprints: Iterable[str], conf: Settings) -> dict[str, Typed]:
    """The types already named for these texts by this prompt version."""
    wanted = sorted({f for f in fingerprints if f})
    if not wanted:
        return {}
    try:
        with session_scope(conf) as session:
            rows = session.scalars(
                select(MaterialTypeCache).where(
                    MaterialTypeCache.fingerprint.in_(wanted),
                    MaterialTypeCache.version == PROMPT_VERSION,
                )
            ).all()
            return {
                row.fingerprint: Typed(
                    row.material_type, "cache", model=row.model, reason=row.reason
                )
                for row in rows
            }
    except Exception as exc:  # noqa: BLE001 - without the cache every article is named afresh
        logger.warning(f"material types: the cache was not read: {exc}")
        return {}


def _remember(fingerprint: str, typed: Typed, conf: Settings) -> None:
    """Keep a type the model named."""
    if not fingerprint:
        return
    try:
        with session_scope(conf) as session:
            row = session.get(MaterialTypeCache, fingerprint)
            if row is None:
                row = MaterialTypeCache(fingerprint=fingerprint)
                session.add(row)
            row.version = PROMPT_VERSION
            row.material_type = typed.material_type
            row.model = typed.model
            row.reason = typed.reason
    except Exception as exc:  # noqa: BLE001 - the next run names it again
        logger.warning(f"material types: not cached: {exc}")


def name_one(doc: Document, conf: Settings, provider: Provider) -> Typed:
    """One article's type from the model; a failure leaves it unknown."""
    user = user_prompt(doc)
    try:
        raw, usage = chat(
            SYSTEM,
            user,
            provider=provider,
            max_tokens=_MAX_TOKENS + _HEADROOM,
            settings=conf,
            role=cost.WRITER,
            prompt_cache=conf.writer_prompt_cache,
        )
        spent = cost.spent(usage).get("cost_usd")
        code, why = parse(raw)
    except LLMError as exc:
        logger.warning(f"{doc.doc_id}: material type not named: {exc}")
        return Typed(UNKNOWN, "failed", model=provider.model, error=str(exc))
    return Typed(code, "model", model=provider.model, reason=why, cost_usd=spent)


def classify(
    documents: Sequence[Document],
    conf: Settings,
    provider: Provider,
    *,
    halt: Callable[[], bool] = lambda: False,
) -> dict[str, Typed]:
    """Every document's type, by its id: the header's hint, the cache, else
    one call per article, ``concurrency`` at a time."""
    out: dict[str, Typed] = {}
    rest: list[Document] = []
    for doc in documents:
        hint = header_hint(doc)
        if hint:
            out[doc.doc_id] = Typed(hint, "header", reason=f"marked as {doc.kind}")
        elif not conf.material_type_check:
            out[doc.doc_id] = Typed(UNKNOWN, "off")
        else:
            rest.append(doc)
    cached = _cached((doc.fingerprint for doc in rest), conf)
    asked: list[Document] = []
    for doc in rest:
        if doc.fingerprint in cached:
            out[doc.doc_id] = cached[doc.fingerprint]
        else:
            asked.append(doc)
    if not asked:
        return out

    lock = threading.Lock()

    def one(doc: Document) -> None:
        if halt():
            typed = Typed(UNKNOWN, "stopped")
        else:
            typed = name_one(doc, conf, provider)
            if typed.by == "model":
                _remember(doc.fingerprint, typed, conf)
        with lock:
            out[doc.doc_id] = typed

    width = max(1, min(conf.concurrency, len(asked)))
    with ThreadPoolExecutor(
        max_workers=width, thread_name_prefix="material", **cost.pool_kwargs()
    ) as pool:
        list(pool.map(one, asked))
    return out


def typed(documents: Sequence[Document], types: Mapping[str, Typed]) -> list[Document]:
    """The documents with their named type; unknown — left empty."""
    out: list[Document] = []
    for doc in documents:
        found = types.get(doc.doc_id)
        code = found.material_type if found else UNKNOWN
        out.append(replace(doc, material_type="" if code == UNKNOWN else code))
    return out


def excluded(doc: Document, types: Iterable[str]) -> bool:
    """Whether the document's type is one of the excluded ones."""
    return bool(doc.material_type) and doc.material_type in set(types)


def allows(kind: str, doc: Document) -> bool:
    """Whether a kind is built on this document: no control kind and no
    fill-in on a column or a review."""
    if kind in CONTROL_KINDS and doc.material_type in NO_CONTROL_ON:
        return False
    return not (kind in FILL_IN_KINDS and doc.material_type in NO_FILL_IN_ON)


def counts(records: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Articles per type, most first."""
    tally: dict[str, int] = {}
    for record in records:
        code = str(record.get(META) or UNKNOWN)
        tally[code] = tally.get(code, 0) + 1
    return dict(sorted(tally.items(), key=lambda item: (-item[1], item[0])))


def record(doc: Document, typed: Typed | None, *, skipped: bool) -> dict[str, Any]:
    """One article of the run: its type, how it was named, whether it was
    left out (``excluded_material_types``)."""
    found = typed or Typed(UNKNOWN, "off")
    out: dict[str, Any] = {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "url": doc.url,
        META: found.material_type,
        "typed_by": found.by,
        "excluded": skipped,
    }
    if found.model:
        out["model"] = found.model
    if found.reason:
        out["reason"] = found.reason
    if found.cost_usd is not None:
        out["cost_usd"] = found.cost_usd
    if found.error:
        out["error"] = found.error
    return out


def writer_rule(doc: Document) -> list[str]:
    """The extra rule for a column or a review: lines for the writer prompt;
    empty for any other piece."""
    if doc.material_type not in ATTRIBUTED:
        return []
    piece = "column" if doc.material_type == MaterialType.COLUMN.value else "review"
    author = doc.author.strip() or "the author"
    outlet = doc.source.strip() or "the outlet"
    return [
        "",
        f"This piece is a {label(doc.material_type)} by {author}. Ask only "
        f"about facts and figures the author reports, and attribute them in "
        f'the question ("in {author}\'s {piece} published in {outlet}"). '
        f"Never ask about the author's metaphors, jokes, personal episodes, "
        f"opinions or judgements. Do not call the author a writer or "
        f'journalist "of {outlet}" or "de {outlet}": a guest author writes '
        f"in {outlet}, not for it; name the author and say where the piece "
        f"was published.",
    ]
