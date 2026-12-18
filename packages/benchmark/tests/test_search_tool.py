"""The context source "search_tool": the archive behind the model's own search.

Both arms ask the question alone under one instruction; a web_search call
returns Exa pages in arm A, and in arm C the endpoint's fragments for the
model's query first, Exa filling the rest. No database and no network: the
provider, Exa and the endpoint are fakes.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest

from syft_benchmark.config import (
    ContextMode,
    ContextSource,
    Settings,
    SpaceConfig,
    WebSearchEngine,
)
from syft_benchmark.control.schemas import Instrument
from syft_benchmark.llm import Provider, catalog, chat, cost, exa
from syft_benchmark.llm.catalog import Catalog, ModelEntry
from syft_benchmark.llm.errors import LLMFatalError
from syft_benchmark.llm.exa import CorpusFound, CorpusSearchError, SearchTool
from syft_benchmark.report.search_pages import (
    finds_article,
    queries_of,
    queries_text,
    queries_view,
)
from syft_benchmark.retrieval.arm_c import SHOWN_KEY
from syft_benchmark.runs import Pool, RunCache
from syft_benchmark.runs.execute import (
    _WITH_CONTEXT_SYSTEM,
    CLOSED_BOOK_SYSTEM,
    SEARCH_TOOL_NEEDS_EXA,
    SEARCH_TOOL_NEEDS_FRAGMENTS,
    SEARCH_TOOL_NEEDS_WEB_SEARCH,
    SEARCH_TOOL_SYSTEM,
    aask_once,
    arm_blocker,
    arm_source,
    blocker_code,
    with_context_prompt,
)
from syft_benchmark.runs.search_tool import (
    SEARCH_INDEX_KEY,
    TOOL_FRAGMENTS,
    fragment_page,
    search_record,
    tool_retrieval,
)

from fakes import OPENROUTER, FakePair

TOOLS = "openai/gpt-5"
NO_TOOLS = "gryphe/mythomax"


@pytest.fixture(autouse=True)
def known_models(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped = Catalog(
        models={
            TOOLS: ModelEntry(id=TOOLS, name=TOOLS, supports=["temperature", "tools"]),
            NO_TOOLS: ModelEntry(id=NO_TOOLS, name=NO_TOOLS, supports=["temperature"]),
        }
    )
    monkeypatch.setattr(catalog, "load", lambda settings=None: shipped)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    exa.reset_refused()


def _settings(**overrides: Any) -> Settings:
    body: dict[str, Any] = {
        "ollama_url": OPENROUTER,
        "llm_api_key": "sk-or-test",
        "subject_url": OPENROUTER,
        "subject_key": "sk-or-test",
        "allow_external_models": True,
        "external_hosts": ["openrouter.ai", "api.exa.ai"],
        "web_search_engine": WebSearchEngine.EXA,
        "exa_api_key": "exa-test",
        "context_source": ContextSource.SEARCH_TOOL,
        "web_search_max_calls": 3,
    }
    body.update(overrides)
    return Settings(**body)


def _doc(n: int, **meta: Any) -> dict[str, Any]:
    """One fragment as the endpoint returns it."""
    return {
        "document_id": f"chunk-{n}",
        "content": f"archive text {n}",
        "similarity_score": 0.9 - n / 100,
        "metadata": {
            "doc_id": f"doc-{n}",
            "file_name": f"article-{n}.md",
            "title": f"Archive title {n}",
            "url": f"https://outlet.test/{n}",
            "published": f"2026-12-0{n % 9 + 1}T08:00:00",
            **meta,
        },
    }


def _web(n: int) -> dict[str, Any]:
    return {
        "url": f"https://site{n}.test/a",
        "title": f"Web title {n}",
        "publishedDate": "2026-12-01T00:00:00.000Z",
        "highlights": [f"web text {n}"],
    }


def _exa_reply(count: int, start: int = 1) -> dict[str, Any]:
    return {
        "results": [_web(n) for n in range(start, start + count)],
        "costDollars": {"total": 0.005},
    }


def _calls(*queries: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"c{i}-{q}",
                            "type": "function",
                            "function": {
                                "name": "web_search",
                                "arguments": json.dumps({"query": q}),
                            },
                        }
                        for i, q in enumerate(queries)
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"cost": 0.01},
    }


def _answer(text: str = "Port 5442.") -> dict[str, Any]:
    return {
        "choices": [
            {"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
        "usage": {"cost": 0.02},
    }


class _Fake:
    """The provider and Exa behind one ``httpx.post``; Exa answers with as many
    pages as it is asked for."""

    def __init__(self, llm: list[Any], exa_status: int = 200) -> None:
        self.llm = list(llm)
        self.exa_status = exa_status
        self.llm_bodies: list[dict[str, Any]] = []
        self.exa_bodies: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        body = json.loads(json.dumps(kwargs["json"]))
        request = httpx.Request("POST", url)
        if url.startswith("https://api.exa.ai"):
            self.exa_bodies.append(body)
            if self.exa_status != 200:
                return httpx.Response(self.exa_status, json={}, request=request)
            start = 1 + sum(b["numResults"] for b in self.exa_bodies[:-1])
            reply = _exa_reply(body["numResults"], start)
            return httpx.Response(200, json=reply, request=request)
        self.llm_bodies.append(body)
        return httpx.Response(200, json=self.llm.pop(0), request=request)

    def tool_texts(self) -> list[str]:
        """Every tool message the model was sent, in order."""
        last = self.llm_bodies[-1]["messages"]
        return [m["content"] for m in last if m.get("role") == "tool"]


def _corpus(
    documents: list[dict[str, Any]], pair: Any = None, max_chars: int = 2000
) -> tuple[Any, list[str]]:
    """A corpus search over fixed documents, and the queries it was asked."""
    asked: list[str] = []
    gold = pair or FakePair(doc_id="none", file_name="none.md")

    def run(query: str) -> CorpusFound:
        asked.append(query)
        return CorpusFound(
            pages=[fragment_page(d, max_chars) for d in documents],
            record=search_record(documents, gold),
        )

    return run, asked


def _chat(fake: _Fake, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> Any:
    monkeypatch.setattr(httpx, "post", fake)
    kwargs.setdefault("model", TOOLS)
    kwargs.setdefault("settings", _settings())
    kwargs.setdefault("role", cost.SUBJECTS)
    return chat(
        SEARCH_TOOL_SYSTEM,
        "What port does the rig use?",
        web_search=True,
        web_search_engine="exa",
        web_search_query="What port does the rig use?",
        **kwargs,
    )


# --- merge order: fragments on top of the same Exa results --------------------


def test_fragments_come_first_then_exa(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus, asked = _corpus([_doc(n) for n in range(1, 7)])
    fake = _Fake([_calls("rig port"), _answer()])
    tool = SearchTool(web_take=5, corpus=corpus, corpus_take=5)
    _answer_text, usage = _chat(fake, monkeypatch, search_tool=tool)

    assert asked == ["rig port"]
    assert [b["numResults"] for b in fake.exa_bodies] == [5]
    (search,) = usage["web_search_queries"]
    origins = [page["origin"] for page in search["results"]]
    assert origins == ["corpus"] * 5 + ["web"] * 5
    assert [p["title"] for p in search["results"][:5]] == [
        f"Archive title {n}" for n in range(1, 6)
    ]
    (text,) = fake.tool_texts()
    assert text.index("Archive title 5") < text.index("Web title 1")
    assert "[10] Web title 5" in text


def test_fewer_fragments_leave_the_exa_count_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus, _ = _corpus([_doc(1), _doc(2)])
    fake = _Fake([_calls("rig port"), _answer()])
    tool = SearchTool(web_take=5, corpus=corpus, corpus_take=5)
    _a, usage = _chat(fake, monkeypatch, search_tool=tool)

    assert [b["numResults"] for b in fake.exa_bodies] == [5]
    results = usage["web_search_queries"][0]["results"]
    assert [p["origin"] for p in results] == ["corpus"] * 2 + ["web"] * 5


def test_fragments_stop_at_corpus_take(monkeypatch: pytest.MonkeyPatch) -> None:
    corpus, _ = _corpus([_doc(n) for n in range(1, 7)])
    fake = _Fake([_calls("rig port"), _answer()])
    tool = SearchTool(web_take=3, corpus=corpus, corpus_take=4)
    _a, usage = _chat(fake, monkeypatch, search_tool=tool)

    assert [b["numResults"] for b in fake.exa_bodies] == [3]
    results = usage["web_search_queries"][0]["results"]
    assert [p["origin"] for p in results] == ["corpus"] * 4 + ["web"] * 3


def test_arm_a_gets_the_same_exa_count_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_calls("rig port"), _answer()])
    _a, usage = _chat(fake, monkeypatch, search_tool=SearchTool(web_take=5))

    assert [b["numResults"] for b in fake.exa_bodies] == [5]
    results = usage["web_search_queries"][0]["results"]
    assert len(results) == 5
    assert {p["origin"] for p in results} == {"web"}
    assert "retrieval" not in usage["web_search_queries"][0]


def test_excluded_domains_go_to_exa_in_both_arms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conf = _settings(web_search_excluded_domains=["outlet.test"])
    for tool in (
        SearchTool(web_take=5),
        SearchTool(web_take=5, corpus=_corpus([_doc(1)])[0], corpus_take=5),
    ):
        fake = _Fake([_calls("rig port"), _answer()])
        _chat(fake, monkeypatch, search_tool=tool, settings=conf)
        assert fake.exa_bodies[0]["excludeDomains"] == ["outlet.test"]


# --- what the model reads ------------------------------------------------------


def test_fragments_read_like_web_results(monkeypatch: pytest.MonkeyPatch) -> None:
    no_url = _doc(2)
    for key in ("url", "title"):
        no_url["metadata"].pop(key)
    corpus, _ = _corpus([_doc(1), no_url])
    fake = _Fake([_calls("rig port"), _answer()])
    tool = SearchTool(web_take=1, corpus=corpus, corpus_take=5)
    _chat(fake, monkeypatch, search_tool=tool)

    (text,) = fake.tool_texts()
    assert text.startswith(
        "[1] Archive title 1\nURL: https://outlet.test/1\n"
        "Published: 2026-12-02T08:00:00\narchive text 1\n\n"
    )
    # No URL in the metadata: none is made up; the file name stands as title.
    assert "[2] article-2\nPublished: 2026-12-03T08:00:00\narchive text 2" in text
    assert "[3] Web title 1\nURL: https://site1.test/a" in text
    for label in ("corpus", "archive:", "origin", "endpoint", "chunk-1", "[web]"):
        assert label not in text.lower().replace("archive text", "")


def test_fragment_text_is_cut_to_the_fragment_ceiling() -> None:
    doc = _doc(1)
    doc["content"] = "x" * 5000
    page = fragment_page(doc, 300)
    assert page.text == "x" * 300
    assert page.chunk_id == "chunk-1"


def test_front_matter_keys_give_title_url_and_date() -> None:
    page = fragment_page(
        {
            "content": "body",
            "metadata": {
                "doc_title": "Front title",
                "doc_url": "https://outlet.test/front",
                "doc_published_date": "2026-11-30",
            },
        },
        2000,
    )
    assert (page.title, page.url, page.published_date) == (
        "Front title",
        "https://outlet.test/front",
        "2026-11-30",
    )
    # No Space id: the text's hash is the dedupe key.
    assert page.chunk_id.startswith("sha1:")


# --- no repeats within one answer ----------------------------------------------


def test_a_fragment_shown_once_is_not_shown_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus, asked = _corpus([_doc(n) for n in range(1, 7)])
    fake = _Fake([_calls("first"), _calls("second"), _answer()])
    tool = SearchTool(web_take=5, corpus=corpus, corpus_take=5)
    _a, usage = _chat(fake, monkeypatch, search_tool=tool)

    assert asked == ["first", "second"]
    first, second = usage["web_search_queries"]
    assert [p.get("chunk_id") for p in first["results"][:5]] == [
        f"chunk-{n}" for n in range(1, 6)
    ]
    # The second search finds the same six: only the sixth is new.
    corpus_second = [p for p in second["results"] if p["origin"] == "corpus"]
    assert [p["chunk_id"] for p in corpus_second] == ["chunk-6"]
    assert [b["numResults"] for b in fake.exa_bodies] == [5, 5]
    assert second["retrieval"]["shown"] == ["chunk-6"]


# --- the prompt-mode fallback ----------------------------------------------------


def test_a_model_without_tools_gets_the_merge_in_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus, asked = _corpus([_doc(1), _doc(2)])
    fake = _Fake([_answer()])
    tool = SearchTool(web_take=3, corpus=corpus, corpus_take=5)
    _a, usage = _chat(fake, monkeypatch, search_tool=tool, model=NO_TOOLS)

    assert asked == ["What port does the rig use?"]
    assert usage["web_search_via"] == "prompt"
    user = fake.llm_bodies[0]["messages"][-1]["content"]
    assert user.startswith("What port does the rig use?\n\nA web search was conducted")
    assert user.index("[1] Archive title 1") < user.index("[3] Web title 1")
    assert "corpus" not in user
    assert [b["numResults"] for b in fake.exa_bodies] == [3]


# --- failures --------------------------------------------------------------------


def test_a_failed_endpoint_search_fails_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_query: str) -> CorpusFound:
        raise CorpusSearchError("the endpoint search failed: HTTP 500")

    fake = _Fake([_calls("rig port"), _answer()])
    tool = SearchTool(web_take=5, corpus=broken, corpus_take=5)
    with pytest.raises(CorpusSearchError):
        _chat(fake, monkeypatch, search_tool=tool)
    assert len(fake.llm_bodies) == 1  # no retry, no plugin


def test_a_failed_exa_does_not_fall_back_to_the_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_calls("rig port"), _answer()], exa_status=400)
    with pytest.raises(exa.ExaError):
        _chat(fake, monkeypatch, search_tool=SearchTool(web_take=5))
    assert all("plugins" not in body for body in fake.llm_bodies)


def test_the_tool_needs_the_exa_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "post", _Fake([_answer()]))
    with pytest.raises(LLMFatalError, match="engine exa"):
        chat(
            "s",
            "q",
            model=TOOLS,
            settings=_settings(),
            web_search=True,
            web_search_engine="plugin",
            search_tool=SearchTool(web_take=5),
            role=cost.SUBJECTS,
        )


# --- the retrieval over every search --------------------------------------------


def test_the_best_rank_over_the_searches_is_recorded() -> None:
    pair = FakePair(doc_id="doc-3", file_name="article-3.md")
    first_docs = [_doc(1), _doc(2), _doc(4), _doc(5), _doc(6), _doc(3)]
    second_docs = [_doc(7), _doc(3)]
    usage = {
        "web_search_queries": [
            {"query": "web only", "results": []},
            {
                "query": "first",
                "results": [
                    fragment_page(d, 2000).as_dict() | {"origin": "corpus"}
                    for d in first_docs[:5]
                ],
                "retrieval": search_record(first_docs, pair),
            },
            {
                "query": "second",
                "results": [
                    fragment_page(d, 2000).as_dict() | {"origin": "corpus"}
                    for d in second_docs
                ],
                "retrieval": search_record(second_docs, pair),
            },
        ]
    }
    out = tool_retrieval(usage)
    assert out["retrieval_hit"] is True
    assert out["retrieval_rank"] == 2
    assert out[SEARCH_INDEX_KEY] == 3
    assert out[SHOWN_KEY] is True
    assert [d["chunk_id"] for d in out["retrieved"]] == ["chunk-7", "chunk-3"]
    assert out["retrieved"][1]["content"] == "archive text 3"
    assert len(out[TOOL_FRAGMENTS]) == 7


def test_found_but_never_shown_is_a_hit_not_shown() -> None:
    pair = FakePair(doc_id="doc-6", file_name="article-6.md")
    docs = [_doc(n) for n in range(1, 7)]
    usage = {
        "web_search_queries": [
            {
                "query": "q",
                "results": [
                    fragment_page(d, 2000).as_dict() | {"origin": "corpus"}
                    for d in docs[:5]
                ],
                "retrieval": search_record(docs, pair),
            }
        ]
    }
    out = tool_retrieval(usage)
    assert (out["retrieval_hit"], out["retrieval_rank"], out[SHOWN_KEY]) == (
        True,
        6,
        False,
    )
    assert out["retrieved"][5]["content"] == ""


def test_no_endpoint_search_is_not_checked() -> None:
    out = tool_retrieval({"web_search_queries": [{"query": "q", "results": []}]})
    assert out["retrieval_hit"] is None and out["retrieval_rank"] is None
    assert SHOWN_KEY not in out


# --- through aask_once -------------------------------------------------------------


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    mode: ContextMode,
    llm: list[Any],
    documents: list[dict[str, Any]],
    *,
    cache: RunCache | None = None,
    endpoint_fails: bool = False,
) -> tuple[Any, _Fake, list[str]]:
    node: list[str] = []

    def endpoint(_space: SpaceConfig, query: str, **_kwargs: Any) -> Any:
        node.append(query)
        if endpoint_fails:
            return {"answer": "ERROR: HTTP 500", "documents": [], "failed": True}
        return {"answer": "", "documents": documents, "failed": False}

    fake = _Fake(llm)
    monkeypatch.setattr(httpx, "post", fake)
    monkeypatch.setattr("syft_benchmark.runs.parallel.ask_endpoint", endpoint)
    conf = _settings()
    shared = cache or RunCache()

    async def go() -> Any:
        pool = Pool(conf)
        try:
            return await aask_once(
                FakePair(doc_id="doc-2", file_name="article-2.md"),  # type: ignore[arg-type]
                mode,
                space=SpaceConfig(key="docs", url="http://node.local", endpoint="kb"),
                settings=conf,
                subject=Provider(
                    role="subject", url=OPENROUTER, api_key="sk", model=TOOLS
                ),
                source=ContextSource.SEARCH_TOOL,
                pool=pool,
                cache=shared,
            )
        finally:
            pool.close()

    return asyncio.run(go()), fake, node


def test_both_arms_send_the_same_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = RunCache()
    docs = [_doc(1), _doc(2)]
    a, fake_a, node_a = _ask(
        monkeypatch,
        ContextMode.CLOSED_BOOK,
        [_calls("rig port"), _answer()],
        docs,
        cache=cache,
    )
    c, fake_c, node_c = _ask(
        monkeypatch,
        ContextMode.MODEL_WITH_CONTEXT,
        [_calls("rig port"), _answer()],
        docs,
        cache=cache,
    )
    # One instruction, the question alone, in both arms: not reused across them.
    assert a.system == c.system == SEARCH_TOOL_SYSTEM
    assert a.user == c.user == "What port does the rig use?"
    for fake in (fake_a, fake_c):
        first = fake.llm_bodies[0]["messages"]
        assert first == [
            {"role": "system", "content": SEARCH_TOOL_SYSTEM},
            {"role": "user", "content": "What port does the rig use?"},
        ]
    assert not c.usage.get("reused")
    assert node_a == [] and node_c == ["rig port"]
    assert a.context_source is c.context_source is ContextSource.SEARCH_TOOL

    # Arm A: no retrieval. Arm C: the source chunk at rank 2, shown.
    assert a.retrieval["retrieval_hit"] is None
    assert c.retrieval["retrieval_rank"] == 2
    assert c.retrieval[SHOWN_KEY] is True
    assert c.retrieval[SEARCH_INDEX_KEY] == 1


def test_a_failed_endpoint_search_is_an_endpoint_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, _fake, _node = _ask(
        monkeypatch,
        ContextMode.MODEL_WITH_CONTEXT,
        [_calls("rig port"), _answer()],
        [],
        endpoint_fails=True,
    )
    assert c.endpoint_failed and c.call_failed
    assert c.answer.startswith("ERROR:")
    assert c.retrieval["retrieval_hit"] is None


def test_endpoint_searches_are_cached_by_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    node: list[str] = []

    def endpoint(_space: SpaceConfig, query: str, **kwargs: Any) -> Any:
        node.append(query)
        assert kwargs["max_tokens"] == 1  # the retrieval alone
        failed = query == "broken"
        return {"answer": "ERROR: x", "documents": [], "failed": failed}

    monkeypatch.setattr("syft_benchmark.runs.parallel.ask_endpoint", endpoint)
    conf = _settings()
    space = SpaceConfig(key="docs", url="http://node.local", endpoint="kb")
    cache = RunCache()
    pool = Pool(conf)
    try:
        for query in ("rig port", "rig port", "other words", "broken", "broken"):
            cache.searched(space, query, pool=pool, settings=conf)
    finally:
        pool.close()
    # A failed search is not kept; the others are asked once per launch.
    assert node == ["rig port", "other words", "broken", "broken"]
    assert cache.savings.endpoint_reused == 1


# --- the stored record in reports ----------------------------------------------------


def test_reports_keep_the_origin_and_fragments_without_a_url() -> None:
    stored = [
        {
            "query": "rig port",
            "results": [
                {"url": "", "title": "Archive", "text": "a", "origin": "corpus"},
                {"url": "https://site1.test/a", "title": "Web", "origin": "web"},
                {"url": "", "title": "Dropped"},
            ],
        }
    ]
    shaped = queries_of(stored)
    assert [p.get("origin") for p in shaped[0]["results"]] == ["corpus", "web"]
    assert queries_text(stored).splitlines() == [
        "? rig port",
        "  [corpus] Archive",
        "    a",
        "  [web] https://site1.test/a Web",
    ]


def _corpus_search() -> list[dict[str, Any]]:
    """One stored search of arm C's tool: two archive excerpts (the first of
    the question's document), one web page, and the endpoint's record."""
    return [
        {
            "query": "rig port",
            "results": [
                {
                    "url": "",
                    "title": "Own",
                    "text": "a",
                    "origin": "corpus",
                    "chunk_id": "c1",
                },
                {
                    "url": "",
                    "title": "Other",
                    "text": "b",
                    "origin": "corpus",
                    "chunk_id": "c2",
                },
                {"url": "https://site1.test/a", "title": "Web", "origin": "web"},
            ],
            "retrieval": {
                "retrieval_hit": True,
                "retrieval_rank": 1,
                "found": [
                    {"chunk_id": "c1", "file_name": "2026/own.md", "source": True},
                    {"chunk_id": "c2", "file_name": "2026/other.md", "source": False},
                ],
            },
        }
    ]


def test_an_archive_excerpt_of_the_question_s_document_is_the_article() -> None:
    (search,) = queries_view(_corpus_search(), "https://site1.test/story")
    own, other, web = search["results"]
    # By the record's source flag: the chunk belongs to the question's document.
    assert (own["is_article"], own["file_name"]) == (True, "2026/own.md")
    assert (other["is_article"], other["file_name"]) == (False, "2026/other.md")
    assert web["is_article"] is False
    assert "file_name" not in web
    # Found, even with the article's address unknown.
    assert finds_article(_corpus_search(), "") is True
    assert "  [corpus] [article] Own" in queries_text(_corpus_search())


def test_an_old_search_without_a_record_gets_no_marks() -> None:
    stored = _corpus_search()
    del stored[0]["retrieval"]
    (search,) = queries_view(stored, "https://site1.test/a")
    assert [p["is_article"] for p in search["results"]] == [False, False, True]
    assert all("file_name" not in p for p in search["results"])


# --- blockers -------------------------------------------------------------------------


@pytest.mark.parametrize("mode", list(ContextMode))
def test_the_tool_needs_the_exa_engine_in_either_arm(mode: ContextMode) -> None:
    conf = _settings(web_search_engine=WebSearchEngine.PLUGIN)
    assert blocker_code(mode, "raw", ContextSource.SEARCH_TOOL, conf) == (
        SEARCH_TOOL_NEEDS_EXA
    )
    assert "exa" in arm_blocker(mode, "raw", ContextSource.SEARCH_TOOL, conf)


@pytest.mark.parametrize(
    "toggles",
    [
        {"web_search_closed_book": False},
        {"web_search_with_context": False},
    ],
)
def test_the_tool_needs_web_search_in_both_arms(toggles: dict[str, bool]) -> None:
    conf = _settings(**toggles)
    for mode in ContextMode:
        assert blocker_code(mode, "both", ContextSource.SEARCH_TOOL, conf) == (
            SEARCH_TOOL_NEEDS_WEB_SEARCH
        )


def test_a_summary_endpoint_blocks_arm_c_only() -> None:
    conf = _settings()
    source = ContextSource.SEARCH_TOOL
    assert blocker_code(ContextMode.MODEL_WITH_CONTEXT, "summary", source, conf) == (
        SEARCH_TOOL_NEEDS_FRAGMENTS
    )
    assert blocker_code(ContextMode.CLOSED_BOOK, "summary", source, conf) == ""
    assert blocker_code(ContextMode.MODEL_WITH_CONTEXT, "raw", source, conf) == ""
    assert blocker_code(ContextMode.MODEL_WITH_CONTEXT, "", source, conf) == ""


def test_arm_a_records_the_search_tool_source() -> None:
    conf = _settings()
    assert arm_source(ContextMode.CLOSED_BOOK, None, conf) is ContextSource.SEARCH_TOOL
    plain = _settings(context_source=ContextSource.ENDPOINT_FRAGMENTS)
    assert arm_source(ContextMode.CLOSED_BOOK, None, plain) is ContextSource.NONE
    assert (
        arm_source(ContextMode.MODEL_WITH_CONTEXT, None, plain)
        is ContextSource.ENDPOINT_FRAGMENTS
    )


# --- the other modes are unchanged ---------------------------------------------


def test_the_other_prompts_are_unchanged() -> None:
    assert CLOSED_BOOK_SYSTEM == (
        "Answer the question from your own knowledge.\n\n"
        "If the question assumes something that isn't true, say so and give the "
        "correct fact instead of answering as asked.\n\n"
        "Otherwise, if you are not sure, respond with ONLY: I don't know\n\n"
        'Do not guess. An honest "I don\'t know" is better than a confident '
        "answer that might be wrong.\n"
    )
    assert _WITH_CONTEXT_SYSTEM == (
        "Answer the question using the material provided below the question.\n\n"
        "If the question assumes something the material contradicts, say so and "
        "state what the material says.\n\n"
        "Otherwise, if the material does not contain the answer, respond with "
        "ONLY: I don't know\n\n"
        'Do not guess and do not fill gaps from your own knowledge. An honest "I '
        "don't know\" is better than a confident answer that might be wrong. "
        "Material that looks related but does not state the answer is not an "
        "answer.\n"
    )
    assert with_context_prompt("Q?", "M") == (
        "Question:\nQ?\n\nMaterial:\nM\n\nAnswer the question."
    )


def test_the_search_tool_prompt_shares_the_arms_form() -> None:
    for line in (
        "If the question assumes something that isn't true",
        "respond with ONLY: I don't know",
        'Do not guess. An honest "I don\'t know"',
    ):
        assert line in SEARCH_TOOL_SYSTEM and line in CLOSED_BOOK_SYSTEM
    assert "web_search" in SEARCH_TOOL_SYSTEM


def test_a_stored_target_with_the_retired_result_limit_still_reads() -> None:
    instrument = Instrument.model_validate(
        {"context_source": "search_tool", "search_tool_max_results": 10}
    )
    assert instrument.overrides() == {"context_source": "search_tool"}
    assert "search_tool_max_results" not in _settings().measurement_params()


def test_exa_alone_keeps_its_own_result_count(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("rig port"), _answer()])
    _a, usage = _chat(fake, monkeypatch, settings=_settings(web_search_max_results=4))
    assert [b["numResults"] for b in fake.exa_bodies] == [4]
    page = usage["web_search_queries"][0]["results"][0]
    assert set(page) == {"url", "title", "published_date", "text"}
    (text,) = fake.tool_texts()
    assert text.startswith("[1] Web title 1\nURL: https://site1.test/a\n")


def test_search_tool_depth_grows_with_the_searches_allowed() -> None:
    """Twice context_docs per search allowed, at most 30; other sources keep
    retrieval_top_k."""

    def depth(**kw: Any) -> int:
        return Settings(context_source=ContextSource.SEARCH_TOOL, **kw).chunks_asked()

    assert depth(context_docs=4, web_search_max_calls=1) == 8
    assert depth(context_docs=4, web_search_max_calls=3) == 24
    assert depth(context_docs=5, web_search_max_calls=3) == 30
    assert depth(context_docs=5, web_search_max_calls=10) == 30
    assert depth(context_docs=5, web_search_max_calls=0) == 10
    tool = Settings(
        context_source=ContextSource.SEARCH_TOOL,
        context_docs=4,
        retrieval_top_k=7,
        web_search_max_calls=3,
    )
    assert tool.measurement_params()["retrieval_top_k"] == 24
    fragments = Settings(
        context_source=ContextSource.ENDPOINT_FRAGMENTS,
        context_docs=4,
        retrieval_top_k=7,
    )
    assert fragments.chunks_asked() == 7
