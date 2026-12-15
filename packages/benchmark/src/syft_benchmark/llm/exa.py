"""Web search through the Exa API, called by the benchmark itself.

The engine "exa" (``WebSearchEngine.EXA``) does not hand search to the model's
provider: chat() offers the model a plain ``web_search`` function, runs every
call it makes against Exa, and sends the results back as tool messages. A model
without tool calling gets one search on the request, inserted into the user
message. Either way the benchmark sets the excluded domains, the result count
and the search cap, works with any OpenAI-compatible provider, and keeps every
query with the pages found.

https://docs.exa.ai/reference/search
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from syft_benchmark.config import ExaContent, Settings, check_model_host
from syft_benchmark.llm import cost
from syft_benchmark.llm.errors import (
    BUSY_RETRIES,
    LLMError,
    LLMFatalError,
    backoff_delay,
    error_detail,
    retry_after_of,
)

# The engine name, as chat() is asked for it and as usage records it.
EXA_API = "exa"

# The function the model is offered.
TOOL_NAME = "web_search"
FUNCTION_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "Search the web. Returns the top results, each with its title, URL, "
            "publication date when known, and excerpts of the page text."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "The search query"}
            },
            "required": ["query"],
        },
    },
}

# How the model is given search: the function first, forced on the first turn;
# then the function unforced, where forcing is refused; then the results put
# into the prompt, where tools are refused.
FUNCTION = "function"
PROMPT = "prompt"
REQUIRED = "required"
# (mechanism, forcing), the best first.
STEPS: tuple[tuple[str, str], ...] = (
    (FUNCTION, REQUIRED),
    (FUNCTION, ""),
    (PROMPT, ""),
)

# The most searches one call may make when its role sets no cap: the tool loop
# must end somewhere.
SAFETY_CAP = 8
# Tool turns past the cap the model may still answer with a tool call before
# the call fails: tool_choice "none" is a request, not every provider keeps it.
_OVERFLOW_TURNS = 2
# Told to the model once its searches are spent.
LIMIT_REACHED = (
    "The search limit for this answer is reached. Answer now with what you have found."
)
# The longest query sent; a prompt-mode query is the whole user message.
QUERY_MAX = 2000
# Seconds per Exa request.
TIMEOUT = 60.0
# Network failures and busy replies waited out per search.
RETRIES = 3
# Between two highlights of one page, as OpenRouter's Exa search joins them.
HIGHLIGHTS_JOIN = " [...] "

# Exa's answers that no retry cures: the key, or the money behind it.
_FATAL_STATUS = frozenset({401, 402, 403})
_BUSY_STATUS = frozenset({429, 500, 502, 503, 504})


class ExaError(LLMError):
    """One Exa search failed: the call it served fails as a technical error."""


class ExaFatalError(LLMFatalError):
    """Exa refused the key (bad key, no credit): every search would fail."""


class CorpusSearchError(LLMError):
    """The endpoint search behind the search tool failed: the call fails as a
    technical error, never answered from Exa alone."""


# How long a refused key keeps Exa out of the process's calls: they go
# straight to OpenRouter's Exa plugin instead of each paying for a refusal.
# After it, one call tries Exa again (credit may have been topped up).
REFUSED_FOR_SECONDS = 600.0

_refused_until = 0.0
_refused_reason = ""
_REFUSED_LOCK = threading.Lock()


def mark_refused(reason: str) -> None:
    """Remember that Exa refused the key, for ``REFUSED_FOR_SECONDS``."""
    global _refused_until, _refused_reason
    with _REFUSED_LOCK:
        _refused_until = time.monotonic() + REFUSED_FOR_SECONDS
        _refused_reason = reason


def refused_reason() -> str:
    """Why Exa is not to be called now; "" — it may be."""
    with _REFUSED_LOCK:
        return _refused_reason if time.monotonic() < _refused_until else ""


def reset_refused() -> None:
    """Forget a refusal (tests, and a key just stored)."""
    global _refused_until, _refused_reason
    with _REFUSED_LOCK:
        _refused_until, _refused_reason = 0.0, ""


def _clean(value: Any) -> str:
    """A string from Exa without NUL, which Postgres refuses."""
    return str(value or "").replace("\x00", "").strip()


# Where a result of the search tool came from (context source "search_tool"):
# kept with the page, never shown to the model.
ORIGIN_CORPUS = "corpus"
ORIGIN_WEB = "web"


@dataclass
class Page:
    """One search result as the model was shown it and as it is kept.

    ``text`` is exactly what the model read of the page: its highlights joined
    by ``HIGHLIGHTS_JOIN``, or the head of its text (``exa_content``); for an
    endpoint fragment, its text cut to ``fragment_max_chars``. ``origin`` and
    ``chunk_id`` are set by the search tool only and are not shown.
    """

    url: str
    title: str
    published_date: str
    text: str
    origin: str = ""
    chunk_id: str = ""

    def as_dict(self) -> dict[str, str]:
        out = {
            "url": self.url,
            "title": self.title,
            "published_date": self.published_date,
            "text": self.text,
        }
        if self.origin:
            out["origin"] = self.origin
        if self.chunk_id:
            out["chunk_id"] = self.chunk_id
        return out


@dataclass
class Found:
    """One search: the query, the pages, and what Exa charged (None — not said).

    ``retrieval`` is the search tool's record of the endpoint search behind
    it (ranks, the fragments shown); None — no endpoint search.
    """

    query: str
    pages: list[Page] = field(default_factory=list)
    cost_usd: float | None = None
    retrieval: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "query": self.query,
            "results": [p.as_dict() for p in self.pages],
        }
        if self.retrieval is not None:
            out["retrieval"] = self.retrieval
        return out


@dataclass(frozen=True)
class CorpusFound:
    """What the endpoint found for one query of the search tool.

    Attributes:
        pages: Every fragment found, in the endpoint's order, as pages with
            ``origin`` corpus and a ``chunk_id`` (the dedupe key)
        record: Kept with the search, never shown (ranks of the source chunk)
    """

    pages: list[Page]
    record: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SearchTool:
    """The context source "search_tool": what one web_search call returns.

    ``total`` results per search in both arms. With ``corpus`` (arm C) the
    endpoint is searched with the model's query first and up to
    ``corpus_take`` fragments not shown earlier in the same answer lead; Exa
    fills the remaining places. Nothing marks a result's origin to the model.
    Exa failures are not handed to OpenRouter's plugin: the corpus would be
    lost and arm C would silently become arm A.

    Attributes:
        total: Results per search (``search_tool_max_results``)
        corpus: The endpoint search, query in; None — Exa alone (arm A)
        corpus_take: Fragments per search at most (``context_docs``)
    """

    total: int
    corpus: Callable[[str], CorpusFound] | None = None
    corpus_take: int = 0


def _cost_of(data: dict[str, Any]) -> float | None:
    raw = (data.get("costDollars") or {}).get("total")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _highlights_of(item: dict[str, Any]) -> str:
    """The highlights of one result, joined; "" — Exa returned none."""
    raw = item.get("highlights")
    if not isinstance(raw, list):
        return ""
    return HIGHLIGHTS_JOIN.join(t for t in (_clean(h) for h in raw) if t)


def _pages_of(data: dict[str, Any], content: ExaContent, limit: int) -> list[Page]:
    """The results as shown to the model. A page without highlights is shown
    by its title, URL and date alone: no page text is asked for with them."""
    pages: list[Page] = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = _clean(item.get("url"))
        if not url:
            continue
        pages.append(
            Page(
                url=url,
                title=_clean(item.get("title")),
                published_date=_clean(item.get("publishedDate")),
                # Exa keeps to maxCharacters; cut again so what is kept never
                # exceeds what the setting says.
                text=(
                    _highlights_of(item)
                    if content is ExaContent.HIGHLIGHTS
                    else _clean(item.get("text"))
                )[:limit],
            )
        )
    return pages


def search(
    query: str,
    conf: Settings,
    excluded: list[str] | None = None,
    *,
    num_results: int | None = None,
) -> Found:
    """One Exa search.

    Args:
        query: What to search for; cut to ``QUERY_MAX`` characters
        conf: The settings: key, address, result count, what of each page
            and how much (``exa_content``), perimeter
        excluded: Domains Exa leaves out (``excludeDomains``)
        num_results: Results to ask for; None — ``web_search_max_results``

    Returns:
        The query, the pages found and Exa's charge

    Raises:
        ExternalCallBlocked: the Exa address is outside the perimeter
        ExaFatalError: there is no key, or Exa refused it
        ExaError: the search failed after its retries
    """
    check_exa(conf)
    url = f"{conf.exa_url.rstrip('/')}/search"
    query = _clean(query)[:QUERY_MAX]
    content, limit = _content_of(conf)
    contents: dict[str, Any] = (
        {"highlights": {"query": query, "maxCharacters": limit}}
        if content is ExaContent.HIGHLIGHTS
        else {"text": {"maxCharacters": limit}}
    )
    body: dict[str, Any] = {
        "query": query,
        "type": "auto",
        "numResults": (
            conf.web_search_max_results if num_results is None else num_results
        ),
        "contents": contents,
    }
    if excluded:
        body["excludeDomains"] = list(excluded)
    headers = {"x-api-key": conf.exa_api_key.strip()}

    last = ""
    for attempt in range(1, RETRIES + 2):
        retry_after: float | None = None
        try:
            resp = httpx.post(url, json=body, headers=headers, timeout=TIMEOUT)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last = f"{type(exc).__name__}: {exc}"
        else:
            if resp.status_code < 400:
                try:
                    data = resp.json()
                except ValueError:
                    raise ExaError(
                        f"Exa search returned no JSON: {resp.text[:200]}"
                    ) from None
                return Found(
                    query=query,
                    pages=_pages_of(data, content, limit),
                    cost_usd=_cost_of(data),
                )
            try:
                refusal = resp.json()
            except ValueError:
                refusal = None
            detail = f"{resp.status_code}: {error_detail(refusal, resp.text)}"
            if resp.status_code in _FATAL_STATUS:
                fatal = ExaFatalError(f"Exa key refused -> {detail}")
                fatal.status = resp.status_code
                raise fatal
            if resp.status_code not in _BUSY_STATUS:
                raise ExaError(f"Exa search failed -> {detail}")
            last = detail
            retry_after = retry_after_of(resp.headers)
        if attempt > RETRIES:
            break
        time.sleep(backoff_delay(min(attempt, BUSY_RETRIES), retry_after))
    raise ExaError(f"Exa search failed after {RETRIES + 1} attempts -> {last}")


def _content_of(conf: Settings) -> tuple[ExaContent, int]:
    """What of each page is asked for, and its cap in characters."""
    content = ExaContent(conf.exa_content)
    if content is ExaContent.HIGHLIGHTS:
        return content, conf.exa_highlights_max_characters
    return content, conf.exa_max_characters


def check_exa(conf: Settings) -> None:
    """Fail before the first request when Exa cannot be called at all.

    Raises:
        ExternalCallBlocked: the Exa address is outside the perimeter
        ExaFatalError: there is no Exa API key
    """
    if not conf.exa_available():
        raise ExaFatalError(
            "the exa search engine needs an Exa API key: set EXA_API_KEY "
            "(or BENCH_EXA_API_KEY)"
        )
    check_model_host(f"{conf.exa_url.rstrip('/')}/search", conf)


def _results_text(found: Found) -> str:
    """The pages of one search, numbered, as the model reads them."""
    if not found.pages:
        return "No results found."
    blocks = []
    for number, page in enumerate(found.pages, 1):
        # Only an endpoint fragment can lack a URL; none is invented for it.
        lines = [f"[{number}] {page.title or page.url}".rstrip()]
        if page.url:
            lines.append(f"URL: {page.url}")
        if page.published_date:
            lines.append(f"Published: {page.published_date}")
        if page.text:
            lines.append(page.text)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def sources_block(found: list[Found]) -> str:
    """Search results put into the user message, as OpenRouter's web plugin
    puts them for a model that takes no tools."""
    today = datetime.now(UTC).date().isoformat()
    pages = Found(query="", pages=[p for f in found for p in f.pages])
    return (
        f"A web search was conducted on {today}. Incorporate the following web "
        "search results into your response where they are relevant, and cite "
        "the sources you use by their URL.\n\n"
        f"{_results_text(pages)}"
    )


def _query_of(arguments: Any) -> str:
    """The query of one function call; its arguments are a JSON string or,
    from some providers, an object already."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except ValueError:
            return str(arguments).strip()
    if isinstance(arguments, dict):
        return str(arguments.get("query") or "").strip()
    return ""


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
    return ""


class ExaSearch:
    """The state of one chat() call that searches through Exa.

    Holds the caller's messages (never changed), the tool turns added to a
    copy of them, every search made and what Exa charged, and writes the next
    request's messages and tool fields into the body.
    """

    def __init__(
        self,
        conf: Settings,
        messages: list[dict[str, Any]],
        *,
        mechanism: str,
        cap: int,
        excluded: list[str],
        role: str | None,
        skipped: int = 0,
        query: str = "",
        tool: SearchTool | None = None,
    ) -> None:
        self.conf = conf
        # The search tool's merge; None — Exa alone, web_search_max_results.
        self.tool = tool
        # Fragments shown earlier in this answer, never shown again.
        self.shown_chunks: set[str] = set()
        self.base = [dict(m) for m in messages]
        # What prompt mode searches for; "" — the last user message.
        self.query = query.strip()
        self.cap = cap if cap > 0 else SAFETY_CAP
        self.excluded = list(excluded)
        self.role = role
        self.base_mechanism = mechanism
        steps = list(STEPS) if mechanism == FUNCTION else [(PROMPT, "")]
        self.steps = steps[min(skipped, len(steps) - 1) :]
        self.turns: list[dict[str, Any]] = []
        self.found: list[Found] = []
        self.searches = 0
        self.cost_usd: float | None = None
        # Assistant turns that called the tool, and those that did after it
        # was closed.
        self.tool_turns = 0
        self.overflow = 0
        # The results put into the user message in prompt mode.
        self.sources = ""

    @property
    def mechanism(self) -> str:
        return self.steps[0][0]

    @property
    def forcing(self) -> str:
        return self.steps[0][1]

    @property
    def skipped(self) -> int:
        """How many of the function's steps a refusal has cost."""
        return len(STEPS) - len(self.steps) if self.base_mechanism == FUNCTION else 0

    @property
    def exhausted(self) -> bool:
        """No more searches: the cap is reached, or the model has spent as
        many turns on the tool as the cap allows searches (empty queries,
        another tool's name) and must answer."""
        return self.searches >= self.cap or self.tool_turns >= self.cap

    def _search(self, query: str) -> Found:
        found = (
            search(query, self.conf, self.excluded)
            if self.tool is None
            else self._merged(query, self.tool)
        )
        self.searches += 1
        self.found.append(found)
        cost.charge_exa(found.cost_usd, cost.role_of(self.role))
        if found.cost_usd is not None:
            self.cost_usd = (self.cost_usd or 0.0) + found.cost_usd
        return found

    def _merged(self, query: str, tool: SearchTool) -> Found:
        """One search of the search tool: endpoint fragments first, then Exa
        up to ``tool.total``; no Exa call when the fragments fill it.

        Raises:
            CorpusSearchError: the endpoint search failed
            ExaError, ExaFatalError: the Exa search failed
        """
        corpus: list[Page] = []
        record: dict[str, Any] | None = None
        if tool.corpus is not None:
            found = tool.corpus(query)
            for page in found.pages:
                if len(corpus) >= min(tool.corpus_take, tool.total):
                    break
                if page.chunk_id in self.shown_chunks:
                    continue
                corpus.append(page)
            self.shown_chunks.update(page.chunk_id for page in corpus)
            record = {**found.record, "shown": [page.chunk_id for page in corpus]}
        remainder = tool.total - len(corpus)
        if remainder > 0:
            web = search(query, self.conf, self.excluded, num_results=remainder)
        else:
            web = Found(query=_clean(query)[:QUERY_MAX])
        pages = web.pages[:remainder] if remainder > 0 else []
        for page in pages:
            page.origin = ORIGIN_WEB
        return Found(
            query=web.query,
            pages=[*corpus, *pages],
            cost_usd=web.cost_usd,
            retrieval=record,
        )

    def start(self) -> None:
        """What the first request needs: in prompt mode, the search."""
        if self.mechanism == PROMPT:
            self._prompt_search()

    def _prompt_search(self) -> None:
        # Searches the function already made are shown as they are; only a
        # call that made none searches, once, for the request itself.
        if not self.found:
            self._search(self.query or _last_user_text(self.base))
        self.sources = sources_block(self.found)
        self.turns = []

    def step_down(self) -> bool:
        """The next way down after a refusal; False — there is none."""
        if len(self.steps) < 2:
            return False
        if self.forcing == REQUIRED and self.searches:
            # Forcing applies to the first turn only; a later refusal is of
            # the tool itself.
            self.steps = [s for s in self.steps if s[0] == PROMPT]
        else:
            self.steps.pop(0)
        if self.mechanism == PROMPT:
            self._prompt_search()
        return True

    def messages(self) -> list[dict[str, Any]]:
        if self.mechanism == PROMPT:
            out = [dict(m) for m in self.base]
            for message in reversed(out):
                if message.get("role") == "user":
                    text = message.get("content")
                    if isinstance(text, list):
                        part = {"type": "text", "text": self.sources}
                        message["content"] = [*text, part]
                    else:
                        message["content"] = (
                            f"{text}\n\n{self.sources}" if text else self.sources
                        )
                    break
            else:
                out.append({"role": "user", "content": self.sources})
            return out
        return [*self.base, *self.turns]

    def apply(self, body: dict[str, Any]) -> None:
        """Write the next request's messages and tool fields into ``body``."""
        for key in ("tools", "tool_choice", "plugins", "max_tool_calls"):
            body.pop(key, None)
        body["messages"] = self.messages()
        if self.mechanism == PROMPT:
            return
        body["tools"] = [FUNCTION_TOOL]
        if self.exhausted:
            # Out of searches: the model must answer. The tool stays declared,
            # since the history holds calls of it and some providers refuse
            # tool messages without the tool. "none" alone is not enough: a
            # model that still wants to search (Claude) ends its turn empty,
            # so it is also told to answer.
            body["tool_choice"] = "none"
            body["messages"].append({"role": "user", "content": LIMIT_REACHED})
        elif self.forcing == REQUIRED and not self.searches:
            body["tool_choice"] = REQUIRED

    def answer_calls(self, message: dict[str, Any]) -> None:
        """Run the searches one assistant turn asked for and add the turn and
        its results to the exchange.

        Raises:
            ExaError: a search failed, or the model kept calling the tool past
                the cap
            ExaFatalError: Exa refused the key
        """
        calls = [c for c in message.get("tool_calls") or [] if isinstance(c, dict)]
        if self.exhausted:
            self.overflow += 1
            if self.overflow > _OVERFLOW_TURNS:
                raise ExaError(
                    f"the model kept calling {TOOL_NAME} past its cap of "
                    f"{self.cap} searches"
                )
        assistant: dict[str, Any] = {
            "role": "assistant",
            "content": message.get("content") or "",
            "tool_calls": calls,
        }
        # Reasoning models that call tools need their reasoning back with the
        # calls (OpenRouter's reasoning_details, Gemini's thought signatures).
        for key in ("reasoning", "reasoning_details"):
            if message.get(key):
                assistant[key] = message[key]
        self.tool_turns += 1
        replies: list[dict[str, Any]] = []
        for index, call in enumerate(calls):
            function = call.get("function") or {}
            call_id = str(call.get("id") or f"call_{len(self.turns)}_{index}")
            call.setdefault("id", call_id)
            if function.get("name") != TOOL_NAME:
                text = (
                    f"Unknown tool {function.get('name')!r}; only {TOOL_NAME} exists."
                )
            elif self.searches >= self.cap:
                text = LIMIT_REACHED
            else:
                query = _query_of(function.get("arguments"))
                if not query:
                    text = "The search needs a non-empty query."
                else:
                    text = _results_text(self._search(query))
            replies.append({"role": "tool", "tool_call_id": call_id, "content": text})
        self.turns.extend([assistant, *replies])

    def citations(self) -> list[dict[str, str]]:
        """Every page the model was shown, as {url, title}, deduplicated."""
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for found in self.found:
            for page in found.pages:
                if not page.url or page.url in seen:
                    continue
                seen.add(page.url)
                out.append({"url": page.url, "title": page.title})
        return out

    def usage(self, calls: int) -> dict[str, Any]:
        """The search keys chat() returns for this call; ``calls`` is the
        role's own cap (zero — none, the safety cap applied)."""
        out: dict[str, Any] = {
            "web_search": EXA_API,
            "web_search_via": self.mechanism,
            "web_search_forced": self.forcing or False,
            "web_search_requests": self.searches,
            "web_search_queries": [f.as_dict() for f in self.found],
            "citations": self.citations(),
            "exa_cost_usd": self.cost_usd,
        }
        if self.excluded:
            out["web_search_exclusion"] = True
        if calls:
            out["web_search_max_calls"] = calls
            out["web_search_over_cap"] = self.searches > calls
        return out
