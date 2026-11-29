"""Arm C's stored ranks, read into the same metrics as a retrieval comparison.

Arm C records per answer ``retrieval_hit`` and ``retrieval_rank``
(``runs/endpoint.py``, ``check_retrieval``): the first position, among the
``retrieval_top_k`` chunks asked for, of a chunk from the question's source
article. That is the article view's first rank, so the metrics module computes
arm C's Recall@k, MRR and nDCG@k with no calculation of its own. There is no
answer view: arm C does not match passages.

``retrieval_hit`` is NULL when no retrieval took place (the oracle source, an
endpoint call that failed): the question was not checked, which is not a miss.

Found is not shown: only the first ``context_docs`` chunks go into the prompt.
``Result.extra["retrieval_shown"]`` records whether the source chunk was among
them; ``shown_of`` reads it, or derives it for an answer stored without it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from syft_benchmark.config import ContextSource
from syft_benchmark.retrieval.metrics import QuestionRanks, Status

SHOWN_KEY = "retrieval_shown"


def shown_in_prompt(
    rank: int | None,
    retrieved: Sequence[Mapping[str, Any]],
    *,
    source: ContextSource,
    context_docs: int,
) -> bool:
    """Whether the source chunk found at ``rank`` reached the model's prompt.

    Over the endpoint's answer alone no chunk is in the prompt, but the endpoint
    wrote that answer from every chunk found: found counts as shown.
    """
    if rank is None:
        return False
    if source is ContextSource.ENDPOINT_ANSWER:
        return True
    if rank > context_docs or rank > len(retrieved):
        return False
    return bool(str(retrieved[rank - 1].get("content") or "").strip())


@dataclass(frozen=True)
class Shown:
    """Whether the model was shown the source chunk.

    Attributes:
        value: None where no retrieval took place
        assumed: The answer was stored without the flag and its run without
            ``context_docs``: ``value`` is "found", which may overstate it
    """

    value: bool | None
    assumed: bool = False


def shown_of(
    hit: bool | None,
    rank: int | None,
    extra: Mapping[str, Any] | None,
    params: Mapping[str, Any] | None,
    context_source: str | None = None,
) -> Shown:
    """The stored flag, else one derived from the rank and the run's settings.

    Args:
        hit: ``Result.retrieval_hit``
        rank: ``Result.retrieval_rank``
        extra: ``Result.extra``
        params: ``Run.params``, for ``context_docs`` and ``context_source``
        context_source: ``Run.context_source`` when ``params`` lacks it
    """
    if hit is None:
        return Shown(None)
    stored = extra.get(SHOWN_KEY) if isinstance(extra, Mapping) else None
    if isinstance(stored, bool):
        return Shown(stored)
    if not hit:
        return Shown(False)
    params = params if isinstance(params, Mapping) else {}
    source = params.get("context_source") or context_source
    if source == ContextSource.ENDPOINT_ANSWER.value:
        return Shown(True)
    limit = params.get("context_docs")
    if isinstance(limit, int) and not isinstance(limit, bool) and rank is not None:
        return Shown(rank <= limit)
    return Shown(True, assumed=True)


@dataclass(frozen=True)
class ArmCRecord:
    """One question's retrieval as arm C stored it.

    Attributes:
        question_id: The item's id; one record per question, so a caller
            reading several models' results picks one row per item
        kind: The question kind (the generator)
        retrieval_hit: ``Result.retrieval_hit``
        retrieval_rank: ``Result.retrieval_rank``
        control: Whether the item is a control question
        search_failed: The endpoint call failed (a NULL hit is then a search
            error, not "not checked")
    """

    question_id: str
    kind: str
    retrieval_hit: bool | None
    retrieval_rank: int | None
    control: bool = False
    search_failed: bool = False


def ranks_from_arm_c(records: Iterable[ArmCRecord], depth: int) -> list[QuestionRanks]:
    """Arm C's records as ranks for ``summarize``.

    Args:
        records: One per question
        depth: The run's ``retrieval_top_k``; pass ``context_docs`` as the
            ``cutoff`` of ``summarize`` for "shown to the model"

    Raises:
        ValueError: a record contradicts itself (a hit without a rank, a rank
            without a hit) or ranks beyond ``depth``
    """
    if depth < 1:
        raise ValueError(f"depth must be positive, got {depth}")
    out: list[QuestionRanks] = []
    for rec in records:
        if rec.retrieval_hit is None:
            status = Status.SEARCH_ERROR if rec.search_failed else Status.NOT_CHECKED
            ranks: tuple[int, ...] = ()
        else:
            rank = rec.retrieval_rank
            if rec.retrieval_hit != (rank is not None):
                raise ValueError(
                    f"{rec.question_id}: retrieval_hit={rec.retrieval_hit} "
                    f"with retrieval_rank={rank}"
                )
            if rank is not None and not 1 <= rank <= depth:
                raise ValueError(
                    f"{rec.question_id}: rank {rank} outside depth {depth}"
                )
            status = Status.MEASURED
            ranks = (rank,) if rank is not None else ()
        out.append(
            QuestionRanks(
                question_id=rec.question_id,
                kind=rec.kind,
                status=status,
                depth=depth,
                article_ranks=ranks,
                answer_ranks=None,
                control=rec.control,
            )
        )
    return out
