"""The Exa API engine's search trail as reports show it: the queries an answer
ran and the pages each one found.

Only the Exa API engine ("exa") records them; OpenRouter's searches report
citations alone. A found page counts as evidence even when the answer does not
cite it: the model read it.

With the context source "search_tool" each page also keeps its ``origin``:
"corpus" (an endpoint fragment, which may have no URL) or "web".
"""

from __future__ import annotations

from typing import Any

from syft_benchmark.llm.exa import ORIGIN_CORPUS
from syft_benchmark.llm.web_search import cites_article
from syft_benchmark.retrieval.archive_search import CHUNK_ID

# The key the queries are kept under: in chat() usage, in a result's audit
# record, in a transcript entry and in a web check record.
QUERIES_KEY = "web_search_queries"


def _text(value: Any) -> str:
    return str(value) if value is not None else ""


def _kept_pages(item: dict[str, Any]) -> list[dict[str, Any]]:
    """A search's pages a report shows: a page without a URL only as an
    endpoint fragment."""
    return [
        page
        for page in item.get("results") or []
        if isinstance(page, dict)
        and (page.get("url") or page.get("origin") == ORIGIN_CORPUS)
    ]


def _shaped(page: dict[str, Any], text_chars: int | None) -> dict[str, Any]:
    text = _text(page.get("text"))
    shaped = {
        "url": _text(page.get("url")),
        "title": _text(page.get("title")),
        "published_date": _text(page.get("published_date")) or None,
        "text": text if text_chars is None else text[:text_chars],
    }
    if page.get("origin"):
        shaped["origin"] = _text(page.get("origin"))
    return shaped


def queries_of(found: Any, text_chars: int | None = None) -> list[dict[str, Any]]:
    """The queries in a stored shape: [{query, results: [{url, title,
    published_date, text}]}], a page with an ``origin`` keeping it.
    ``text_chars`` cuts each page's text; None keeps it whole. A page without
    a URL is kept only as an endpoint fragment."""
    return [
        {
            "query": _text(item.get("query")),
            "results": [_shaped(page, text_chars) for page in _kept_pages(item)],
        }
        for item in (found if isinstance(found, list) else [])
        if isinstance(item, dict)
    ]


# A page's text in a detail view: whole as the model saw it, up to this cap
# (four times the defaults of exa_highlights_max_characters and fragment_max_chars);
# a longer one is cut and flagged ``text_truncated``.
VIEW_TEXT_CHARS = 8000


def _record_chunks(item: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The search tool's record of the endpoint search behind one search, per
    chunk id (its file name, whether it is of the question's document)."""
    record = item.get("retrieval")
    found = record.get("found") if isinstance(record, dict) else None
    return {
        str(f[CHUNK_ID]): f
        for f in (found if isinstance(found, list) else [])
        if isinstance(f, dict) and f.get(CHUNK_ID)
    }


def queries_view(
    found: Any, article_url: str = "", text_chars: int = VIEW_TEXT_CHARS
) -> list[dict[str, Any]]:
    """The queries as a detail view shows them: the ``queries_of`` shape with
    each page's text up to ``text_chars`` (``text_truncated`` when cut), and

    - ``is_article``: the page is the question's own article. Any page by its
      URL (as ``cites_article`` matches it); an endpoint fragment also by the
      search record's ``source`` flag on its chunk (set at search time when
      the chunk belongs to the question's document). False where neither is
      known (an old run without the record, an unknown address).
    - ``file_name``: an endpoint fragment's file in the archive, from the
      search record; absent where the record does not have it.
    """
    out: list[dict[str, Any]] = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict):
            continue
        chunks = _record_chunks(item)
        results = []
        for page in _kept_pages(item):
            shaped = _shaped(page, None)
            text = shaped["text"]
            shaped["text"] = text[:text_chars]
            shaped["text_truncated"] = len(text) > text_chars
            chunk = chunks.get(_text(page.get(CHUNK_ID)), {})
            by_url = bool(shaped["url"]) and bool(cites_article([shaped], article_url))
            shaped["is_article"] = by_url or bool(chunk.get("source"))
            if shaped.get("origin") == ORIGIN_CORPUS and chunk.get("file_name"):
                shaped["file_name"] = _text(chunk["file_name"])
            results.append(shaped)
        out.append({"query": _text(item.get("query")), "results": results})
    return out


def queries_in(record: Any) -> list[dict[str, Any]] | None:
    """The queries a record kept, from its top level or its ``call``; None —
    it has none (another engine, or no search)."""
    if not isinstance(record, dict):
        return None
    found = record.get(QUERIES_KEY)
    if found is None and isinstance(record.get("call"), dict):
        found = record["call"].get(QUERIES_KEY)
    return found if isinstance(found, list) else None


def found_pages(queries: Any) -> list[dict[str, str]]:
    """Every page the queries found, as {url, title}, the first of each URL."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in queries_of(queries):
        for page in item["results"]:
            if not page["url"] or page["url"] in seen:
                continue
            seen.add(page["url"])
            out.append({"url": page["url"], "title": page["title"]})
    return out


def finds_article(queries: Any, article_url: str) -> bool | None:
    """Whether a page the search found is the question's own article: by its
    URL, or an endpoint fragment of the question's document (the search
    record's ``source`` flag).

    None when the search kept no queries (not the Exa API engine), or the
    article's address is unknown and no fragment is marked.
    """
    if not isinstance(queries, list):
        return None
    if any(
        page["is_article"]
        for item in queries_view(queries, article_url)
        for page in item["results"]
    ):
        return True
    return cites_article(found_pages(queries), article_url)


def queries_text(queries: Any, text_chars: int = 300, article_url: str = "") -> str:
    """The queries and their pages as plain lines, for a spreadsheet cell; a
    page of the search tool is marked by its origin ("[corpus]", "[web]"),
    the question's own article (``queries_view``) by "[article]"."""
    lines: list[str] = []
    for item in queries_view(queries, article_url, text_chars):
        lines.append(f"? {item['query']}")
        for page in item["results"]:
            marks = [
                f"[{page['origin']}]" if page.get("origin") else "",
                "[article]" if page["is_article"] else "",
            ]
            parts = (*marks, page["url"], page["title"])
            head = "  " + " ".join(part for part in parts if part).rstrip()
            lines.append(head)
            if page["text"]:
                lines.append(f"    {' '.join(page['text'].split())}")
    return "\n".join(lines)
