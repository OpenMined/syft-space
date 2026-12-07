"""Which prefix a local model gets for a query and for a document."""

from __future__ import annotations

import pytest

from syft_embedding.backend import InputType
from syft_embedding.backends.local import resolve_prefixes

Q, D = InputType.QUERY, InputType.DOCUMENT


@pytest.mark.parametrize(
    "model_id",
    [
        "intfloat/multilingual-e5-small",
        "intfloat/multilingual-e5-large",
        "intfloat/e5-base-v2",
    ],
)
def test_e5_models_get_their_prefixes_from_the_table(model_id: str) -> None:
    assert resolve_prefixes(model_id, {}) == {Q: "query: ", D: "passage: "}


@pytest.mark.parametrize(
    "model_id",
    [
        "sentence-transformers/all-MiniLM-L6-v2",
        # Takes an instruction on the query only; not the plain e5 rule.
        "intfloat/multilingual-e5-large-instruct",
    ],
)
def test_other_models_get_no_prefix(model_id: str) -> None:
    assert resolve_prefixes(model_id, {}) == {Q: "", D: ""}


def test_the_models_own_prompts_are_used() -> None:
    prompts = {"query": "search_query: ", "passage": "search_document: "}
    assert resolve_prefixes("some/model", prompts) == {
        Q: "search_query: ",
        D: "search_document: ",
    }


def test_the_models_own_prompts_win_over_the_table() -> None:
    resolved = resolve_prefixes("intfloat/e5-small", {"query": "q: "})
    assert resolved == {Q: "q: ", D: "passage: "}


def test_the_settings_win_over_everything() -> None:
    resolved = resolve_prefixes(
        "intfloat/e5-small",
        {"query": "q: "},
        query_override="",
        document_override="d: ",
    )
    assert resolved == {Q: "", D: "d: "}
