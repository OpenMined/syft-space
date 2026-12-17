"""The Exa API search engine ("exa") wired through the benchmark: which roles
take it, the form and the launch that refuse it without a key, and how the
reports show its queries, found pages and cost."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from syft_benchmark.config import ContextMode, EvalBlock, Settings, WebSearchEngine
from syft_benchmark.control import installation_routes
from syft_benchmark.control.refusals import refuse_exa_without_key
from syft_benchmark.control.schemas import Instrument, Probe, TargetSpec
from syft_benchmark.control.target_routes import put_target
from syft_benchmark.generation.web_check import search_for
from syft_benchmark.llm.exa import SAFETY_CAP
from syft_benchmark.llm.roles import EXA_KEY_MISSING, Provider, web_search_for
from syft_benchmark.llm.web_search import search_limit_reached_of
from syft_benchmark.report import export_xlsx, run_questions
from syft_benchmark.report.combined_view import combined_cost
from syft_benchmark.report.search_pages import (
    VIEW_TEXT_CHARS,
    finds_article,
    found_pages,
    queries_text,
)
from syft_benchmark.runs.result_views import _call_of, _queries_of

# A model the catalogue cannot search with: a local one.
LOCAL = "llama3.2:3b"
NATIVE = "openai/gpt-5.1"
ARTICLE = "https://www.example.com/news/story-1/"

QUERIES = [
    {
        "query": "story one",
        "results": [
            {
                "url": "https://example.com/news/story-1",
                "title": "Story one",
                "published_date": "2026-12-01",
                "text": "The full text of the article.",
            },
            {
                "url": "https://other.example/a",
                "title": "Other",
                "published_date": None,
                "text": "Something else.",
            },
        ],
    },
    {"query": "story one follow-up", "results": []},
]


def _conf(key: str = "", **update: Any) -> Settings:
    return Settings(exa_api_key=key, **update)


# --- which roles search with it ----------------------------------------------


def test_exa_goes_to_any_model_even_one_without_search() -> None:
    conf = _conf("k", web_search_engine="exa")

    assert web_search_for(conf, "closed_book", LOCAL) == (True, "exa")
    assert web_search_for(conf, "with_context", NATIVE) == (True, "exa")
    # A role whose toggle is off still does not search.
    assert web_search_for(conf, "generator", NATIVE) == (False, "")


def test_the_web_check_takes_exa_from_its_own_engine() -> None:
    conf = _conf("k", web_check_engine="exa", web_search_engine="plugin")

    assert web_search_for(conf, "filter", LOCAL) == (True, "exa")
    assert web_search_for(conf, "closed_book", NATIVE) == (True, "plugin")
    # The other engines keep their rules: a local model does not search.
    assert web_search_for(conf, "closed_book", LOCAL) == (False, "")


def test_the_web_check_searches_with_exa_on_a_local_provider() -> None:
    conf = _conf("k", web_check_engine="exa")
    local = Provider("filter", "http://ollama:11434", "", LOCAL)

    assert search_for(conf, local) == (True, "exa")
    assert search_for(_conf("k"), local) == (False, "")


# --- the form and the launch -------------------------------------------------


def test_exa_is_offered_only_with_a_key() -> None:
    without = installation_routes.capabilities(_conf())
    assert "exa" not in without.web_search_engines
    assert "exa" not in without.web_check_engines
    assert "plugin" in without.web_search_engines
    assert without.exa_unavailable == EXA_KEY_MISSING

    with_key = installation_routes.capabilities(_conf("k"))
    assert "exa" in with_key.web_search_engines
    assert "exa" in with_key.web_check_engines
    assert with_key.exa_unavailable is None


def test_a_launch_with_exa_and_no_key_is_refused() -> None:
    with pytest.raises(HTTPException) as refused:
        refuse_exa_without_key(_conf(web_search_engine="exa"))
    assert refused.value.status_code == 422
    assert EXA_KEY_MISSING in str(refused.value.detail)

    with pytest.raises(HTTPException):
        refuse_exa_without_key(_conf(web_check_engine="exa"))
    refuse_exa_without_key(_conf("k", web_search_engine="exa"))
    refuse_exa_without_key(_conf(web_search_engine="plugin"))


def test_saving_a_target_with_exa_and_no_key_is_refused() -> None:
    spec = TargetSpec(
        key="exa-target",
        url="http://space.invalid",
        probe=Probe(),
        instrument=Instrument(web_search_engine=WebSearchEngine.EXA),
    )
    with pytest.raises(HTTPException) as refused:
        put_target("exa-target", spec, _conf())
    assert refused.value.status_code == 422


def test_an_installation_change_to_exa_without_a_key_is_refused() -> None:
    with pytest.raises(HTTPException) as refused:
        installation_routes.refuse_exa_change(_conf(), {"web_check_engine": "exa"})
    assert refused.value.status_code == 422
    installation_routes.refuse_exa_change(_conf("k"), {"web_check_engine": "exa"})
    installation_routes.refuse_exa_change(_conf(), {"web_search_engine": "plugin"})
    installation_routes.refuse_exa_change(_conf(), {"web_search_engine": None})


# --- the found pages ---------------------------------------------------------


def test_a_found_page_that_is_the_article_is_flagged() -> None:
    assert finds_article(QUERIES, ARTICLE) is True
    assert finds_article(QUERIES, "https://example.com/news/story-2") is False
    # Another engine keeps no queries: not "no", but "cannot tell".
    assert finds_article(None, ARTICLE) is None
    assert finds_article(QUERIES, "") is None
    assert [p["url"] for p in found_pages(QUERIES)] == [
        "https://example.com/news/story-1",
        "https://other.example/a",
    ]


def test_the_queries_read_as_lines() -> None:
    text = queries_text(QUERIES)
    assert "? story one" in text
    assert "[article]" not in text
    marked = queries_text(QUERIES, article_url=ARTICLE)
    assert "  [article] https://example.com/news/story-1 Story one" in marked
    assert "https://other.example/a Other" in text
    assert "The full text of the article." in text
    assert "? story one follow-up" in text


# --- the reports -------------------------------------------------------------


def _exa_audit() -> dict[str, Any]:
    return {
        "citations": [{"url": "https://other.example/a", "title": "Other"}],
        "web_search_unused": False,
        "call": {
            "web_search": "exa",
            "web_search_via": "function",
            "web_search_requests": 2,
            "cost_usd": 0.02,
            "exa_cost_usd": 0.01,
            "web_search_queries": QUERIES,
        },
    }


def _row(audit: dict[str, Any]) -> tuple[Any, Any]:
    result = SimpleNamespace(
        id="r1",
        qa_id="q1",
        judge_model="judge",
        answer="Yes",
        verdict="correct",
        reasoning="ok",
        retrieval_hit=None,
        retrieval_rank=None,
        extra={},
        audit=audit,
        served_by=None,
        latency_s=1.0,
    )
    run = SimpleNamespace(
        model="m",
        context_mode=ContextMode.CLOSED_BOOK.value,
        block=EvalBlock.DIRECT.value,
        params={},
        context_source="",
    )
    return result, run


def test_the_question_detail_shows_the_exa_search() -> None:
    arm = run_questions._arm([_row(_exa_audit())], "alone", ["judge"], ARTICLE)

    assert arm is not None
    assert arm["search_engine"] == "exa_api"
    assert arm["searches"] == 2
    # It cited another page, but its search found the article.
    assert arm["cites_article"] is False
    assert arm["found_article"] is True
    assert [q["query"] for q in arm["search_queries"]] == [
        "story one",
        "story one follow-up",
    ]


def test_the_question_detail_keeps_each_search_s_results() -> None:
    arm = run_questions._arm([_row(_exa_audit())], "alone", ["judge"], ARTICLE)

    assert arm is not None
    first, second = arm["search_queries"]
    assert first["results"][1] == {
        "url": "https://other.example/a",
        "title": "Other",
        "published_date": None,
        "text": "Something else.",
        "text_truncated": False,
        "is_article": False,
    }
    # The article's own page is marked: the search that found it is visible.
    assert first["results"][0]["is_article"] is True
    assert second == {"query": "story one follow-up", "results": []}


def test_the_question_detail_keeps_the_text_the_model_saw() -> None:
    long = "x" * 4000
    audit = _exa_audit()
    audit["call"]["web_search_queries"] = [
        {
            "query": "q",
            "results": [
                {"url": "https://a.example/1", "title": "A", "text": long},
                {"url": "https://a.example/2", "title": "B", "text": long * 3},
            ],
        }
    ]
    arm = run_questions._arm([_row(audit)], "alone", ["judge"], ARTICLE)

    assert arm is not None
    whole, cut = arm["search_queries"][0]["results"]
    # Up to the view cap the text is whole; past it cut, and said so.
    assert (whole["text"], whole["text_truncated"]) == (long, False)
    assert len(cut["text"]) == VIEW_TEXT_CHARS
    assert cut["text_truncated"] is True


@pytest.mark.parametrize(
    ("call", "reached"),
    [
        # The function's searches spent: the model was told to answer.
        ({"web_search_requests": 3, "web_search_max_calls": 3}, True),
        ({"web_search_requests": 2, "web_search_max_calls": 3}, False),
        # No cap recorded: the safety cap applied.
        ({"web_search_requests": SAFETY_CAP}, True),
        ({"web_search_requests": 3}, False),
        # One search put into the prompt: no limit to reach.
        (
            {
                "web_search_requests": 1,
                "web_search_max_calls": 1,
                "web_search_via": "prompt",
            },
            None,
        ),
        ({"web_search_max_calls": 3}, None),
        ({"web_search": "plugin", "web_search_requests": 3}, None),
    ],
)
def test_the_search_limit_reached_is_read_from_the_call(
    call: dict[str, Any], reached: bool | None
) -> None:
    audit = {"call": {"web_search": "exa", "web_search_via": "function", **call}}
    assert search_limit_reached_of(audit) is reached
    arm = run_questions._arm([_row(audit)], "alone", ["judge"], ARTICLE)
    assert arm is not None
    assert arm["search_limit_reached"] is reached


def test_the_result_detail_marks_the_article_and_the_limit() -> None:
    pair = SimpleNamespace(meta={"article_url": ARTICLE})
    audit = _exa_audit()
    audit["call"]["web_search_max_calls"] = 2

    queries = _queries_of(audit, pair)  # type: ignore[arg-type]

    assert queries is not None
    assert [p["is_article"] for p in queries[0]["results"]] == [True, False]
    assert _queries_of({"call": {"web_search": "plugin"}}, None) is None


def test_an_answer_of_another_engine_has_no_queries() -> None:
    audit = {"citations": [], "call": {"web_search": "plugin"}}
    arm = run_questions._arm([_row(audit)], "alone", ["judge"], ARTICLE)

    assert arm is not None
    assert arm["search_engine"] == "exa"
    assert arm["found_article"] is None
    assert arm["search_queries"] is None


def test_the_result_call_names_the_engine_and_the_exa_cost() -> None:
    call = _call_of(_exa_audit())

    assert call is not None
    assert call.search_engine == "exa_api"
    assert call.searches == 2
    assert call.exa_cost_usd == 0.01


def test_the_answers_sheet_shows_the_exa_search() -> None:
    result, run = _row(_exa_audit())
    answer = export_xlsx._Answer(result, run, "abstractive", "Q?", ARTICLE)
    first = export_xlsx._answer_rows([answer], ["judge"])[0]
    cell = dict(zip((c.title for c in export_xlsx.ANSWER_COLS), first, strict=True))

    assert cell["Web search"] == "Exa API"
    assert cell["Searches"] == 2
    assert "? story one" in cell["Search queries"]
    assert cell["Cites the article"] is False
    assert cell["Found the article"] is True
    assert cell["Exa cost (USD)"] == 0.01
    assert cell["Cost (USD)"] == 0.02


@pytest.mark.parametrize(
    ("call", "over"),
    [
        # The Exa API engine never searches past the cap: reaching it counts.
        ({"web_search_max_calls": 2}, True),
        ({"web_search_max_calls": 3}, False),
        # Another engine: the provider's own over-cap flag.
        ({"web_search": "plugin", "web_search_over_cap": True}, True),
        ({"web_search": "plugin", "web_search_over_cap": False}, False),
    ],
)
def test_the_over_search_cap_column_reads_the_engine(
    call: dict[str, Any], over: bool
) -> None:
    audit = _exa_audit()
    audit["call"] = {**audit["call"], "web_search_via": "function", **call}
    result, run = _row(audit)
    answer = export_xlsx._Answer(result, run, "abstractive", "Q?", ARTICLE)
    first = export_xlsx._answer_rows([answer], ["judge"])[0]
    cell = dict(zip((c.title for c in export_xlsx.ANSWER_COLS), first, strict=True))

    assert cell["Over search cap"] is over


def test_the_exa_cost_adds_up_across_combined_runs() -> None:
    members = [
        SimpleNamespace(params={"cost": {"total_usd": 1.0, "exa_usd": 0.25}}),
        SimpleNamespace(params={"cost": {"total_usd": 2.0, "exa_usd": 0.5}}),
    ]
    cost = combined_cost(members)  # type: ignore[arg-type]

    assert cost is not None
    assert cost["exa_usd"] == 0.75
    assert cost["total_usd"] == 3.0
