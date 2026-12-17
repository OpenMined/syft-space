"""The writer's prompt cache: the shared part first, markers only where the
model needs them, and the cached tokens kept with the call.

No database and no model: the request body is recorded at httpx.post.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from syft_benchmark.config import Settings
from syft_benchmark.generation import pipeline, quality_check, recorded
from syft_benchmark.generation.generators import GENERATORS, user_prompt_parts
from syft_benchmark.generation.pair import Pair
from syft_benchmark.llm import catalog, chat
from syft_benchmark.llm.catalog import Catalog
from syft_benchmark.llm.prompt_cache import (
    MARKER,
    cache_usage,
    marked_messages,
    takes_markers,
)
from syft_benchmark.llm.roles import Provider
from syft_benchmark.sources import Chunk, Document

from fakes import OPENROUTER

CLAUDE = "anthropic/claude-opus-5.5"
GPT = "openai/gpt-5.1"
MISDATED = "Pada Kamis, 25 November 2026, rapat dibuka."


@pytest.fixture(autouse=True)
def empty_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    # Vendors come from the identifier's namespace.
    monkeypatch.setattr(catalog, "load", lambda settings=None: Catalog(models={}))


def _external(**overrides: Any) -> Settings:
    body: dict[str, Any] = {
        "ollama_url": OPENROUTER,
        "llm_api_key": "sk-or-test",
        "allow_external_models": True,
        "external_hosts": ["openrouter.ai"],
    }
    body.update(overrides)
    return Settings(**body)


class _Provider:
    """Records each request body and answers with cache usage."""

    def __init__(self, content: str = "[]") -> None:
        self.bodies: list[dict[str, Any]] = []
        self.content = content

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.bodies.append(kwargs["json"])
        payload = {
            "choices": [
                {"message": {"content": self.content}, "finish_reason": "stop"}
            ],
            "usage": {
                "prompt_tokens": 4000,
                "completion_tokens": 300,
                "cost": 0.01,
                "prompt_tokens_details": {
                    "cached_tokens": 3000,
                    "cache_write_tokens": 0,
                },
            },
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))


def _chunk(index: int, text: str) -> Chunk:
    return Chunk(
        chunk_id=f"c{index}",
        doc_id="d",
        chunk_index=index,
        text=text,
        file_name="d.md",
        headings="",
    )


def _doc(*chunks: Chunk) -> Document:
    return Document(
        doc_id="d",
        title="Pelantikan Wakil Presiden",
        url="",
        source="Tempo",
        file_name="d.md",
        chunks=list(chunks),
        published_at=datetime(2026, 12, 3, tzinfo=UTC),
    )


FIRST = _chunk(0, "Presiden Prabowo Subianto melantik pejabat baru di Jakarta.")
SECOND = _chunk(1, "Ketua DPR Puan Maharani memimpin rapat itu.")


# --- the shape of a marked request ----------------------------------------------


def test_markers_end_the_system_prompt_and_the_shared_part() -> None:
    messages = marked_messages("rules", "article\nfragment", "article\n")
    assert messages[0] == {
        "role": "system",
        "content": [{"type": "text", "text": "rules", "cache_control": MARKER}],
    }
    assert messages[1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "article\n", "cache_control": MARKER},
            {"type": "text", "text": "fragment"},
        ],
    }


def test_without_a_shared_part_only_the_system_prompt_is_marked() -> None:
    messages = marked_messages("rules", "user", "")
    assert messages[1]["content"] == [{"type": "text", "text": "user"}]
    # A prefix the prompt does not start with is not marked.
    assert marked_messages("rules", "user", "other")[1]["content"] == [
        {"type": "text", "text": "user"}
    ]


def test_only_anthropic_models_through_openrouter_take_markers() -> None:
    conf = _external()
    assert takes_markers(CLAUDE, OPENROUTER, conf)
    assert not takes_markers(GPT, OPENROUTER, conf)
    assert not takes_markers("google/gemini-3.1-pro-preview", OPENROUTER, conf)
    assert not takes_markers(CLAUDE, "http://localhost:11434/v1", conf)


def test_chat_marks_an_anthropic_prompt_when_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Provider()
    monkeypatch.setattr(httpx, "post", provider)
    conf = _external()
    chat("rules", "story\nfragment", model=CLAUDE, settings=conf,
         prompt_cache=True, cache_prefix="story\n")  # fmt: skip
    chat("rules", "story\nfragment", model=CLAUDE, settings=conf,
         prompt_cache=False, cache_prefix="story\n")  # fmt: skip
    chat("rules", "story\nfragment", model=GPT, settings=conf,
         prompt_cache=True, cache_prefix="story\n")  # fmt: skip
    marked, off, other = (body["messages"] for body in provider.bodies)
    assert marked[0]["content"][0]["cache_control"] == MARKER
    assert marked[1]["content"][0] == {
        "type": "text",
        "text": "story\n",
        "cache_control": MARKER,
    }
    # Off, or a model that caches by itself: the plain prompt, as before.
    plain = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "story\nfragment"},
    ]
    assert off == plain and other == plain


# --- the writer's calls ---------------------------------------------------------


def _writer(monkeypatch: pytest.MonkeyPatch, conf: Settings) -> list[dict[str, Any]]:
    provider = _Provider()
    monkeypatch.setattr(httpx, "post", provider)
    doc = _doc(FIRST, SECOND)
    role = Provider(role="generator", url=OPENROUTER, api_key="k", model=CLAUDE)
    record: dict[str, Any] = {}
    pipeline._extractive_for_chunk(
        doc, FIRST, ("named_entity_masking",), conf, role, record=record
    )
    pipeline._run_llm_generator(GENERATORS["qa"], doc, SECOND, conf, role)
    assert record["cached_input_tokens"] == 3000
    assert record["input_tokens"] == 4000
    assert record["cache_write_tokens"] == 0
    return provider.bodies


def test_the_writer_marks_the_whole_story_for_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies = _writer(monkeypatch, _external())
    shared = user_prompt_parts(_doc(FIRST, SECOND), FIRST, 2, whole_story=True)[0]
    for body in bodies:
        system, user = body["messages"]
        assert system["content"][0]["cache_control"] == MARKER
        first, last = user["content"]
        # Two kinds, two passages: the same marked article.
        assert first == {"type": "text", "text": shared, "cache_control": MARKER}
        assert "cache_control" not in last
        assert "Fragment:" in last["text"] and "Fragment:" not in first["text"]


def test_the_writer_cache_setting_turns_the_markers_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for body in _writer(monkeypatch, _external(writer_prompt_cache=False)):
        assert all(isinstance(m["content"], str) for m in body["messages"])


def test_the_quality_check_marks_the_article(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Provider(content='[{"index": 1, "fails": {}}]')
    monkeypatch.setattr(httpx, "post", provider)
    doc = _doc(FIRST, SECOND)
    role = Provider(role="generator", url=OPENROUTER, api_key="k", model=CLAUDE)
    pair = Pair(
        question="Siapa yang melantik pejabat baru?",
        answer="Prabowo",
        distractors=[],
        meta={},
    )
    _kept, _rejected, call = quality_check.screen(
        {"qa": [pair]},
        doc,
        FIRST,
        language="id",
        conf=_external(),
        provider=role,
        chat=chat,
        headroom=100,
    )
    user = provider.bodies[0]["messages"][1]["content"]
    assert user[0]["text"] == quality_check.article_prompt(doc, FIRST, "id")
    assert user[0]["cache_control"] == MARKER
    assert user[1]["text"].startswith("Questions:")
    assert call["cached_input_tokens"] == 3000


# --- the record -------------------------------------------------------------------


def test_cache_usage_reads_openrouter_usage() -> None:
    assert cache_usage(
        {
            "prompt_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 6, "cache_write_tokens": 4},
        }
    ) == {"input_tokens": 10, "cached_input_tokens": 6, "cache_write_tokens": 4}
    assert cache_usage({}) == dict.fromkeys(recorded.TOKENS)


def test_the_passage_mark_takes_the_fragment_after_the_whole_story() -> None:
    passage = "Ketua DPR Puan Maharani memimpin rapat itu."
    user = f"The whole story:\n{passage}\nMore.\nFragment:\n{passage}\nGenerate."
    masked = recorded.masked_user(user, passage)
    assert masked.count(recorded.PASSAGE_MARK) == 1
    assert masked.endswith(f"Fragment:\n{recorded.PASSAGE_MARK}\nGenerate.")
    assert masked.replace(recorded.PASSAGE_MARK, passage) == user


def test_a_weekday_note_on_the_story_is_shared_and_not_repeated() -> None:
    doc = _doc(_chunk(0, MISDATED), SECOND)
    shared, own = user_prompt_parts(doc, doc.chunks[0], 2, whole_story=True)
    assert '"Kamis, 25 November 2026"' in shared
    assert "calendar" not in own
