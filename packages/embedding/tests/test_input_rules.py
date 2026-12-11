"""Which prefix a model gets for a query and for a document."""

from __future__ import annotations

import pytest

from syft_embedding.backend import InputType
from syft_embedding.catalog import BUILT_IN
from syft_embedding.input_rules import SILENT_MODELS, resolve_prefixes, rule_for

Q, D = InputType.QUERY, InputType.DOCUMENT
INSTRUCTION = "Represent this sentence for searching relevant passages: "


@pytest.mark.parametrize(
    ("model_id", "expected"),
    [
        ("intfloat/multilingual-e5-small", {Q: "query: ", D: "passage: "}),
        ("intfloat/e5-base-v2", {Q: "query: ", D: "passage: "}),
        ("BAAI/bge-large-en-v1.5", {Q: INSTRUCTION, D: ""}),
        (
            "nomic-ai/nomic-embed-text-v1.5",
            {Q: "search_query: ", D: "search_document: "},
        ),
    ],
)
def test_a_silent_model_gets_its_prefixes_from_the_table(
    model_id: str, expected: dict[InputType, str]
) -> None:
    assert resolve_prefixes(model_id, {}) == expected


@pytest.mark.parametrize(
    "model_id",
    [
        "sentence-transformers/all-MiniLM-L6-v2",
        # Siblings of listed models that take another rule: matched by exact id.
        "intfloat/multilingual-e5-large-instruct",
        "BAAI/bge-m3",
        "intfloat/multilingual-e5-small-finetuned",
    ],
)
def test_a_model_outside_the_table_gets_no_prefix(model_id: str) -> None:
    assert rule_for(model_id) is None
    assert resolve_prefixes(model_id, {}) == {Q: "", D: ""}


def test_a_model_outside_the_table_uses_its_own_prompts() -> None:
    prompts = {"query": "Instruct: retrieve\nQuery:", "passage": "title: none | "}
    assert resolve_prefixes("some/model", prompts) == {
        Q: "Instruct: retrieve\nQuery:",
        D: "title: none | ",
    }
    assert resolve_prefixes("some/model", {"document": "doc: "})[D] == "doc: "


def test_the_table_wins_over_the_models_own_prompts() -> None:
    resolved = resolve_prefixes("BAAI/bge-small-en-v1.5", {"document": "d: "})
    assert resolved == {Q: INSTRUCTION, D: ""}


def test_the_settings_win_over_everything() -> None:
    resolved = resolve_prefixes(
        "intfloat/e5-small",
        {"query": "q: "},
        query_override="",
        document_override="d: ",
    )
    assert resolved == {Q: "", D: "d: "}


def test_no_model_is_in_two_rules() -> None:
    listed = [model for rule in SILENT_MODELS for model in rule.models]
    assert len(listed) == len(set(listed))


def test_the_built_in_models_resolve_without_their_config() -> None:
    # /catalog reports their prefixes before any model is loaded.
    prefixes = {model.id: resolve_prefixes(model.id, {}) for model in BUILT_IN}
    assert prefixes == {
        "sentence-transformers/all-MiniLM-L6-v2": {Q: "", D: ""},
        "intfloat/multilingual-e5-small": {Q: "query: ", D: "passage: "},
    }
