"""Web search per role, the evidence it leaves, and the monte_carlo skip.

No database and no model: the request body, the resolution of a role's toggle,
the cache key and the pass plan are all decided by code that can be called
directly.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from syft_benchmark.config import (
    ContextMode,
    ContextSource,
    EvalBlock,
    JobPhase,
    Settings,
    SpaceConfig,
    Verdict,
    WebSearchEngine,
)
from syft_benchmark.llm import Provider, catalog, chat, client, errors, web_search
from syft_benchmark.llm.catalog import Catalog, ModelEntry
from syft_benchmark.llm.errors import LLMFatalError
from syft_benchmark.llm.roles import web_search_for
from syft_benchmark.llm.web_search import (
    citations_of,
    search_requests,
    search_unused,
    unused_reason,
    web_plugin,
    web_search_tool,
)
from syft_benchmark.report import run_questions
from syft_benchmark.runs.execute import Asked, audit_record
from syft_benchmark.runs.judge import Grade
from syft_benchmark.runs.parallel import Pool, RunCache
from syft_benchmark.scheduler import measure

from fakes import OPENROUTER

NATIVE = "openai/gpt-5"
PLUGIN_ONLY = "meta-llama/llama-4"
NO_TOOLS = "gryphe/mythomax"  # takes no tool calling
COLD = "openai/o9"  # takes no temperature
LOCAL = "gemma3-4b-gpu"
TOOL = "openrouter:web_search"
NAMED = {"type": TOOL}
# An answer that shows its search: one cited page.
SEARCHED = {
    "content": "Paris",
    "annotations": [
        {
            "type": "url_citation",
            "url_citation": {"url": "https://a.test/", "title": "A"},
        }
    ],
}


def _catalog() -> Catalog:
    return Catalog(
        models={
            NATIVE: ModelEntry(
                id=NATIVE,
                name=NATIVE,
                supports=["temperature", "tools"],
                web_search="native",
            ),
            PLUGIN_ONLY: ModelEntry(
                id=PLUGIN_ONLY,
                name=PLUGIN_ONLY,
                supports=["temperature", "tools"],
                web_search="plugin",
            ),
            NO_TOOLS: ModelEntry(
                id=NO_TOOLS,
                name=NO_TOOLS,
                supports=["temperature"],
                web_search="native",
            ),
            COLD: ModelEntry(id=COLD, name=COLD, supports=[], web_search="plugin"),
            LOCAL: ModelEntry(id=LOCAL, name=LOCAL, local=True, web_search="none"),
        }
    )


@pytest.fixture(autouse=True)
def known_models(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped = _catalog()
    monkeypatch.setattr(catalog, "load", lambda settings=None: shipped)


def _external(**overrides: Any) -> Settings:
    body: dict[str, Any] = {
        "ollama_url": OPENROUTER,
        "llm_api_key": "sk-or-test",
        "allow_external_models": True,
        "external_hosts": ["openrouter.ai"],
        # Most tests here walk the native search paths, which "auto" takes for
        # a model the catalogue lists with native search.
        "web_search_engine": WebSearchEngine.AUTO,
    }
    body.update(overrides)
    return Settings(**body)


class _Recorder:
    """Replies with one answer and keeps every request body."""

    def __init__(self, message: dict[str, Any] | None = None) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.message = message or dict(SEARCHED)

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.bodies.append(dict(kwargs["json"]))
        payload = {"choices": [{"message": self.message, "finish_reason": "stop"}]}
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))


# --- the request body ------------------------------------------------------


def test_the_plugin_shape_per_engine() -> None:
    assert web_plugin("native", 5) == {"id": "web", "engine": "native"}
    assert web_plugin("plugin", 7) == {"id": "web", "engine": "exa", "max_results": 7}


def test_the_tool_shape_per_engine() -> None:
    assert web_search_tool("native", 5) == {
        "type": TOOL,
        "parameters": {"engine": "native"},
    }
    assert web_search_tool("plugin", 7) == {
        "type": TOOL,
        "parameters": {"engine": "exa", "max_results": 7},
    }


@pytest.mark.parametrize(
    ("engine", "model", "parameters", "used"),
    [
        ("native", NATIVE, {"engine": "native"}, "native"),
        ("plugin", NATIVE, {"engine": "exa", "max_results": 5}, "plugin"),
        ("auto", NATIVE, {"engine": "native"}, "native"),
        ("auto", PLUGIN_ONLY, {"engine": "exa", "max_results": 5}, "plugin"),
        # Newer than the catalogue: the tool, and plain Exa.
        ("auto", "vendor/new-model", {"engine": "exa", "max_results": 5}, "plugin"),
    ],
)
def test_the_body_carries_the_forced_tool_for_the_engine(
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    model: str,
    parameters: dict[str, Any],
    used: str,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)

    _answer, usage = chat(
        "s",
        "u",
        model=model,
        settings=_external(),
        web_search=True,
        web_search_engine=engine,
    )

    body = provider.bodies[0]
    assert body["tools"] == [{"type": TOOL, "parameters": parameters}]
    assert body["tool_choice"] == "required"
    assert "plugins" not in body
    assert usage["web_search"] == used
    assert usage["web_search_via"] == "tool"
    assert usage["web_search_forced"] == "required"


@pytest.mark.parametrize(
    ("engine", "plugin", "used"),
    [
        ("auto", {"id": "web", "engine": "native"}, "native"),
        ("plugin", {"id": "web", "engine": "exa", "max_results": 5}, "plugin"),
    ],
)
def test_a_model_without_tool_calling_gets_the_plugin(
    monkeypatch: pytest.MonkeyPatch, engine: str, plugin: dict[str, Any], used: str
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)

    _answer, usage = chat(
        "s",
        "u",
        model=NO_TOOLS,
        settings=_external(),
        web_search=True,
        web_search_engine=engine,
    )

    body = provider.bodies[0]
    assert body["plugins"] == [plugin]
    assert "tools" not in body and "tool_choice" not in body
    assert usage["web_search"] == used
    assert usage["web_search_via"] == "plugin"
    assert usage["web_search_forced"] is False


class _Refuser:
    """Refuses the first ``refusals`` requests with one error, then answers."""

    def __init__(self, refusals: int, message: str, status: int = 200) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.refusals = refusals
        self.message = message
        self.status = status

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.bodies.append(dict(kwargs["json"]))
        request = httpx.Request("POST", url)
        if len(self.bodies) <= self.refusals:
            error = {"error": {"code": 400, "message": self.message}}
            return httpx.Response(self.status, json=error, request=request)
        message = dict(SEARCHED)
        payload = {"choices": [{"message": message, "finish_reason": "stop"}]}
        return httpx.Response(200, json=payload, request=request)


def _search(model: str = NATIVE) -> tuple[str, dict[str, Any]]:
    return chat("s", "u", model=model, settings=_external(), web_search=True)


def test_a_refused_forcing_steps_down_once_and_is_remembered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = 'Server tool "openrouter:web_search" failed: invalid request (400)'
    provider = _Refuser(1, refusal)
    monkeypatch.setattr(httpx, "post", provider)

    _answer, first = _search()
    _answer, second = _search()

    required, named, again = provider.bodies
    assert required["tool_choice"] == "required"
    assert named["tool_choice"] == NAMED and named["tools"][0]["type"] == TOOL
    # Remembered: the next call does not pay for the refused step again.
    assert again["tool_choice"] == NAMED
    assert first["web_search_forced"] == second["web_search_forced"] == "named"
    assert first["web_search_via"] == second["web_search_via"] == "tool"


def test_both_forcings_refused_step_down_to_the_plugin_not_an_unforced_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The refusal a named search got on openai/gpt-4.1-nano.
    refusal = "Tool 'web_search_preview' is not supported with gpt-4.1-nano"
    provider = _Refuser(2, refusal)
    monkeypatch.setattr(httpx, "post", provider)

    _answer, usage = _search()

    assert [b.get("tool_choice") for b in provider.bodies] == ["required", NAMED, None]
    assert "tools" not in provider.bodies[2]
    assert provider.bodies[2]["plugins"] == [{"id": "web", "engine": "native"}]
    assert usage["web_search_forced"] is False
    assert usage["web_search_via"] == "plugin"


def test_a_model_refusing_tools_steps_down_to_the_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Refuser(2, "No endpoints found that support tool use", status=404)
    monkeypatch.setattr(httpx, "post", provider)

    _answer, usage = _search()

    assert [("tools" in b, "plugins" in b) for b in provider.bodies] == [
        (True, False),
        (True, False),
        (False, True),
    ]
    assert usage["web_search_via"] == "plugin"
    assert usage["web_search"] == "native"


def test_a_refusal_unrelated_to_search_is_not_stepped_around(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Refuser(3, "Insufficient credits", status=402)
    monkeypatch.setattr(httpx, "post", provider)

    with pytest.raises(LLMFatalError):
        _search()

    assert len(provider.bodies) == 1


def test_the_plugin_has_nothing_to_step_down_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Refuser(3, "web plugin: tool failure", status=400)
    monkeypatch.setattr(httpx, "post", provider)

    with pytest.raises(LLMFatalError):
        _search(NO_TOOLS)

    assert len(provider.bodies) == 1


# The body anthropic/claude-sonnet-5.5 returned for tool_choice "required".
_WRAPPED_REFUSAL = {
    "error": {
        "message": "Model call failed: invalid request (400)",
        "code": 400,
        "metadata": {
            "provider_name": None,
            "previous_errors": [
                {
                    "code": 400,
                    "message": "Provider returned error",
                    "provider_name": "Claude Platform on AWS",
                    "raw": (
                        '{"type":"error","error":{"type":"invalid_request_error",'
                        '"message":"tool_choice: type \\"tool\\" and \\"any\\" are '
                        'not supported for this model."},'
                        '"request_id":"req_0123456789abcdefghijklmn"}'
                    ),
                }
            ],
        },
    }
}
_PROVIDER_SAYS = 'tool_choice: type "tool" and "any" are not supported for this model.'


class _Wrapped:
    """Refuses every forced tool_choice with the wrapped body, answers otherwise."""

    def __init__(self, status: int = 400) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.status = status

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.bodies.append(dict(kwargs["json"]))
        request = httpx.Request("POST", url)
        if "tool_choice" in kwargs["json"]:
            return httpx.Response(self.status, json=_WRAPPED_REFUSAL, request=request)
        message = dict(SEARCHED)
        payload = {"choices": [{"message": message, "finish_reason": "stop"}]}
        return httpx.Response(200, json=payload, request=request)


@pytest.mark.parametrize("status", [400, 200])
def test_a_wrapped_provider_refusal_steps_down(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    provider = _Wrapped(status)
    monkeypatch.setattr(httpx, "post", provider)

    answer, usage = _search()

    assert answer == "Paris"
    assert [b.get("tool_choice") for b in provider.bodies] == ["required", NAMED, None]
    assert usage["web_search_via"] == "plugin"
    assert usage["web_search_forced"] is False


# The body qwen/qwen3.7-plus (Alibaba via OpenRouter) returned for a forced
# tool_choice: no cause named anywhere.
_BARE_REFUSAL = {
    "error": {
        "message": "Model call failed: invalid request (400)",
        "code": 400,
        "metadata": {
            "provider_name": None,
            "previous_errors": [
                {"code": 400, "message": "Model call failed: invalid request (400)"}
            ],
        },
    }
}


class _Bare:
    """Refuses every forced tool_choice with a bare 400, answers otherwise."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.bodies.append(dict(kwargs["json"]))
        request = httpx.Request("POST", url)
        if "tool_choice" in kwargs["json"]:
            return httpx.Response(400, json=_BARE_REFUSAL, request=request)
        message = dict(SEARCHED)
        payload = {"choices": [{"message": message, "finish_reason": "stop"}]}
        return httpx.Response(200, json=payload, request=request)


def test_a_bare_400_on_a_forced_tool_steps_down_to_the_exa_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Bare()
    monkeypatch.setattr(httpx, "post", provider)

    answer, first = _search(PLUGIN_ONLY)
    _answer, second = _search(PLUGIN_ONLY)

    assert answer == "Paris"
    assert [b.get("tool_choice") for b in provider.bodies] == [
        "required",
        NAMED,
        None,
        None,
    ]
    # Remembered: the next call goes straight to the plugin.
    exa = [{"id": "web", "engine": "exa", "max_results": 5}]
    assert provider.bodies[2]["plugins"] == provider.bodies[3]["plugins"] == exa
    assert "tools" not in provider.bodies[3]
    for usage in (first, second):
        assert usage["web_search_via"] == "plugin"
        assert usage["web_search_forced"] is False
        assert usage["web_search"] == "plugin"
        assert "web_search_retry" not in usage


def test_a_bare_400_on_the_plugin_is_not_stepped_around(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Refuser(3, "Model call failed: invalid request (400)", status=400)
    monkeypatch.setattr(httpx, "post", provider)
    # Already stepped down to the plugin: the private map is the only way in.
    web_search._STEPPED_DOWN[(NATIVE, "native")] = 2

    with pytest.raises(LLMFatalError):
        _search()

    assert len(provider.bodies) == 1


def test_a_wrong_model_id_is_not_stepped_around(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Refuser(3, "x/y is not a valid model ID", status=400)
    monkeypatch.setattr(httpx, "post", provider)

    with pytest.raises(LLMFatalError):
        _search()

    assert len(provider.bodies) == 1


def test_a_refusal_names_the_providers_own_message() -> None:
    detail = errors.error_detail(_WRAPPED_REFUSAL, "{}")

    assert detail == (
        "Model call failed: invalid request (400) | "
        f"Claude Platform on AWS: {_PROVIDER_SAYS}"
    )


def _replying(status: int, **reply: Any) -> Any:
    def post(url: str, **_kwargs: Any) -> httpx.Response:
        return httpx.Response(status, request=httpx.Request("POST", url), **reply)

    return post


def test_a_refusal_with_http_200_reads_the_nested_raw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = '{"error":{"message":"prompt is too long: 9000 tokens > 8192 maximum"}}'
    error = {
        "code": 400,
        "message": "Provider returned error",
        "metadata": {"provider_name": "Some Host", "raw": raw},
    }
    monkeypatch.setattr(httpx, "post", _replying(200, json={"error": error}))

    with pytest.raises(LLMFatalError) as caught:
        chat("s", "u", model=NATIVE, settings=_external())

    assert str(caught.value) == (
        f"{NATIVE}: Provider returned error | "
        "prompt is too long: 9000 tokens > 8192 maximum"
    )


def test_a_refusal_that_is_not_json_keeps_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(httpx, "post", _replying(400, text="x" * 2000))

    with pytest.raises(LLMFatalError) as caught:
        chat("s", "u", model=NATIVE, settings=_external())

    detail = str(caught.value).removeprefix(f"{NATIVE} -> 400: ")
    assert detail == "x" * (errors.DETAIL_CAP - 3) + "..."


def test_max_results_comes_from_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)
    conf = _external(web_search_max_results=9)

    chat(
        "s",
        "u",
        model=NATIVE,
        settings=conf,
        web_search=True,
        web_search_engine="plugin",
    )

    found = [b["tools"][0]["parameters"]["max_results"] for b in provider.bodies]
    assert found == [9]


def test_the_tested_models_and_the_web_check_each_have_their_search_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)
    conf = _external(web_search_max_calls=4, web_check_max_calls=2)

    for role in ("subjects", "web_check", "judge"):
        chat("s", "u", model=NATIVE, settings=conf, web_search=True, role=role)

    tested, web_check, free = provider.bodies
    assert tested["max_tool_calls"] == 4
    assert tested["tools"][0]["parameters"] == {"engine": "native", "max_uses": 4}
    assert web_check["max_tool_calls"] == 2
    assert web_check["tools"][0]["parameters"] == {"engine": "native", "max_uses": 2}
    assert "max_tool_calls" not in free
    assert free["tools"][0]["parameters"] == {"engine": "native"}


def test_three_searches_per_answer_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)

    chat("s", "u", model=NATIVE, settings=_external(), web_search=True, role="subjects")

    assert provider.bodies[0]["max_tool_calls"] == 3


def test_no_search_cap_at_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)
    conf = _external(web_search_max_calls=0)

    _answer, usage = chat(
        "s", "u", model=NATIVE, settings=conf, web_search=True, role="subjects"
    )

    assert "max_tool_calls" not in provider.bodies[0]
    assert "web_search_over_cap" not in usage


def _searching(requests: int) -> Any:
    """A provider that reports ``requests`` searches for the answer."""

    def reply(url: str, **kwargs: Any) -> httpx.Response:
        payload = {
            "choices": [{"message": dict(SEARCHED), "finish_reason": "stop"}],
            "usage": {"server_tool_use": {"web_search_requests": requests}},
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    return reply


@pytest.mark.parametrize(("requests", "over"), [(0, False), (1, False), (3, True)])
def test_an_answer_past_the_search_cap_is_flagged(
    monkeypatch: pytest.MonkeyPatch, requests: int, over: bool
) -> None:
    monkeypatch.setattr(httpx, "post", _searching(requests))

    conf = _external(web_search_max_calls=1)
    _answer, usage = chat(
        "s", "u", model=NATIVE, settings=conf, web_search=True, role="subjects"
    )

    assert usage["web_search_requests"] == requests
    assert usage["web_search_max_calls"] == 1
    assert usage["web_search_over_cap"] is over


def test_the_web_check_is_flagged_past_its_own_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(httpx, "post", _searching(30))
    conf = _external(web_search_max_calls=0, web_check_max_calls=3)

    _answer, usage = chat(
        "s", "u", model=NATIVE, settings=conf, web_search=True, role="web_check"
    )

    assert usage["web_search_max_calls"] == 3
    assert usage["web_search_over_cap"] is True


def test_no_search_no_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Recorder({"content": "Paris"})
    monkeypatch.setattr(httpx, "post", provider)

    _answer, usage = chat("s", "u", model=NATIVE, settings=_external())

    body = provider.bodies[0]
    assert "plugins" not in body and "tools" not in body and "tool_choice" not in body
    assert usage["web_search"] is False
    assert usage["citations"] == []
    assert "web_search_via" not in usage


def test_a_local_model_never_gets_a_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)
    conf = Settings(ollama_url="http://localhost:11434")  # type: ignore[call-arg]

    _answer, usage = chat("s", "u", model=LOCAL, settings=conf, web_search=True)

    assert "plugins" not in provider.bodies[0]
    assert "tools" not in provider.bodies[0]
    assert usage["web_search"] is False


# --- the client, called with a provider ------------------------------------


def _seat(url: str) -> Provider:
    return Provider(role="subject", url=url, api_key="sk-test", model=NATIVE)


def test_the_client_adds_the_openrouter_web_search_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)

    _, usage = client.chat(
        "s", "q", provider=_seat(OPENROUTER), settings=_external(), web_search=True
    )

    body = provider.bodies[0]
    assert [tool["type"] for tool in body["tools"]] == [TOOL]
    assert "plugins" not in body
    assert usage["web_search"] in ("native", "plugin")
    assert usage["web_search_via"] == "tool"


def test_the_client_asks_without_web_search_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)

    client.chat("s", "q", provider=_seat(OPENROUTER), settings=_external())

    assert "plugins" not in provider.bodies[0]
    assert "tools" not in provider.bodies[0]


def test_the_client_asks_a_local_model_without_web_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)

    _, usage = client.chat(
        "s",
        "q",
        provider=_seat("http://ollama:11434/v1"),
        settings=Settings(),
        web_search=True,
    )

    assert "plugins" not in provider.bodies[0]
    assert usage["web_search"] is False


# --- citations -------------------------------------------------------------


def test_citations_are_read_from_url_citation_annotations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cited = {"url": "https://a.example/x", "title": "A", "content": "..."}
    message = {
        "content": "Paris",
        "annotations": [
            {"type": "url_citation", "url_citation": cited},
            {"type": "url_citation", "url_citation": dict(cited)},  # repeated
            {"type": "url_citation", "url_citation": {"url": "https://b.example"}},
            {"type": "file", "file": {"name": "x"}},
            {"type": "url_citation", "url_citation": {"title": "no url"}},
        ],
    }
    monkeypatch.setattr(httpx, "post", _Recorder(message))

    _answer, usage = chat("s", "u", model=NATIVE, settings=_external(), web_search=True)

    assert usage["citations"] == [
        {"url": "https://a.example/x", "title": "A"},
        {"url": "https://b.example", "title": ""},
    ]


def test_no_annotations_no_citations() -> None:
    assert citations_of({"content": "x"}) == []
    assert citations_of({"annotations": None}) == []


def test_the_search_count_comes_from_the_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def counted(url: str, **kwargs: Any) -> httpx.Response:
        payload = {
            "choices": [{"message": {"content": "Paris"}, "finish_reason": "stop"}],
            "usage": {"server_tool_use_details": {"web_search_requests": 2}},
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", counted)

    _answer, usage = _search()

    assert usage["web_search_requests"] == 2
    # The guide's spelling of the same count.
    assert search_requests({"server_tool_use": {"web_search_requests": 1}}) == 1
    assert search_requests({}) is None


def test_executed_server_tool_calls_stand_in_for_a_missing_search_count() -> None:
    executed = {"server_tool_use_details": {"tool_calls_executed": 3}}
    assert search_requests(executed) == 3
    # The search count wins where both are there.
    both = {
        "server_tool_use_details": {"web_search_requests": 1, "tool_calls_executed": 2}
    }
    assert search_requests(both) == 1
    # Zero executed calls says nothing: the plugin searches without one.
    assert (
        search_requests({"server_tool_use_details": {"tool_calls_executed": 0}}) is None
    )


def test_unused_search_means_no_search_and_no_citation() -> None:
    cited = [{"url": "https://a.example", "title": "A"}]
    silent = {"web_search": "native", "citations": []}

    assert search_unused(silent) is True
    assert search_unused({**silent, "web_search_requests": 0}) is True
    assert search_unused({**silent, "web_search_requests": 1}) is False
    assert search_unused({"web_search": "plugin", "citations": cited}) is False
    assert search_unused({"web_search": False, "citations": []}) is False


# --- the role's toggle -----------------------------------------------------


def test_defaults_search_in_both_arms_with_exa() -> None:
    conf = Settings()

    assert conf.web_search_engine is WebSearchEngine.PLUGIN
    assert conf.web_search_max_calls == 3
    # Both arms search, with the same engine: they differ by the data alone.
    assert web_search_for(conf, "closed_book", NATIVE) == (True, "plugin")
    assert web_search_for(conf, "with_context", NATIVE) == (True, "plugin")
    assert web_search_for(conf, "generator", NATIVE) == (False, "")
    assert web_search_for(conf, "judge", NATIVE) == (False, "")
    # The web check always searches.
    assert web_search_for(conf, "filter", PLUGIN_ONLY) == (True, "plugin")


def test_each_role_follows_its_toggle() -> None:
    conf = _external(
        web_search_closed_book=False,
        web_search_with_context=True,
        web_search_generator=True,
        web_search_judge=True,
    )

    assert web_search_for(conf, "closed_book", NATIVE) == (False, "")
    assert web_search_for(conf, "with_context", NATIVE) == (True, "native")
    assert web_search_for(conf, "generator", PLUGIN_ONLY) == (True, "plugin")
    assert web_search_for(conf, "judge", NATIVE) == (True, "native")


def test_the_engine_setting_against_the_capability() -> None:
    plugin = _external(web_search_engine=WebSearchEngine.PLUGIN)
    native = _external(web_search_engine=WebSearchEngine.NATIVE)

    assert web_search_for(plugin, "closed_book", NATIVE) == (True, "plugin")
    # Native asked of a model without it: the plugin, so it still searches.
    assert web_search_for(native, "closed_book", PLUGIN_ONLY) == (True, "plugin")
    assert web_search_for(native, "closed_book", NATIVE) == (True, "native")
    # A local model has no search at all.
    assert web_search_for(native, "closed_book", LOCAL) == (False, "")


def test_an_unknown_role_is_an_error() -> None:
    with pytest.raises(KeyError):
        web_search_for(_external(), "endpoint", NATIVE)


# --- the cache key ---------------------------------------------------------


def test_search_and_its_engine_are_part_of_the_cache_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[bool, str]] = []

    def fake_chat(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        calls.append((kwargs["web_search"], kwargs["web_search_engine"]))
        return "Paris", {}

    monkeypatch.setattr("syft_benchmark.runs.parallel.chat", fake_chat)
    conf = _external()
    subject = Provider(role="subject", url=OPENROUTER, api_key="k", model=NATIVE)
    cache = RunCache(enabled=True)

    async def go() -> list[dict[str, Any]]:
        pool = Pool(conf)
        try:
            out = []
            for searching, engine in [
                (False, "auto"),
                (True, "native"),
                (True, "plugin"),
                (True, "native"),
                (False, "native"),
            ]:
                _answer, usage = await cache.answer(
                    subject,
                    "s",
                    "q",
                    pool=pool,
                    settings=conf,
                    web_search=searching,
                    web_search_engine=engine,
                )
                out.append(usage)
            return out
        finally:
            pool.close()

    usages = asyncio.run(go())

    assert calls == [(False, "auto"), (True, "native"), (True, "plugin")]
    # The repeats were served from the cache: same search, and search off.
    assert usages[3].get("reused") is True
    assert usages[4].get("reused") is True


def test_the_search_mechanism_is_part_of_the_cache_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    mechanisms = iter(["tool", "plugin", "plugin"])

    def fake_chat(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        calls.append(kwargs["web_search_engine"])
        return "Paris", {}

    monkeypatch.setattr("syft_benchmark.runs.parallel.chat", fake_chat)
    monkeypatch.setattr(
        "syft_benchmark.runs.parallel.search_mechanism",
        lambda model, conf: next(mechanisms),
    )
    conf = _external()
    subject = Provider(role="subject", url=OPENROUTER, api_key="k", model=NATIVE)
    cache = RunCache(enabled=True)

    async def go() -> list[dict[str, Any]]:
        pool = Pool(conf)
        try:
            out = []
            for _ in range(3):
                _answer, usage = await cache.answer(
                    subject,
                    "s",
                    "q",
                    pool=pool,
                    settings=conf,
                    web_search=True,
                    web_search_engine="native",
                )
                out.append(usage)
            return out
        finally:
            pool.close()

    usages = asyncio.run(go())

    assert calls == ["native", "native"]
    assert usages[2].get("reused") is True


# --- the audit -------------------------------------------------------------


def _asked(usage: dict[str, Any]) -> Asked:
    return Asked(
        answer="Paris",
        latency=1.0,
        system="s",
        user="q",
        retrieval={},
        context_source=ContextSource.NONE,
        usage=usage,
    )


def test_the_audit_keeps_citations_and_flags_unused_search() -> None:
    conf = _external()
    grade = Grade(Verdict.CORRECT, "ok")
    cited = [{"url": "https://a.example", "title": "A"}]

    used = audit_record(
        _asked({"web_search": "native", "citations": cited}), grade, conf
    )
    unused = audit_record(
        _asked({"web_search": "plugin", "citations": []}), grade, conf
    )
    off = audit_record(_asked({"web_search": False, "citations": []}), grade, conf)
    searched = audit_record(
        _asked(
            {
                "web_search": "native",
                "web_search_via": "tool",
                "web_search_forced": "required",
                "web_search_requests": 1,
                "citations": [],
            }
        ),
        grade,
        conf,
    )

    assert used["citations"] == cited
    assert used["web_search_unused"] is False
    assert used["call"]["web_search"] == "native"
    assert unused["citations"] == []
    assert unused["web_search_unused"] is True
    assert unused["web_search_unused_reason"]
    assert "web_search_unused_reason" not in used
    assert "citations" not in off and "web_search_unused" not in off
    # It searched and cited nothing: the search was used.
    assert searched["web_search_unused"] is False
    assert searched["call"]["web_search_via"] == "tool"
    assert searched["call"]["web_search_forced"] == "required"
    assert searched["call"]["web_search_requests"] == 1


def test_the_question_detail_passes_the_evidence_on() -> None:
    cited = [{"url": "https://a.example", "title": "A"}]
    result = SimpleNamespace(
        id="r1",
        judge_model="judge",
        answer="Paris",
        verdict="correct",
        reasoning="ok",
        retrieval_hit=None,
        retrieval_rank=None,
        extra={},
        audit={"citations": cited, "web_search_unused": False},
    )
    silent = SimpleNamespace(
        **{**vars(result), "id": "r2", "audit": {"web_search_unused": True}}
    )
    run = SimpleNamespace(
        context_mode=ContextMode.CLOSED_BOOK.value,
        block=EvalBlock.DIRECT.value,
        params={},
    )

    alone = run_questions._arm([(result, run)], "alone", ["judge"])  # type: ignore[list-item]
    flagged = run_questions._arm([(silent, run)], "alone", ["judge"])  # type: ignore[list-item]

    assert alone is not None and flagged is not None
    assert alone["citations"] == cited
    assert alone["web_search_unused"] is False
    assert flagged["citations"] == []
    assert flagged["web_search_unused"] is True
    assert alone["web_search_unused_reason"] is None
    assert flagged["web_search_unused_reason"] == unused_reason({}, "Paris")


# --- an answer that shows no search ----------------------------------------

# How moonshotai/kimi-k2.6 answered a forced search on some hosts: the call as
# text, never run.
_LEAKED = (
    "<|tool_calls_section_begin|><|tool_call_begin|>functions.openrouter_web_search:0"
    '<|tool_call_argument_begin|>{"query": "x"}<|tool_call_end|>'
)


class _Answers:
    """Hands out one message per request, in order; an int is an error status."""

    def __init__(self, *replies: dict[str, Any] | int) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.replies = list(replies)

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.bodies.append(dict(kwargs["json"]))
        request = httpx.Request("POST", url)
        reply = self.replies[len(self.bodies) - 1]
        if isinstance(reply, int):
            error = {"error": {"code": reply, "message": "Provider returned error"}}
            return httpx.Response(reply, json=error, request=request)
        payload = {"choices": [{"message": reply, "finish_reason": "stop"}]}
        return httpx.Response(200, json=payload, request=request)


EXA_PLUGIN = [{"id": "web", "engine": "exa", "max_results": 5}]


@pytest.mark.parametrize(
    ("first", "why"),
    [({"content": "I don't know"}, "unused"), ({"content": _LEAKED}, "leaked")],
)
def test_an_answer_showing_no_search_is_asked_again_with_the_exa_plugin(
    monkeypatch: pytest.MonkeyPatch, first: dict[str, Any], why: str
) -> None:
    provider = _Answers(first, dict(SEARCHED))
    monkeypatch.setattr(httpx, "post", provider)

    answer, usage = _search()

    assert answer == "Paris"
    assert provider.bodies[0]["tool_choice"] == "required"
    assert provider.bodies[1]["plugins"] == EXA_PLUGIN
    assert "tools" not in provider.bodies[1]
    assert usage["web_search"] == "plugin"
    assert usage["web_search_via"] == "plugin"
    assert usage["web_search_retry"] == why
    assert usage["attempts"] == 2
    assert not search_unused(usage)


def test_the_exa_retry_is_asked_once(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Answers({"content": "A"}, {"content": "B"})
    monkeypatch.setattr(httpx, "post", provider)

    answer, usage = _search()

    assert answer == "B"
    assert len(provider.bodies) == 2
    assert usage["web_search_retry"] == "unused"
    assert search_unused(usage)
    assert unused_reason(usage, answer) == (
        "The web search ran but found no source the answer could cite."
    )


def test_a_failed_exa_retry_keeps_the_first_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Answers({"content": "I don't know"}, 400)
    monkeypatch.setattr(httpx, "post", provider)

    answer, usage = _search()

    assert answer == "I don't know"
    assert usage["web_search_via"] == "tool"
    assert usage["web_search_forced"] == "required"
    assert usage["web_search_retry"] == "unused"
    assert search_unused(usage)


def test_an_exa_plugin_answer_is_not_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Answers({"content": "A"}, dict(SEARCHED))
    monkeypatch.setattr(httpx, "post", provider)

    answer, usage = _search(COLD)  # no tools, Exa

    assert answer == "A"
    assert len(provider.bodies) == 1
    assert "web_search_retry" not in usage


def test_a_native_plugin_answer_showing_no_search_falls_back_to_exa(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Answers({"content": "A"}, dict(SEARCHED))
    monkeypatch.setattr(httpx, "post", provider)

    _answer, usage = _search(NO_TOOLS)  # no tools, native search

    assert provider.bodies[0]["plugins"] == [{"id": "web", "engine": "native"}]
    assert provider.bodies[1]["plugins"] == EXA_PLUGIN
    assert usage["web_search"] == "plugin"


def test_a_reported_search_is_not_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reply(url: str, **kwargs: Any) -> httpx.Response:
        payload = {
            "choices": [{"message": {"content": "A"}, "finish_reason": "stop"}],
            "usage": {"server_tool_use": {"web_search_requests": 2}},
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", reply)

    _answer, usage = _search()

    assert usage["web_search_requests"] == 2
    assert "web_search_retry" not in usage


@pytest.mark.parametrize(
    ("call", "answer", "says"),
    [
        ({"web_search_via": "tool", "web_search_forced": "required"}, _LEAKED, "text"),
        ({"web_search_via": "tool", "web_search_forced": False}, "A", "not forced"),
        ({"web_search_via": "plugin", "web_search": "plugin"}, "A", "found no source"),
        ({"web_search_via": "plugin", "web_search": "native"}, "A", "own search"),
        ({"web_search_via": "tool", "web_search_forced": "required"}, "A", "reported"),
    ],
)
def test_an_unused_search_has_a_one_sentence_reason(
    call: dict[str, Any], answer: str, says: str
) -> None:
    reason = unused_reason(call, answer)
    assert says in reason
    assert reason.endswith(".") and reason.count(".") == 1


# --- the monte_carlo skip --------------------------------------------------

SPACE = SpaceConfig(key="pytest-space", url="http://localhost:0", endpoint="kb")


class _Watcher:
    def __init__(self) -> None:
        self.planned_passes = 0
        self.started: list[tuple[str, str, str]] = []

    def planned(self, passes: int) -> None:
        self.planned_passes = passes

    def plan(self, plan: dict[str, Any]) -> None: ...

    def phase(self, phase: JobPhase, message: str = "") -> None: ...

    def pass_started(self, index: int, arm: str, block: str, model: str) -> None:
        self.started.append((arm, block, model))

    def pass_done(self, index: int, label: str) -> None: ...

    def watcher(self, label: str) -> Any:
        return None

    def stop_requested(self) -> bool:
        return False


def _providers(*models: str) -> list[Provider]:
    return [
        Provider(role="subject", url=OPENROUTER, api_key="k", model=m) for m in models
    ]


def test_a_model_without_temperature_gets_no_monte_carlo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "syft_benchmark.scheduler.subject_providers",
        lambda conf: _providers(NATIVE, COLD),
    )
    monkeypatch.setattr(
        "syft_benchmark.scheduler.judge_providers", lambda conf: _providers(LOCAL)
    )
    monkeypatch.setattr("syft_benchmark.scheduler.check_perimeter", lambda conf: None)

    async def fake_run_pass(space: Any, mode: Any, **kwargs: Any) -> list[Any]:
        asked.append((mode.value, kwargs["block"].value, kwargs["subject"].model))
        return []

    monkeypatch.setattr("syft_benchmark.scheduler.arun_pass", fake_run_pass)
    conf = Settings(
        arms=[ContextMode.CLOSED_BOOK, ContextMode.MODEL_WITH_CONTEXT],
        blocks=[EvalBlock.DIRECT, EvalBlock.MONTE_CARLO],
        generate_in_cycle=False,
    )
    watcher = _Watcher()

    done = measure(SPACE, conf, observer=watcher)

    assert (ContextMode.CLOSED_BOOK.value, "monte_carlo", COLD) not in asked
    assert sum(1 for _arm, block, _m in asked if block == "monte_carlo") == 2
    assert len(asked) == 6
    # The plan counts only the passes that run, so the bar ends at its total.
    assert watcher.planned_passes == len(watcher.started) == done.passes == 6
    assert done.failures == []
    assert done.notes == [f"{COLD}: no temperature, Monte Carlo skipped"]


# --- the settings ----------------------------------------------------------


def test_the_form_describes_the_web_search_fields() -> None:
    from syft_benchmark.control.formfields import describe
    from syft_benchmark.control.schemas import Instrument

    fields = {f["name"]: f for f in describe(Instrument)}

    assert fields["web_search_engine"]["choices"] == [
        "auto",
        "native",
        "plugin",
        "exa",
    ]
    assert fields["web_search_engine"]["group"] == "arms"
    assert fields["web_search_closed_book"]["type"] == "boolean"
    assert fields["web_search_generator"]["group"] == "dataset"
    assert fields["web_search_judge"]["group"] == "judging"
    assert (
        fields["web_search_max_results"]["minimum"],
        fields["web_search_max_results"]["maximum"],
    ) == (1, 20)
    assert fields["filter_judge_model"]["catalog"] == "models"
    assert fields["filter_judge_model"]["group"] == "filter"


def test_an_instrument_layer_sets_the_web_search_fields() -> None:
    from syft_benchmark.control.compose import merge
    from syft_benchmark.control.schemas import Instrument

    layer = Instrument(
        web_search_engine=WebSearchEngine.PLUGIN,
        web_search_with_context=True,
        web_search_max_results=3,
        filter_judge_model="anthropic/claude-opus-5",
    )
    merged = merge(Settings(), layer)

    assert merged.web_search_engine is WebSearchEngine.PLUGIN
    assert merged.web_search_with_context is True
    assert merged.web_search_closed_book is True
    assert merged.web_search_max_results == 3
    assert merged.filter_judge_model == "anthropic/claude-opus-5"
    with pytest.raises(ValueError):
        Instrument(web_search_max_results=21)
    with pytest.raises(ValueError):
        Instrument(filter_judge_model="a, b")


def test_defaults_hand_out_the_web_search_fields() -> None:
    from syft_benchmark.control.compose import effective_defaults

    instrument = effective_defaults(Settings()).get("instrument")
    shown = instrument.model_dump(mode="json")  # type: ignore[union-attr]

    assert shown["web_search_engine"] == "plugin"
    assert shown["web_search_closed_book"] is True
    assert shown["web_search_with_context"] is True
    assert shown["web_search_max_calls"] == 3
    assert shown["web_search_generator"] is False
    assert shown["web_search_judge"] is False
    assert shown["web_search_max_results"] == 5
    assert shown["filter_judge_model"] == "anthropic/claude-sonnet-5"


@pytest.mark.parametrize(("toggle", "engine"), [(False, None), (True, "native")])
def test_the_control_gate_follows_the_judge_toggle(
    monkeypatch: pytest.MonkeyPatch, toggle: bool, engine: str | None
) -> None:
    from syft_benchmark.generation.control import gate_unanswerable

    provider = _Recorder({"content": '{"answered": false}'})
    monkeypatch.setattr(httpx, "post", provider)
    judge = Provider(role="judge", url=OPENROUTER, api_key="k", model=NATIVE)

    gate_unanswerable(
        "q",
        lambda question: ["a fragment"],
        settings=_external(web_search_judge=toggle),
        judge=judge,
    )

    sent = provider.bodies[0].get("tools")
    assert (sent[0]["parameters"]["engine"] if sent else None) == engine


# --- what the report says about an answer's search ----------------------------


def test_the_search_engine_is_read_from_the_audit() -> None:
    assert web_search.search_engine_of({"call": {"web_search": "plugin"}}) == "exa"
    assert web_search.search_engine_of({"call": {"web_search": "native"}}) == "native"
    assert web_search.search_engine_of({"call": {"web_search": False}}) is None
    assert web_search.search_engine_of({}) is None


ARTICLE = "https://ladiaria.com.uy/politica/articulo/2026/11/gonzalo-civila/"


def test_a_citation_of_the_article_is_found_whatever_its_form() -> None:
    citations = [
        {"url": "https://www.elobservador.com.uy/nota", "title": ""},
        {
            "url": "http://www.ladiaria.com.uy/politica/articulo/2026/11/gonzalo-civila?x=1"
        },
    ]
    assert web_search.cites_article(citations, ARTICLE) is True


def test_another_page_of_the_publisher_is_not_the_article() -> None:
    citations = [{"url": "https://ladiaria.com.uy/politica/articulo/2026/11/other/"}]
    assert web_search.cites_article(citations, ARTICLE) is False


def test_an_unknown_article_address_gives_no_answer() -> None:
    assert web_search.cites_article([{"url": ARTICLE}], "") is None


# --- excluded domains ---------------------------------------------------------

ANTHROPIC = "anthropic/claude-sonnet-5"
GROK = "x-ai/grok-5"
GEMINI = "google/gemini-3-pro"
KEPT_OUT = ["bloomberg.com"]


@pytest.fixture
def native_models(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped = _catalog()
    for model, vendor in (
        (ANTHROPIC, "anthropic"),
        (GROK, "x-ai"),
        (GEMINI, "google"),
        (NATIVE, "openai"),
    ):
        shipped.models[model] = ModelEntry(
            id=model,
            name=model,
            vendor=vendor,
            supports=["temperature", "tools"],
            web_search="native",
        )
    monkeypatch.setattr(catalog, "load", lambda settings=None: shipped)


def test_the_excluded_domains_go_in_the_tool_and_the_plugin() -> None:
    assert web_search_tool("plugin", 5, excluded=KEPT_OUT)["parameters"] == {
        "engine": "exa",
        "max_results": 5,
        "excluded_domains": KEPT_OUT,
    }
    assert web_plugin("native", 5, KEPT_OUT) == {
        "id": "web",
        "engine": "native",
        "exclude_domains": KEPT_OUT,
    }


def test_the_domains_are_normalised() -> None:
    conf = Settings(
        web_search_excluded_domains=[
            " https://Bloomberg.com/ ",
            "bloomberg.com",
            "ft.com/content",
            "",
        ]
    )
    assert conf.web_search_excluded_domains == ["bloomberg.com", "ft.com/content"]
    with pytest.raises(ValueError):
        Settings(web_search_excluded_domains=["bloomberg.com, ft.com"])


@pytest.mark.usefixtures("native_models")
@pytest.mark.parametrize(
    ("engine", "model", "domains", "applied"),
    [
        ("plugin", NATIVE, KEPT_OUT, True),
        ("native", ANTHROPIC, KEPT_OUT, True),
        ("native", GROK, KEPT_OUT, True),
        # xAI takes at most five.
        ("native", GROK, [f"d{n}.com" for n in range(6)], False),
        # OpenAI's native search ignores the list, Google's refuses it.
        ("native", NATIVE, KEPT_OUT, False),
        ("native", GEMINI, KEPT_OUT, False),
    ],
)
def test_the_exclusion_is_sent_only_where_the_search_honours_it(
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    model: str,
    domains: list[str],
    applied: bool,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)
    conf = _external(web_search_excluded_domains=domains)

    _answer, usage = chat(
        "s",
        "u",
        model=model,
        settings=conf,
        web_search=True,
        web_search_engine=engine,
        role="subjects",
    )

    sent = provider.bodies[0]["tools"][0]["parameters"].get("excluded_domains")
    assert sent == (sorted(domains) if applied else None)
    assert usage["web_search_exclusion"] is applied


def test_the_exclusion_binds_the_tested_models_and_the_web_check_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)
    conf = _external(web_search_excluded_domains=KEPT_OUT)

    for role in ("subjects", "web_check", "judges", "writer"):
        chat(
            "s",
            "u",
            model=PLUGIN_ONLY,
            settings=conf,
            web_search=True,
            role=role,
        )

    sent = [
        b["tools"][0]["parameters"].get("excluded_domains") for b in provider.bodies
    ]
    assert sent == [KEPT_OUT, KEPT_OUT, None, None]


@pytest.mark.usefixtures("native_models")
def test_the_exa_retry_applies_the_exclusion_native_search_could_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Answers({"content": "I don't know"}, dict(SEARCHED))
    monkeypatch.setattr(httpx, "post", provider)
    conf = _external(web_search_excluded_domains=KEPT_OUT)

    _answer, usage = chat(
        "s", "u", model=NATIVE, settings=conf, web_search=True, role="subjects"
    )

    assert "excluded_domains" not in provider.bodies[0]["tools"][0]["parameters"]
    assert provider.bodies[1]["plugins"][0]["exclude_domains"] == KEPT_OUT
    assert usage["web_search_exclusion"] is True


def test_no_exclusion_leaves_no_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)

    _answer, usage = chat(
        "s", "u", model=PLUGIN_ONLY, settings=_external(), web_search=True
    )

    assert "excluded_domains" not in provider.bodies[0]["tools"][0]["parameters"]
    assert "web_search_exclusion" not in usage


def test_the_audit_and_the_report_say_whether_the_exclusion_applied() -> None:
    usage = {"web_search": "native", "web_search_exclusion": False}
    record = audit_record(_asked(usage), Grade(Verdict.CORRECT, "ok"), _external())

    assert record["call"]["web_search_exclusion"] is False
    assert web_search.search_exclusion_of(record) is False
    assert web_search.search_exclusion_of({"call": {"web_search": "plugin"}}) is None


def test_the_launch_layer_sets_the_domains_and_the_hash_follows() -> None:
    from syft_benchmark.control.compose import merge
    from syft_benchmark.control.schemas import Instrument
    from syft_benchmark.report import job_params

    target = merge(Settings(), Instrument(web_search_excluded_domains=["a.com"]))
    launch = merge(target, Instrument(web_search_excluded_domains=["Bloomberg.com"]))
    cleared = merge(target, Instrument(web_search_excluded_domains=[]))

    assert target.web_search_excluded_domains == ["a.com"]
    assert launch.web_search_excluded_domains == ["bloomberg.com"]
    assert cleared.web_search_excluded_domains == []

    def fingerprint(conf: Settings) -> dict[str, Any]:
        return job_params.fingerprint(conf)

    snapshot = fingerprint(launch)[job_params.SETTINGS_SNAPSHOT]
    assert snapshot["web_search_excluded_domains"] == ["bloomberg.com"]
    assert launch.measurement_params()["web_search_excluded_domains"] == [
        "bloomberg.com"
    ]
    hashes = {fingerprint(conf)[job_params.SETTINGS_HASH] for conf in (launch, cleared)}
    assert len(hashes) == 2
    # An empty list hashes as a snapshot without the field.
    bare = {
        k: v
        for k, v in fingerprint(cleared)[job_params.SETTINGS_SNAPSHOT].items()
        if k != "web_search_excluded_domains"
    }
    assert (
        job_params.settings_hash(bare) == fingerprint(cleared)[job_params.SETTINGS_HASH]
    )


def test_the_domains_are_part_of_the_cache_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_chat(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        calls.append(",".join(kwargs["settings"].web_search_excluded_domains))
        return "Paris", {}

    monkeypatch.setattr("syft_benchmark.runs.parallel.chat", fake_chat)
    subject = Provider(role="subject", url=OPENROUTER, api_key="k", model=NATIVE)
    cache = RunCache(enabled=True)

    async def go() -> None:
        pool = Pool(_external())
        try:
            for domains in ([], KEPT_OUT, KEPT_OUT):
                await cache.answer(
                    subject,
                    "s",
                    "q",
                    pool=pool,
                    settings=_external(web_search_excluded_domains=domains),
                    web_search=True,
                )
        finally:
            pool.close()

    asyncio.run(go())

    assert calls == ["", "bloomberg.com"]


# --- both arms, the search cap and the job's warnings -------------------------


def test_both_arms_search_and_leave_out_the_excluded_domains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from syft_benchmark.runs import execute

    provider = _Recorder()
    monkeypatch.setattr(httpx, "post", provider)
    # The shipped engine and cap, not the helper's "auto".
    conf = _external(
        web_search_engine=Settings().web_search_engine,
        web_search_excluded_domains=KEPT_OUT,
    )
    subject = Provider(role="subject", url=OPENROUTER, api_key="k", model=NATIVE)

    execute._ask_model("q", 0.0, provider=subject, settings=conf)
    execute._ask_model_with_context(
        "q", 0.0, provider=subject, settings=conf, context="material"
    )

    for body in provider.bodies:
        assert body["tools"][0]["parameters"] == {
            "engine": "exa",
            "max_results": 5,
            "max_uses": 3,
            "excluded_domains": KEPT_OUT,
        }
        assert body["max_tool_calls"] == 3
    assert len(provider.bodies) == 2


def test_the_audit_and_the_report_say_an_answer_passed_the_search_cap() -> None:
    usage = {
        "web_search": "plugin",
        "web_search_requests": 9,
        "web_search_max_calls": 5,
        "web_search_over_cap": True,
    }
    record = audit_record(_asked(usage), Grade(Verdict.CORRECT, "ok"), _external())

    assert record["call"]["web_search_max_calls"] == 5
    assert record["call"]["web_search_over_cap"] is True
    assert web_search.search_over_cap_of(record) is True
    assert web_search.search_count_of(record) == 9
    assert web_search.search_over_cap_of({"call": {"web_search": "plugin"}}) is None
    # No count reported (Claude): not "no", unknown.
    unreported = {"call": {"web_search": "native", "web_search_over_cap": False}}
    assert web_search.search_over_cap_of(unreported) is None
    assert web_search.over_cap({"web_search_requests": 9}, 0) is False
    assert web_search.over_cap({"web_search_requests": None}, 5) is False


def test_the_job_notes_count_search_warnings_per_model() -> None:
    from syft_benchmark.scheduler import Measured, search_notes

    out = Measured(over_search_cap={NATIVE: 3, GROK: 0}, unexcluded={GEMINI: 2})

    assert search_notes(out, Settings()) == [
        f"web search: {NATIVE} searched more than the limit of 3 per answer "
        f"in 3 answers (web_search_max_calls)",
        f"web search: the excluded domains were not applied to {GEMINI}'s search "
        f"in 2 answers (its native search ignores them)",
    ]
    assert search_notes(Measured(), Settings()) == []


def test_a_launch_searching_in_one_arm_only_gets_a_note() -> None:
    from syft_benchmark.scheduler import search_arms_note

    both = {ContextMode.CLOSED_BOOK, ContextMode.MODEL_WITH_CONTEXT}
    split = Settings(web_search_with_context=False)

    assert search_arms_note(Settings(), both) == ""
    assert "includes the search" in search_arms_note(split, both)
    assert search_arms_note(split, {ContextMode.CLOSED_BOOK}) == ""
    assert (
        search_arms_note(
            Settings(web_search_closed_book=False, web_search_with_context=False), both
        )
        == ""
    )


def test_a_pass_counts_answers_past_the_cap_and_the_exclusion() -> None:
    from syft_benchmark.runs import execute

    first = execute.RunReport(run_id="a", context_mode=ContextMode.CLOSED_BOOK)
    second = execute.RunReport(run_id="b", context_mode=ContextMode.CLOSED_BOOK)
    ctx = SimpleNamespace(
        per_judge={"j1": (None, "a", first), "j2": (None, "b", second)}
    )

    for usage in (
        {"web_search_over_cap": True, "web_search_exclusion": False},
        {"web_search_over_cap": False, "web_search_exclusion": True},
        {},
    ):
        execute._count_search(_asked(usage), ctx)  # type: ignore[arg-type]

    assert (first.over_search_cap, first.unexcluded) == (1, 1)
    assert (second.over_search_cap, second.unexcluded) == (1, 1)
