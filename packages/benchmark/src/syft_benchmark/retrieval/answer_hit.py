"""Found the answer, not only the article: whether the model was shown the
passages its question's gold answer rests on.

``retrieval_hit`` (``runs/endpoint.py``) counts any chunk of the source
article. A chunk of the article that does not hold the answer sentence is a
hit there, yet the model was not shown the answer. This module reads the
question's gold evidence (``generation/gold.py``, ``QaPair.meta["gold"]``)
and tests each passage against the chunks in the prompt, by text: evidence
passages are whole sentences copied verbatim from the indexed chunks, so a
normalised substring test finds them in any chunk that holds them.

Computed at report time from what each answer stores (``Result.retrieved``),
so it covers runs recorded before it existed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from syft_benchmark.config import ContextSource
from syft_benchmark.generation import gold

# The evidence the answer rests on. A "two truths, one lie" claim is a true
# statement beside the answer, not the answer.
ANSWER_ROLES = frozenset({gold.ANSWER, gold.HOP, gold.KEY_FACT, gold.CORRECTION})


def answer_passages(meta: Mapping[str, Any] | None) -> list[list[str]]:
    """Per located evidence item of the answer, its passages, normalised.

    Empty: no gold, a control question without evidence, or no item located.
    """
    found = meta.get(gold.META) if isinstance(meta, Mapping) else None
    evidence = found.get("evidence") if isinstance(found, Mapping) else None
    items: list[list[str]] = []
    for item in evidence if isinstance(evidence, list) else []:
        if not isinstance(item, Mapping) or item.get("role") not in ANSWER_ROLES:
            continue
        passages = [
            text
            for p in item.get("passages") or []
            if isinstance(p, Mapping)
            and (text := gold.normalize(str(p.get("text") or "")))
        ]
        if passages:
            items.append(passages)
    return items


def _texts(retrieved: Sequence[Mapping[str, Any]]) -> list[str]:
    return [gold.normalize(str(doc.get("content") or "")) for doc in retrieved]


def holds_answer(
    meta: Mapping[str, Any] | None, retrieved: Sequence[Mapping[str, Any]]
) -> list[bool]:
    """Per retrieved chunk, whether it holds a passage of the answer."""
    passages = [p for item in answer_passages(meta) for p in item]
    return [any(p in text for p in passages) for text in _texts(retrieved)]


def answer_shown(
    meta: Mapping[str, Any] | None,
    retrieved: Sequence[Mapping[str, Any]] | None,
    *,
    context_docs: Any,
    context_source: str | None = None,
) -> bool | None:
    """Whether every passage of the answer was in the chunks the model was
    shown: the first ``context_docs`` found, all of them over the endpoint's
    answer (it was written from every chunk found).

    None: the question has no located answer evidence, or no retrieval was
    recorded.
    """
    items = answer_passages(meta)
    if not items or retrieved is None:
        return None
    docs = [d for d in retrieved if isinstance(d, Mapping)]
    if (
        context_source != ContextSource.ENDPOINT_ANSWER.value
        and isinstance(context_docs, int)
        and context_docs > 0
    ):
        docs = docs[:context_docs]
    texts = _texts(docs)
    return all(any(p in text for text in texts) for item in items for p in item)
