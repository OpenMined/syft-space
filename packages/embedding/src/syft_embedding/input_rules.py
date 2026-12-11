"""What a model needs in front of a query and a document.

Some models embed the two differently and expect a text before the input
that says which one it is. Every backend resolves that text here, by the
model's Hugging Face id.
"""

from __future__ import annotations

from dataclasses import dataclass

from syft_embedding.backend import InputType


@dataclass(frozen=True)
class PrefixRule:
    name: str
    models: frozenset[str]  # exact hub ids
    query: str = ""
    document: str = ""


# Models that need a prefix their hub config does not declare. Matched by
# exact id: a sibling such as multilingual-e5-large-instruct takes another rule.
SILENT_MODELS: tuple[PrefixRule, ...] = (
    PrefixRule(
        name="e5",
        models=frozenset(
            {
                "intfloat/multilingual-e5-small",
                "intfloat/multilingual-e5-base",
                "intfloat/multilingual-e5-large",
                "intfloat/e5-small",
                "intfloat/e5-base",
                "intfloat/e5-large",
                "intfloat/e5-small-v2",
                "intfloat/e5-base-v2",
                "intfloat/e5-large-v2",
            }
        ),
        query="query: ",
        document="passage: ",
    ),
    PrefixRule(
        name="bge-en",
        models=frozenset(
            {
                "BAAI/bge-small-en-v1.5",
                "BAAI/bge-base-en-v1.5",
                "BAAI/bge-large-en-v1.5",
            }
        ),
        query="Represent this sentence for searching relevant passages: ",
    ),
    PrefixRule(
        name="nomic",
        models=frozenset(
            {
                "nomic-ai/nomic-embed-text-v1",
                "nomic-ai/nomic-embed-text-v1.5",
            }
        ),
        query="search_query: ",
        document="search_document: ",
    ),
)

# The names a model's own config may use for each input type.
_PROMPT_NAMES: dict[InputType, tuple[str, ...]] = {
    InputType.QUERY: ("query",),
    InputType.DOCUMENT: ("document", "passage"),
}


def rule_for(model_id: str) -> PrefixRule | None:
    """The rule of the silent model with exactly this id, or None."""
    return next((rule for rule in SILENT_MODELS if model_id in rule.models), None)


def resolve_prefixes(
    model_id: str,
    model_prompts: dict[str, str],
    query_override: str | None = None,
    document_override: str | None = None,
) -> dict[InputType, str]:
    """The text put in front of each input type; an empty string for none.

    The settings win, then the table of silent models, then the prompts the
    model's own config declares.
    """
    rule = rule_for(model_id)
    overrides = {
        InputType.QUERY: query_override,
        InputType.DOCUMENT: document_override,
    }
    resolved: dict[InputType, str] = {}
    for input_type in InputType:
        override = overrides[input_type]
        if override is not None:
            resolved[input_type] = override
        elif rule is not None:
            resolved[input_type] = (
                rule.query if input_type is InputType.QUERY else rule.document
            )
        else:
            resolved[input_type] = next(
                (
                    model_prompts[name]
                    for name in _PROMPT_NAMES[input_type]
                    if model_prompts.get(name)
                ),
                "",
            )
    return resolved
