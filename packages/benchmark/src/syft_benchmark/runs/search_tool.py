"""The context source "search_tool": the endpoint behind the model's own search.

Both arms get one prompt and the question alone; the model searches with the
``web_search`` function of the Exa API engine (``llm/exa.py``). In arm A a
search returns Exa pages only. In arm C the endpoint is searched with the
model's query first: up to ``context_docs`` of its fragments not shown earlier
in the same answer lead, then the same ``web_search_max_results`` Exa pages as
in arm A.
A fragment reads like any web result (number, title, URL, date, text): nothing
tells the model which results came from the archive. The stored record does:
every page keeps its ``origin``, every search the endpoint's ranks.

This module builds the tool for an arm and reads the retrieval back out of a
call's usage; the arms themselves are in ``runs/execute.py``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

from syft_benchmark.config import ContextMode, Settings, SpaceConfig
from syft_benchmark.db import QaPair
from syft_benchmark.llm.exa import (
    ORIGIN_CORPUS,
    CorpusFound,
    CorpusSearchError,
    Page,
    SearchTool,
)
from syft_benchmark.retrieval.archive_search import CHUNK_ID, chunk_ranks
from syft_benchmark.retrieval.arm_c import SHOWN_KEY
from syft_benchmark.runs.endpoint import fragment_header, from_source, headed
from syft_benchmark.runs.judge import ERROR_PREFIX
from syft_benchmark.runs.parallel import Pool, RunCache

# ``Result.extra``: the 1-based index, among the answer's searches, of the
# search that found the source chunk at its best rank; absent — none did.
SEARCH_INDEX_KEY = "retrieval_search"
# The fragments the model was shown over all its searches, headed, for the
# grounding check; not stored.
TOOL_FRAGMENTS = "tool_fragments"

# Where a fragment's article address may sit in its metadata: the API
# sources' key, then the Markdown front matter's (``doc_`` prefixed).
_URL_KEYS = ("url", "doc_url", "source_url", "doc_source_url", "link", "doc_link")
_TITLE_KEYS = ("title", "doc_title")
_PUBLISHED_KEYS = ("published", "doc_published_date", "doc_published", "doc_date")


def _first(meta: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = str(meta.get(key) or "").replace("\x00", "").strip()
        if value:
            return value
    return ""


def chunk_key(doc: dict[str, Any]) -> str:
    """A found chunk's stable id: the Space's own, else a hash of its text.

    What the search tool dedupes by: a fragment shown once in an answer is
    not shown again.
    """
    own = str(doc.get("document_id") or "").strip()
    if own:
        return own
    text = str(doc.get("content") or "")
    return "sha1:" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def fragment_page(doc: dict[str, Any], max_chars: int) -> Page:
    """A found chunk as a search result, shaped like an Exa page.

    The title is the article's (else the file name without its extension),
    the URL and date are the article's where its metadata has them; a URL
    that is not there is left out, never made up.
    """
    meta = doc.get("metadata") or {}
    title = _first(meta, _TITLE_KEYS)
    if not title:
        name = str(meta.get("file_name") or "").strip()
        title = PurePosixPath(name.replace("\\", "/")).stem if name else ""
    return Page(
        url=_first(meta, _URL_KEYS),
        title=title,
        published_date=_first(meta, _PUBLISHED_KEYS),
        text=str(doc.get("content") or "").replace("\x00", "")[:max_chars],
        origin=ORIGIN_CORPUS,
        chunk_id=chunk_key(doc),
    )


def search_record(documents: list[dict[str, Any]], pair: QaPair) -> dict[str, Any]:
    """What one endpoint search of the tool keeps: the source chunk's first
    rank among everything found and each found chunk, without its text (the
    text of those shown is in the search's results)."""
    found: list[dict[str, Any]] = []
    rank = 0
    for position, doc in enumerate(documents, start=1):
        meta = doc.get("metadata") or {}
        source = from_source(doc, pair)
        if source and not rank:
            rank = position
        found.append(
            {
                "file_name": meta.get("file_name", ""),
                CHUNK_ID: chunk_key(doc),
                **chunk_ranks(meta),
                "header": fragment_header(meta),
                "score": round(float(doc.get("similarity_score") or 0), 3),
                "chars": len(str(doc.get("content") or "")),
                "source": source,
            }
        )
    return {
        "retrieval_hit": bool(rank),
        "retrieval_rank": rank or None,
        "found": found,
    }


def corpus_search(
    space: SpaceConfig,
    pair: QaPair,
    *,
    pool: Pool,
    cache: RunCache,
    settings: Settings,
) -> Callable[[str], CorpusFound]:
    """The endpoint search arm C's tool runs for each query of the model.

    Blocking: it is called from inside the model call, in a worker thread.
    A failed search raises ``CorpusSearchError``, failing the call.
    """

    def run(query: str) -> CorpusFound:
        outcome = cache.searched(space, query, pool=pool, settings=settings)
        if outcome.get("failed"):
            error = str(outcome.get("answer") or "").removeprefix(ERROR_PREFIX)
            raise CorpusSearchError(f"the endpoint search failed: {error.strip()}")
        documents = [d for d in outcome.get("documents") or [] if isinstance(d, dict)]
        pages = [
            fragment_page(doc, settings.fragment_max_chars)
            for doc in documents
            if str(doc.get("content") or "").strip()
        ]
        return CorpusFound(pages=pages, record=search_record(documents, pair))

    return run


def tool_for(
    mode: ContextMode,
    pair: QaPair,
    *,
    space: SpaceConfig,
    settings: Settings,
    pool: Pool,
    cache: RunCache,
) -> SearchTool:
    """The search tool of an arm: Exa alone in arm A, the endpoint first in C."""
    if mode is not ContextMode.MODEL_WITH_CONTEXT:
        return SearchTool(web_take=settings.web_search_max_results)
    return SearchTool(
        web_take=settings.web_search_max_results,
        corpus=corpus_search(space, pair, pool=pool, cache=cache, settings=settings),
        corpus_take=settings.context_docs,
    )


def tool_key(
    mode: ContextMode, pair: QaPair, space: SpaceConfig, settings: Settings
) -> tuple[Any, ...]:
    """What, besides the prompt, an answer through the tool depends on.

    The prompt is the same in both arms; arm C's answer also depends on the
    endpoint and on the pair (its record marks the pair's source chunk).
    """
    if mode is not ContextMode.MODEL_WITH_CONTEXT:
        return ("search_tool", mode.value, settings.web_search_max_results)
    return (
        "search_tool",
        mode.value,
        settings.web_search_max_results,
        settings.chunks_asked(),
        space.key,
        pair.id,
        settings.context_docs,
        settings.fragment_max_chars,
        settings.similarity_threshold,
    )


def tool_retrieval(usage: dict[str, Any]) -> dict[str, Any]:
    """Arm C's retrieval over every search of one answer.

    ``retrieval_rank`` is the source chunk's best rank over the searches and
    ``SEARCH_INDEX_KEY`` the search (1-based, among all the answer's searches)
    that found it there first; ``retrieved`` is that search's list (else the
    first endpoint search's), each chunk with the text the model was shown of
    it ("" — found but not shown). ``SHOWN_KEY`` says whether any search
    showed a chunk of the source document. No endpoint search at all: not
    checked (``retrieval_hit`` None).
    """
    queries = usage.get("web_search_queries")
    best: tuple[int, int, dict[str, Any], dict[str, str]] | None = None
    first: tuple[int, dict[str, Any], dict[str, str]] | None = None
    fragments: list[str] = []
    shown = False
    for index, item in enumerate(queries if isinstance(queries, list) else [], 1):
        record = item.get("retrieval") if isinstance(item, dict) else None
        if not isinstance(record, dict):
            continue
        texts: dict[str, str] = {}
        headers = {
            str(f.get(CHUNK_ID) or ""): str(f.get("header") or "")
            for f in record.get("found") or []
            if isinstance(f, dict)
        }
        for page in item.get("results") or []:
            if not isinstance(page, dict) or page.get("origin") != ORIGIN_CORPUS:
                continue
            key = str(page.get(CHUNK_ID) or "")
            texts[key] = str(page.get("text") or "")
            if texts[key].strip():
                fragments.append(headed(headers.get(key, ""), texts[key]))
        sources = {
            str(f.get(CHUNK_ID) or "")
            for f in record.get("found") or []
            if isinstance(f, dict) and f.get("source")
        }
        shown = shown or bool(sources & set(texts))
        if first is None:
            first = (index, record, texts)
        rank = record.get("retrieval_rank")
        if not isinstance(rank, int) or isinstance(rank, bool):
            continue
        if best is None or rank < best[0]:
            best = (rank, index, record, texts)

    if first is None:
        return {
            "retrieval_hit": None,
            "retrieval_rank": None,
            "retrieved": [],
            TOOL_FRAGMENTS: [],
        }
    if best is not None:
        rank, index, record, texts = best
    else:
        index, record, texts = first
    retrieved = [
        {
            **{k: v for k, v in f.items() if k != "source"},
            "content": texts.get(str(f.get(CHUNK_ID) or ""), ""),
        }
        for f in record.get("found") or []
        if isinstance(f, dict)
    ]
    out: dict[str, Any] = {
        "retrieval_hit": best is not None,
        "retrieval_rank": best[0] if best is not None else None,
        "retrieved": retrieved,
        SHOWN_KEY: shown,
        TOOL_FRAGMENTS: fragments,
    }
    if best is not None:
        out[SEARCH_INDEX_KEY] = index
    return out
