"""Calling the endpoint under test: the one party in the measurement that is not ours.

The arms decide WHAT to ask; this module asks and reads the answer: the
retrieval (chunks and ranks, the material arm C mixes in), the prose (the
endpoint's own answer) and the endpoint mode (raw / summary / both, set by the
owner), which decides which arms are measurable at all.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from loguru import logger

from syft_benchmark.config import Settings, SpaceConfig, get_settings
from syft_benchmark.db import QaPair
from syft_benchmark.generation.article_dates import format_header
from syft_benchmark.retrieval.archive_search import CHUNK_ID, chunk_ranks
from syft_benchmark.runs.judge import ERROR_PREFIX

# The answer ceiling when only the retrieval is needed. On a `both` endpoint a
# request always starts generation, which cannot be cancelled but can be held
# to a single token: on a small CPU model the full text costs minutes.
RETRIEVAL_ONLY_TOKENS = 1


class EndpointFailed(RuntimeError):
    """The endpoint call failed (HTTP error, timeout, transport, a search error
    the Space reported): not an empty retrieval, so a gate must treat the
    question as not checked."""


def ask_endpoint(
    space: SpaceConfig,
    question: str,
    *,
    settings: Settings | None = None,
    max_tokens: int | None = None,
    timeout: float = 900.0,
) -> dict[str, Any]:
    """Put a question to the endpoint the way a consumer does.

    Nothing is added to the question: the system prompt, the retrieval and the
    context are the endpoint's own business. The retrieval parameters come from
    the settings; the similarity threshold is an axis of the measurement (at
    zero the endpoint returns top-k for any question).
    """
    conf = settings or get_settings()

    started = time.time()
    headers = {"Authorization": f"Bearer {space.token}"} if space.token else None
    try:
        resp = httpx.post(
            f"{space.url}/api/v1/endpoints/{space.endpoint}/preview",
            json={
                "messages": question,
                "limit": conf.chunks_asked(),
                "similarity_threshold": conf.similarity_threshold,
                "max_tokens": (
                    conf.endpoint_max_tokens if max_tokens is None else max_tokens
                ),
                "temperature": conf.endpoint_temperature,
            },
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code >= 400:
            return {
                "answer": f"{ERROR_PREFIX} HTTP {resp.status_code}: {resp.text[:300]}",
                "documents": [],
                "latency": time.time() - started,
                "failed": True,
            }
        data = resp.json()
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        return {
            "answer": f"{ERROR_PREFIX} {type(exc).__name__}: {exc}",
            "documents": [],
            "latency": time.time() - started,
            "failed": True,
        }

    # The Space answers 200 on a failed dataset search (a chat must not break)
    # and says why in ``search_error``: no documents then is a broken search,
    # not a miss. In ``both`` mode the prose was written without the context.
    search_error = data.get("search_error")
    if search_error:
        logger.warning(f"{space.key}: the endpoint search failed: {search_error}")
        return {
            "answer": f"{ERROR_PREFIX} the endpoint search failed: {search_error}",
            "documents": [],
            "latency": time.time() - started,
            "failed": True,
        }

    summary = data.get("summary") or {}
    answer = ((summary.get("message") or {}).get("content") or "").strip()
    documents = (data.get("references") or {}).get("documents") or []
    if not answer:
        answer = f"{ERROR_PREFIX} the endpoint returned an empty answer"

    return {
        "answer": answer,
        "documents": documents,
        "latency": time.time() - started,
        "failed": False,
    }


@dataclass(frozen=True)
class SearchReply:
    """One search of the endpoint: the documents in its order, or why none.

    ``error`` set means the search did not happen (HTTP error, timeout, a
    search error the Space reported, no references in the reply): never a
    miss.
    """

    documents: list[dict[str, Any]]
    latency: float
    error: str = ""


def search_endpoint(
    space: SpaceConfig,
    query: str,
    *,
    limit: int,
    similarity_threshold: float,
    timeout: float = 300.0,
) -> SearchReply:
    """Search the endpoint the way a consumer's query does, through preview.

    The answer is held to ``RETRIEVAL_ONLY_TOKENS``: only the references are
    read. On a ``both`` endpoint the latency still includes that one-token
    generation; on ``raw`` it is the search alone.
    """
    started = time.time()
    headers = {"Authorization": f"Bearer {space.token}"} if space.token else None
    try:
        resp = httpx.post(
            f"{space.url}/api/v1/endpoints/{space.endpoint}/preview",
            json={
                "messages": query,
                "limit": limit,
                "similarity_threshold": similarity_threshold,
                "max_tokens": RETRIEVAL_ONLY_TOKENS,
            },
            headers=headers,
            timeout=timeout,
        )
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        return SearchReply([], time.time() - started, f"{type(exc).__name__}: {exc}")
    latency = time.time() - started
    if resp.status_code >= 400:
        return SearchReply([], latency, f"HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
    except ValueError:
        return SearchReply([], latency, "the reply is not JSON")
    if data.get("search_error"):
        return SearchReply([], latency, str(data["search_error"]))
    references = data.get("references")
    if not isinstance(references, dict):
        # A summary endpoint strips its references; a dataset-less one has none.
        return SearchReply([], latency, "the reply carries no references")
    return SearchReply(list(references.get("documents") or []), latency)


def endpoint_retriever(
    space: SpaceConfig, settings: Settings | None = None
) -> Callable[[str], list[str]]:
    """What to check control questions with: a question in, texts back.

    Generation uses it to screen out a negative that retrieval does answer.
    A callable rather than a client, so generation does not depend on this
    package and the gate is testable offline.

    Raises ``EndpointFailed`` when the call fails, so a failure never reads as
    "retrieval found nothing".
    """
    conf = settings or get_settings()

    def retrieve(question: str) -> list[str]:
        outcome = ask_endpoint(
            space, question, settings=conf, max_tokens=RETRIEVAL_ONLY_TOKENS
        )
        if outcome["failed"]:
            error = str(outcome["answer"]).removeprefix(ERROR_PREFIX).strip()
            raise EndpointFailed(f"{space.key}: {error}")
        return [
            headed(fragment_header(doc.get("metadata") or {}), str(doc["content"]))
            for doc in outcome["documents"]
            if doc.get("content")
        ]

    return retrieve


# Values of the Space's own ``source`` key that name its connector, not an outlet.
_CONNECTOR_SOURCES = frozenset({"local_file"})


def _host(url: str) -> str:
    return urlsplit(url.strip()).netloc.lower().removeprefix("www.")


def fragment_header(meta: dict[str, Any]) -> str:
    """The article header of a found chunk, from what the endpoint returned
    with it: title, author, outlet, publish date; empty — none known.

    The outlet is the header's ``source`` where the Space returns it, else the
    article address's site.
    """
    source = str(meta.get("doc_source") or meta.get("source") or "").strip()
    outlet = (
        source
        if source and source not in _CONNECTOR_SOURCES
        else _host(str(meta.get("url") or ""))
    )
    return format_header(
        str(meta.get("title") or meta.get("doc_title") or ""),
        str(meta.get("author") or meta.get("doc_author") or ""),
        outlet,
        str(meta.get("published") or meta.get("doc_published_date") or ""),
    )


def headed(header: str, text: str) -> str:
    """A chunk's text under its article header."""
    return f"{header}\n{text}" if header else text


def from_source(doc: dict[str, Any], pair: QaPair) -> bool:
    """Whether a found chunk belongs to the document the question grew from."""
    meta = doc.get("metadata") or {}
    return bool(
        meta.get("doc_id") == pair.doc_id
        or (pair.file_name and meta.get("file_name") == pair.file_name)
    )


def check_retrieval(
    documents: list[dict[str, Any]], pair: QaPair, *, max_chars: int = 2000
) -> dict[str, Any]:
    """The rank, among what was found, of the document the question grew from.

    In arm C it tells an abstention on a retrieval miss (correct behaviour)
    from one on a hit (blindness).

    Args:
        documents: What the endpoint returned, in its own order
        pair: The item, for recognising the chunk it grew from
        max_chars: The ceiling on one chunk's text. Not a storage limit: arm
            C's prompt is assembled from what this returns, so it decides what
            the model is shown. Callers inside a run pass
            ``fragment_max_chars``.
    """
    rank = 0
    for position, doc in enumerate(documents, start=1):
        if from_source(doc, pair):
            rank = position
            break

    return {
        "retrieval_hit": bool(rank),
        "retrieval_rank": rank or None,
        "retrieved": [
            {
                "file_name": (doc.get("metadata") or {}).get("file_name", ""),
                # The Space's chunk id; with the hybrid ranks below, what the
                # run's archive search record is read from.
                CHUNK_ID: str(doc.get("document_id") or ""),
                **chunk_ranks(doc.get("metadata") or {}),
                # The article header arm C shows above the chunk; "" — none known.
                "header": fragment_header(doc.get("metadata") or {}),
                "score": round(float(doc.get("similarity_score") or 0), 3),
                # The chunk's text: what grounding is checked against and what
                # arm C puts into the model's prompt.
                "content": str(doc.get("content") or "")[:max_chars],
                # The length before the cut, so a shortened chunk can say so.
                "chars": len(str(doc.get("content") or "")),
            }
            for doc in documents
        ],
    }


def endpoint_mode(space: SpaceConfig) -> str:
    """The endpoint mode at run time: raw / summary / both.

    It is read now and recorded beside the answer: the mode can be switched, and
    an old verdict relates to the previous one.
    """
    try:
        resp = httpx.get(f"{space.url}/api/v1/endpoints/{space.endpoint}", timeout=30)
        if resp.status_code < 400:
            return str(resp.json().get("response_type") or "")
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        logger.debug(f"{space.key}: the endpoint mode was not read: {exc}")
    return ""
