"""The Exa API engine's search trail as reports show it: the queries an answer
ran and the pages each one found.

Only the Exa API engine ("exa") records them; OpenRouter's searches report
citations alone. A found page counts as evidence even when the answer does not
cite it: the model read it.
"""

from __future__ import annotations

from typing import Any

from syft_benchmark.llm.web_search import cites_article

# The key the queries are kept under: in chat() usage, in a result's audit
# record, in a transcript entry and in a web check record.
QUERIES_KEY = "web_search_queries"


def _text(value: Any) -> str:
    return str(value) if value is not None else ""


def queries_of(found: Any, text_chars: int | None = None) -> list[dict[str, Any]]:
    """The queries in a stored shape: [{query, results: [{url, title,
    published_date, text}]}]. ``text_chars`` cuts each page's text; None
    keeps it whole."""
    out: list[dict[str, Any]] = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict):
            continue
        results = []
        for page in item.get("results") or []:
            if not isinstance(page, dict) or not page.get("url"):
                continue
            text = _text(page.get("text"))
            results.append(
                {
                    "url": _text(page.get("url")),
                    "title": _text(page.get("title")),
                    "published_date": _text(page.get("published_date")) or None,
                    "text": text if text_chars is None else text[:text_chars],
                }
            )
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
            if page["url"] in seen:
                continue
            seen.add(page["url"])
            out.append({"url": page["url"], "title": page["title"]})
    return out


def finds_article(queries: Any, article_url: str) -> bool | None:
    """Whether a page the search found is the question's own article.

    None when the search kept no queries (not the Exa API engine) or the
    article's address is unknown.
    """
    if not isinstance(queries, list):
        return None
    return cites_article(found_pages(queries), article_url)


def queries_text(queries: Any, text_chars: int = 300) -> str:
    """The queries and their pages as plain lines, for a spreadsheet cell."""
    lines: list[str] = []
    for item in queries_of(queries, text_chars):
        lines.append(f"? {item['query']}")
        for page in item["results"]:
            head = f"  {page['url']} {page['title']}".rstrip()
            lines.append(head)
            if page["text"]:
                lines.append(f"    {' '.join(page['text'].split())}")
    return "\n".join(lines)
