"""Web search through the Exa API, run by the benchmark itself (engine "exa").

No database and no network: the provider and Exa are one fake ``httpx.post``
that routes by address and keeps every request body.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest

from syft_benchmark.config import (
    ExaContent,
    ExternalCallBlocked,
    Settings,
    WebSearchEngine,
)
from syft_benchmark.llm import Provider, catalog, chat, cost, exa
from syft_benchmark.llm.catalog import Catalog, ModelEntry
from syft_benchmark.llm.errors import LLMError, LLMFatalError
from syft_benchmark.llm.web_search import (
    SEARCH_KEYS,
    exa_cost_of,
    search_engine_of,
    search_queries_of,
    search_trail,
)

from fakes import OPENROUTER

TOOLS = "openai/gpt-5"
NO_TOOLS = "gryphe/mythomax"
EXA_URL = "https://api.exa.ai/search"
# An OpenAI-compatible provider that is not OpenRouter.
OTHER = "https://llm.example.com/v1"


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


def _settings(**overrides: Any) -> Settings:
    body: dict[str, Any] = {
        "ollama_url": OPENROUTER,
        "llm_api_key": "sk-or-test",
        "allow_external_models": True,
        "external_hosts": ["openrouter.ai", "api.exa.ai", "llm.example.com"],
        "web_search_engine": WebSearchEngine.EXA,
        "exa_api_key": "exa-test",
        "web_search_max_results": 2,
        "exa_max_characters": 300,
        "exa_highlights_max_characters": 400,
    }
    body.update(overrides)
    return Settings(**body)


def _page(
    n: int, text: str = "page text", highlights: list[str] | None = None
) -> dict[str, Any]:
    """One Exa result; its highlights default to its text."""
    return {
        "url": f"https://site{n}.test/a",
        "title": f"Title {n}",
        "publishedDate": "2026-12-01T00:00:00.000Z",
        "text": text,
        "highlights": [text] if highlights is None else highlights,
    }


def _exa_reply(*pages: dict[str, Any], price: float | None = 0.005) -> dict[str, Any]:
    reply: dict[str, Any] = {"requestId": "r", "results": list(pages)}
    if price is not None:
        reply["costDollars"] = {"total": price}
    return reply


def _calls(*queries: str) -> dict[str, Any]:
    """An assistant turn that calls web_search once per query."""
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


def _answer(text: str = "Paris") -> dict[str, Any]:
    return {
        "choices": [
            {"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
        "usage": {"cost": 0.02},
    }


def _cited_answer(text: str = "Paris") -> dict[str, Any]:
    """An answer from OpenRouter's search: it cites what the search found."""
    reply = _answer(text)
    reply["choices"][0]["message"]["annotations"] = [
        {
            "type": "url_citation",
            "url_citation": {"url": "https://or.test/a", "title": "A"},
        }
    ]
    return reply


class _Fake:
    """The provider and Exa: scripted replies per host, every body kept.

    A reply is a dict (HTTP 200) or a (status, body) pair.
    """

    def __init__(self, llm: list[Any], search: list[Any] | None = None) -> None:
        self.llm = list(llm)
        self.search = list(search or [])
        self.llm_bodies: list[dict[str, Any]] = []
        self.exa_bodies: list[dict[str, Any]] = []
        self.exa_headers: list[dict[str, str]] = []
        self.llm_urls: list[str] = []

    @staticmethod
    def _respond(url: str, reply: Any) -> httpx.Response:
        status, payload = reply if isinstance(reply, tuple) else (200, reply)
        return httpx.Response(status, json=payload, request=httpx.Request("POST", url))

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        body = json.loads(json.dumps(kwargs["json"]))
        if url.startswith("https://api.exa.ai"):
            self.exa_bodies.append(body)
            self.exa_headers.append(dict(kwargs.get("headers") or {}))
            reply = self.search.pop(0) if self.search else _exa_reply(_page(9))
            return self._respond(url, reply)
        self.llm_urls.append(url)
        self.llm_bodies.append(body)
        return self._respond(url, self.llm.pop(0))


def _chat(fake: _Fake, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> Any:
    monkeypatch.setattr(httpx, "post", fake)
    kwargs.setdefault("model", TOOLS)
    kwargs.setdefault("settings", _settings())
    kwargs.setdefault("role", cost.SUBJECTS)
    return chat("s", "Who won?", web_search=True, **kwargs)


# --- the tool loop ---------------------------------------------------------


def test_two_searches_then_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake(
        [_calls("first"), _calls("second"), _answer()],
        [_exa_reply(_page(1), _page(2)), _exa_reply(_page(2), _page(3))],
    )
    answer, usage = _chat(fake, monkeypatch, settings=_settings(web_search_max_calls=3))

    assert answer == "Paris"
    first, second, third = fake.llm_bodies
    assert first["tools"] == [exa.FUNCTION_TOOL]
    assert first["tool_choice"] == "required"
    assert "tool_choice" not in second  # auto after the first search
    # The searches went back as tool messages, numbered, with dates and text.
    tool = third["messages"][-1]
    assert tool["role"] == "tool" and tool["tool_call_id"] == "c0-second"
    assert (
        "[1] Title 2" in tool["content"]
        and "URL: https://site3.test/a" in tool["content"]
    )
    assert "Published: 2026-12-01" in tool["content"]
    assert [b["query"] for b in fake.exa_bodies] == ["first", "second"]

    assert usage["web_search"] == "exa"
    assert usage["web_search_via"] == "function"
    assert usage["web_search_forced"] == "required"
    assert usage["web_search_requests"] == 2
    assert usage["web_search_max_calls"] == 3
    assert usage["web_search_over_cap"] is False
    assert [q["query"] for q in usage["web_search_queries"]] == ["first", "second"]
    assert usage["web_search_queries"][0]["results"][0] == {
        "url": "https://site1.test/a",
        "title": "Title 1",
        "published_date": "2026-12-01T00:00:00.000Z",
        "text": "page text",
    }
    # Deduplicated over both searches.
    assert [c["url"] for c in usage["citations"]] == [
        "https://site1.test/a",
        "https://site2.test/a",
        "https://site3.test/a",
    ]
    assert "web_search_retry" not in usage
    assert usage["latency_s"] >= 0


def test_the_exa_request_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("q"), _answer()])
    conf = _settings(web_search_excluded_domains=["ladiaria.com.uy"])
    _answer_text, usage = _chat(fake, monkeypatch, settings=conf)

    (body,) = fake.exa_bodies
    # Highlights by default, selected for the model's own query.
    assert body == {
        "query": "q",
        "type": "auto",
        "numResults": 2,
        "contents": {"highlights": {"query": "q", "maxCharacters": 400}},
        "excludeDomains": ["ladiaria.com.uy"],
    }
    assert fake.exa_headers[0]["x-api-key"] == "exa-test"
    assert usage["web_search_exclusion"] is True


def test_the_page_head_is_still_selectable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("q"), _answer()], [_exa_reply(_page(1, text="x" * 500))])
    conf = _settings(exa_content="text")
    _a, usage = _chat(fake, monkeypatch, settings=conf)

    assert fake.exa_bodies[0]["contents"] == {"text": {"maxCharacters": 300}}
    # The highlights in the reply are not used: the page head is what was asked.
    assert usage["web_search_queries"][0]["results"][0]["text"] == "x" * 300


def test_search_defaults() -> None:
    conf = Settings()
    assert conf.exa_content is ExaContent.HIGHLIGHTS
    assert conf.exa_highlights_max_characters == 4000
    assert conf.exa_max_characters == 2000
    assert conf.web_search_max_calls == 3
    with pytest.raises(ValueError):
        Settings(exa_highlights_max_characters=100)
    with pytest.raises(ValueError):
        Settings(exa_content="summary")


def test_highlights_are_joined_and_kept_as_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page(1, text="head", highlights=["First passage.", "", "Second\x00 one."])
    fake = _Fake([_calls("q"), _answer()], [_exa_reply(page)])
    _a, usage = _chat(fake, monkeypatch, settings=_settings(web_search_max_calls=1))

    stored = usage["web_search_queries"][0]["results"][0]["text"]
    assert stored == "First passage. [...] Second one."
    # What is kept is exactly what the model read.
    tool = next(m for m in fake.llm_bodies[1]["messages"] if m["role"] == "tool")
    assert tool["content"].splitlines()[-1] == stored


def test_highlights_are_cut_to_their_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _page(1, highlights=["a" * 300, "b" * 300])
    fake = _Fake([_calls("q"), _answer()], [_exa_reply(page)])
    _a, usage = _chat(fake, monkeypatch)

    text = usage["web_search_queries"][0]["results"][0]["text"]
    assert len(text) == 400
    assert text.startswith("a" * 300 + exa.HIGHLIGHTS_JOIN)


def test_a_page_without_highlights_is_shown_by_title_and_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bare = _page(1, text="unrequested text", highlights=[])
    del bare["text"]
    missing = _page(2)
    del missing["highlights"]
    fake = _Fake([_calls("q"), _answer()], [_exa_reply(bare, missing)])
    _a, usage = _chat(fake, monkeypatch, settings=_settings(web_search_max_calls=1))

    results = usage["web_search_queries"][0]["results"]
    assert [r["text"] for r in results] == ["", ""]
    assert [r["url"] for r in results] == [
        "https://site1.test/a",
        "https://site2.test/a",
    ]
    tool = next(m for m in fake.llm_bodies[1]["messages"] if m["role"] == "tool")
    assert tool["content"] == (
        "[1] Title 1\nURL: https://site1.test/a\nPublished: 2026-12-01T00:00:00.000Z"
        "\n\n"
        "[2] Title 2\nURL: https://site2.test/a\nPublished: 2026-12-01T00:00:00.000Z"
    )


def test_exclusions_are_not_sent_for_a_role_without_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_calls("q"), _answer()])
    conf = _settings(web_search_excluded_domains=["ladiaria.com.uy"])
    _a, usage = _chat(fake, monkeypatch, settings=conf, role=cost.JUDGES)

    assert "excludeDomains" not in fake.exa_bodies[0]
    assert "web_search_exclusion" not in usage
    # The judges have no cap of their own: the safety cap, not recorded.
    assert "web_search_max_calls" not in usage


def test_the_cap_reached_forces_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("one"), _answer()])
    _a, usage = _chat(fake, monkeypatch, settings=_settings(web_search_max_calls=1))

    assert fake.llm_bodies[1]["tool_choice"] == "none"
    # "none" alone leaves a model that wants to search with an empty turn:
    # it is also told to answer, after the results.
    sent = fake.llm_bodies[1]["messages"]
    assert sent[-1] == {"role": "user", "content": exa.LIMIT_REACHED}
    assert sent[-2]["role"] == "tool"
    first = [m.get("content") for m in fake.llm_bodies[0]["messages"]]
    assert exa.LIMIT_REACHED not in first
    assert usage["web_search_requests"] == 1
    assert usage["web_search_over_cap"] is False


def test_calls_past_the_cap_are_not_searched(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two calls in one turn with a cap of one; then the model ignores "none".
    fake = _Fake([_calls("a", "b"), _calls("c"), _answer()])
    _a, usage = _chat(fake, monkeypatch, settings=_settings(web_search_max_calls=1))

    assert [b["query"] for b in fake.exa_bodies] == ["a"]
    tools = [m for m in fake.llm_bodies[1]["messages"] if m["role"] == "tool"]
    assert "limit" in tools[1]["content"]
    assert usage["web_search_requests"] == 1


def test_the_web_check_uses_its_own_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("a"), _calls("b"), _answer()])
    conf = _settings(web_search_max_calls=1, web_check_max_calls=2)
    _a, usage = _chat(fake, monkeypatch, settings=conf, role=cost.WEB_CHECK)

    assert usage["web_search_requests"] == 2
    assert usage["web_search_max_calls"] == 2
    assert fake.llm_bodies[2]["tool_choice"] == "none"


def test_the_caller_messages_are_not_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("q"), _answer()])
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "Who won?"},
        {"role": "assistant", "content": "I do not know."},
        {"role": "user", "content": "Are you sure?"},
    ]
    before = json.loads(json.dumps(messages))
    # Under the cap, so the second request adds only the call and its result.
    conf = _settings(web_search_max_calls=2)
    _a, _u = _chat(fake, monkeypatch, settings=conf, messages=messages)

    assert messages == before
    assert len(fake.llm_bodies[1]["messages"]) == len(messages) + 2


# --- step-downs ------------------------------------------------------------


def test_refused_forcing_steps_down_to_an_unforced_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = (
        400,
        {"error": {"code": 400, "message": "tool_choice required is not supported"}},
    )
    fake = _Fake([refusal, _calls("q"), _answer()])
    _a, usage = _chat(fake, monkeypatch)

    assert fake.llm_bodies[0]["tool_choice"] == "required"
    assert "tool_choice" not in fake.llm_bodies[1]
    assert fake.llm_bodies[1]["tools"] == [exa.FUNCTION_TOOL]
    assert usage["web_search_via"] == "function"
    assert usage["web_search_forced"] is False
    assert usage["web_search_requests"] == 1

    # Remembered: the next call starts unforced.
    fake2 = _Fake([_calls("q"), _answer()])
    _chat(fake2, monkeypatch)
    assert "tool_choice" not in fake2.llm_bodies[0]


def test_refused_tools_step_down_to_the_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    refusal = (400, {"error": {"message": "this model does not support tools"}})
    fake = _Fake([refusal, refusal, _answer()], [_exa_reply(_page(1))])
    _a, usage = _chat(fake, monkeypatch)

    last = fake.llm_bodies[2]
    assert "tools" not in last and "tool_choice" not in last
    assert "A web search was conducted" in last["messages"][-1]["content"]
    assert last["messages"][-1]["content"].startswith("Who won?")
    assert fake.exa_bodies[0]["query"] == "Who won?"
    assert usage["web_search_via"] == "prompt"
    assert usage["web_search_forced"] is False
    assert usage["web_search_requests"] == 1


def test_a_model_without_tools_gets_the_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_answer()], [_exa_reply(_page(1), price=0.007)])
    _a, usage = _chat(fake, monkeypatch, model=NO_TOOLS)

    (body,) = fake.llm_bodies
    assert "tools" not in body and "plugins" not in body
    user = body["messages"][-1]["content"]
    assert "[1] Title 1" in user and "URL: https://site1.test/a" in user
    assert usage["web_search_via"] == "prompt"
    assert usage["web_search_requests"] == 1
    assert usage["citations"] == [{"url": "https://site1.test/a", "title": "Title 1"}]


def test_the_prompt_searches_for_the_given_query_not_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arm C: the message carries endpoint material, which must not go to Exa.
    fake = _Fake([_answer()], [_exa_reply(_page(1))])
    _a, usage = _chat(
        fake, monkeypatch, model=NO_TOOLS, web_search_query="  Who won the race?  "
    )

    assert fake.exa_bodies[0]["query"] == "Who won the race?"
    assert usage["web_search_queries"][0]["query"] == "Who won the race?"


def test_an_answer_without_search_is_not_retried_with_the_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The provider ignored tool_choice "required" and answered without search.
    fake = _Fake([_answer()])
    _a, usage = _chat(fake, monkeypatch)

    assert len(fake.llm_bodies) == 1
    assert "plugins" not in fake.llm_bodies[0]
    assert usage["web_search_requests"] == 0
    trail = search_trail(usage)
    assert trail["web_search_unused"] is True
    assert trail["web_search_unused_reason"]


# --- cost ------------------------------------------------------------------


def test_exa_cost_is_summed_and_charged_to_the_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake(
        [_calls("a"), _calls("b"), _answer()],
        [_exa_reply(_page(1), price=0.005), _exa_reply(_page(2), price=0.007)],
    )
    with cost.cost_meter() as meter:
        _a, usage = _chat(fake, monkeypatch, settings=_settings(web_search_max_calls=2))

    assert usage["exa_cost_usd"] == pytest.approx(0.012)
    # Three LLM turns (0.01 + 0.01 + 0.02) and the two searches.
    assert usage["cost_usd"] == pytest.approx(0.052)
    assert meter.total_usd == pytest.approx(0.052)
    assert meter.by_role[cost.SUBJECTS] == pytest.approx(0.052)
    assert meter.exa_usd == pytest.approx(0.012)
    assert meter.exa_by_role[cost.SUBJECTS] == pytest.approx(0.012)


def test_acting_as_moves_exa_spend_too(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("a"), _answer()], [_exa_reply(_page(1), price=0.004)])
    with cost.cost_meter() as meter, cost.acting_as(cost.WEB_CHECK):
        _chat(fake, monkeypatch)

    assert meter.exa_by_role[cost.WEB_CHECK] == pytest.approx(0.004)
    assert meter.exa_by_role[cost.SUBJECTS] == 0


def test_unpriced_exa_search(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("a"), _answer()], [_exa_reply(_page(1), price=None)])
    with cost.cost_meter() as meter:
        _a, usage = _chat(fake, monkeypatch)

    assert usage["exa_cost_usd"] is None
    assert usage["cost_usd"] == pytest.approx(0.03)
    assert meter.exa_usd == 0


# --- failures --------------------------------------------------------------


def _searched_with_the_plugin(body: dict[str, Any]) -> bool:
    """The request asks OpenRouter's Exa (server tool or plugin), not our function."""
    tools = body.get("tools") or []
    plugins = body.get("plugins") or []
    return any(t.get("type") == "openrouter:web_search" for t in tools) or any(
        p.get("engine") == "exa" for p in plugins
    )


def test_no_exa_credit_falls_back_to_the_openrouter_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake(
        [_calls("a"), _cited_answer(), _cited_answer()],
        [(402, {"error": "Insufficient credits"})],
    )
    with cost.cost_meter() as meter:
        answer, usage = _chat(fake, monkeypatch)

    assert answer == "Paris"
    first, second = fake.llm_bodies
    assert first["tools"] == [exa.FUNCTION_TOOL]
    # The same call again from the caller's messages, with OpenRouter's Exa.
    assert _searched_with_the_plugin(second)
    assert [m["role"] for m in second["messages"]] == ["system", "user"]
    assert usage["web_search"] == "plugin"
    assert usage["web_search_fallback"].startswith("exa_refused")
    assert "web_search_queries" not in usage
    assert meter.exa_usd == 0

    # The refusal is remembered: the next call does not try Exa at all.
    _a, usage = _chat(fake, monkeypatch)
    assert len(fake.exa_bodies) == 1
    assert _searched_with_the_plugin(fake.llm_bodies[2])
    assert usage["web_search_fallback"].startswith("exa_refused")


def test_exa_is_tried_again_after_the_refusal_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exa.mark_refused("exa_refused: earlier")
    monkeypatch.setattr(exa, "_refused_until", 0.0)
    fake = _Fake([_calls("a"), _answer()], [_exa_reply(_page(1))])
    _a, usage = _chat(fake, monkeypatch)

    assert usage["web_search"] == "exa"
    assert "web_search_fallback" not in usage


def test_a_refused_exa_key_is_fatal_without_the_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Not OpenRouter: there is no plugin to fall back on.
    fake = _Fake([_calls("a"), _answer()], [(401, {"error": "Invalid API key"})])
    with pytest.raises(LLMFatalError, match="Exa key refused"):
        _chat(fake, monkeypatch, settings=_settings(ollama_url=OTHER))
    assert len(fake.llm_bodies) == 1


def test_a_missing_exa_key_goes_to_the_plugin_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_cited_answer()])
    _a, usage = _chat(fake, monkeypatch, settings=_settings(exa_api_key=""))

    assert fake.exa_bodies == []
    assert _searched_with_the_plugin(fake.llm_bodies[0])
    assert "Exa API key" in usage["web_search_fallback"]


def test_a_missing_exa_key_fails_before_any_call_without_the_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_answer()])
    with pytest.raises(LLMFatalError, match="Exa API key"):
        _chat(fake, monkeypatch, settings=_settings(exa_api_key="", ollama_url=OTHER))
    assert fake.llm_bodies == []


def test_a_busy_exa_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake(
        [_calls("a"), _answer()],
        [(500, {"error": "boom"}), (429, {"error": "slow"}), _exa_reply(_page(1))],
    )
    _a, usage = _chat(fake, monkeypatch)

    assert len(fake.exa_bodies) == 3
    assert usage["web_search_requests"] == 1


def test_a_failing_exa_falls_back_for_this_call_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake(
        [_calls("a"), _cited_answer(), _calls("b"), _answer()],
        [(500, {"error": "boom"})] * (exa.RETRIES + 1) + [_exa_reply(_page(1))],
    )
    _a, usage = _chat(fake, monkeypatch)
    assert usage["web_search"] == "plugin"
    assert usage["web_search_fallback"].startswith("exa_failed")
    assert _searched_with_the_plugin(fake.llm_bodies[1])

    # Not remembered: the next call searches with Exa again.
    _a, usage = _chat(fake, monkeypatch)
    assert usage["web_search"] == "exa"
    assert usage["web_search_requests"] == 1


def test_a_failing_exa_fails_the_call_not_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_calls("a"), _answer()], [(500, {"error": "boom"})] * 10)
    with pytest.raises(LLMError, match="Exa search failed") as caught:
        _chat(fake, monkeypatch, settings=_settings(ollama_url=OTHER))
    assert not isinstance(caught.value, LLMFatalError)
    assert len(fake.exa_bodies) == exa.RETRIES + 1
    # The model was not asked again over a search failure.
    assert len(fake.llm_bodies) == 1


def test_nul_is_stripped_from_exa_text(monkeypatch: pytest.MonkeyPatch) -> None:
    page = {"url": "https://a.test/x", "title": "T\x00itle", "text": "te\x00xt"}
    fake = _Fake([_calls("a"), _answer()], [_exa_reply(page)])
    _a, usage = _chat(fake, monkeypatch)

    assert "\x00" not in json.dumps(usage)
    assert "\\u0000" not in json.dumps(usage)
    assert usage["citations"] == [{"url": "https://a.test/x", "title": "Title"}]


# --- providers and the perimeter ------------------------------------------


def test_a_provider_other_than_openrouter_searches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_calls("q"), _answer()])
    provider = Provider(role="subject", url=OTHER, api_key="k", model=TOOLS)
    _a, usage = _chat(fake, monkeypatch, provider=provider)

    assert fake.llm_urls[0] == "https://llm.example.com/v1/chat/completions"
    assert usage["web_search"] == "exa"
    assert usage["web_search_requests"] == 1


def test_a_local_model_searches_through_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_answer()])
    conf = _settings(ollama_url="http://localhost:11434", llm_api_key="")
    _a, usage = _chat(fake, monkeypatch, settings=conf, model=NO_TOOLS)

    assert usage["web_search_via"] == "prompt"
    assert usage["web_search_requests"] == 1


def test_exa_outside_the_allow_list_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake([_answer()])
    conf = _settings(external_hosts=["openrouter.ai"])
    with pytest.raises(ExternalCallBlocked):
        _chat(fake, monkeypatch, settings=conf)
    assert fake.llm_bodies == [] and fake.exa_bodies == []


# --- reading the answer back -----------------------------------------------


def test_the_audit_reads_the_exa_engine_back(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake([_calls("q"), _answer()], [_exa_reply(_page(1), price=0.003)])
    _a, usage = _chat(fake, monkeypatch)
    trail = search_trail(usage)
    audit = {"call": trail}

    assert "web_search_queries" in SEARCH_KEYS
    assert trail["web_search_queries"][0]["query"] == "q"
    assert search_engine_of(audit) == "exa_api"
    assert search_engine_of({"call": {"web_search": "plugin"}}) == "exa"
    assert search_queries_of(audit) == usage["web_search_queries"]
    assert exa_cost_of(audit) == pytest.approx(0.003)
    assert trail["web_search_unused"] is False


def test_the_key_is_a_secret_read_from_either_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from syft_benchmark.config import SECRET_FIELDS, stored_fields

    assert "exa_api_key" in SECRET_FIELDS
    assert "exa_api_key" not in stored_fields()
    monkeypatch.delenv("BENCH_EXA_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "plain")
    assert Settings().exa_api_key == "plain"
    assert Settings().exa_available()
    monkeypatch.setenv("BENCH_EXA_API_KEY", "prefixed")
    assert Settings().exa_api_key == "prefixed"
    assert "exa_api_key" not in Settings().measurement_params()
    params = _settings().measurement_params()
    assert params["exa_content"] == "highlights"
    assert params["exa_highlights_max_characters"] == 400
    assert "exa_max_characters" not in params
    # The page head keeps the key it always had.
    params = _settings(exa_content="text").measurement_params()
    assert params["exa_max_characters"] == 300
    assert "exa_content" not in params
    assert "exa_highlights_max_characters" not in params
