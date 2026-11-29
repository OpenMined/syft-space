"""Retrieval quality: Recall@k, MRR and nDCG@k by article and by answer.

One calculation for every place that measures search: the retrieval
comparison over a test set, and the ranks arm C records in an ordinary run
(see ``arm_c``). Definitions are in docs/retrieval-metrics.md; any change to
them bumps ``METRICS_VERSION``, which every output carries, so figures from
different definitions are never compared.

Every figure is a function of one number per question and view: the first
relevant rank. That is all arm C stores, and it is what makes one calculation
possible for both.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from syft_benchmark.retrieval.matching import (
    MatchRule,
    passage_in_chunk,
    same_file,
    tokens,
)
from syft_benchmark.retrieval.stats import (
    BootstrapConfig,
    Interval,
    bootstrap,
    mcnemar_exact,
)

METRICS_VERSION = 1

KS: tuple[int, ...] = (1, 3, 5, 10, 20)
MAX_DEPTH = 20

View = Literal["article", "answer"]
Metric = Literal["recall", "mrr", "ndcg"]


class Status(StrEnum):
    """What became of one question's search.

    Only ``MEASURED`` enters the metrics. A search error is not a miss: the
    search did not happen. A question whose article is missing from the
    target's dataset, or changed since the gold was taken, is not a miss
    either: the search could not have found it.
    """

    MEASURED = "measured"
    SEARCH_ERROR = "search_error"
    ARTICLE_MISSING = "article_missing"
    ARTICLE_CHANGED = "article_changed"
    # Arm C rows with no retrieval: the oracle source, or a run without one.
    NOT_CHECKED = "not_checked"


@dataclass(frozen=True)
class SearchResult:
    """One result of the search, in the endpoint's order."""

    file_name: str
    text: str = ""


@dataclass(frozen=True)
class Gold:
    """What the question is answered from.

    Attributes:
        file_names: The source article(s); a result from any of them is a hit
            by article
        passages: The supporting answer text; a result holding any of them is
            a hit by answer. Empty when there is none (old generations): the
            question is then not measured by answer
    """

    file_names: tuple[str, ...]
    passages: tuple[str, ...] = ()


@dataclass(frozen=True)
class QuestionSearch:
    """One question's search, as measured against one target."""

    question_id: str
    kind: str
    gold: Gold
    results: tuple[SearchResult, ...] = ()
    status: Status = Status.MEASURED
    # Control questions have no answer in the corpus, so nothing to find.
    control: bool = False


@dataclass(frozen=True)
class QuestionRanks:
    """The raw ranks of one question: what is stored and recomputed from.

    Ranks are 1-based positions within ``depth``. ``answer_ranks`` is None when
    the question cannot be measured by answer (no gold passage).
    """

    question_id: str
    kind: str
    status: Status
    depth: int
    article_ranks: tuple[int, ...] = ()
    answer_ranks: tuple[int, ...] | None = None
    control: bool = False

    def ranks(self, view: View) -> tuple[int, ...] | None:
        return self.article_ranks if view == "article" else self.answer_ranks

    def first(self, view: View) -> int | None:
        """The first relevant rank in ``view``; None for no hit."""
        ranks = self.ranks(view)
        return min(ranks) if ranks else None

    def counts_in(self, view: View) -> bool:
        """Whether the question enters ``view``'s denominators."""
        return (
            not self.control
            and self.status is Status.MEASURED
            and self.ranks(view) is not None
        )


def rank_question(
    question: QuestionSearch, *, depth: int = MAX_DEPTH, rule: MatchRule | None = None
) -> QuestionRanks:
    """Every relevant position among the first ``depth`` results."""
    if depth < 1:
        raise ValueError(f"depth must be positive, got {depth}")
    passages = [p for p in (tokens(text) for text in question.gold.passages) if p]
    if question.status is not Status.MEASURED:
        return QuestionRanks(
            question_id=question.question_id,
            kind=question.kind,
            status=question.status,
            depth=depth,
            answer_ranks=None if not passages else (),
            control=question.control,
        )

    article: list[int] = []
    answer: list[int] = []
    for position, result in enumerate(question.results[:depth], start=1):
        if any(same_file(result.file_name, gold) for gold in question.gold.file_names):
            article.append(position)
        if passages:
            chunk = tokens(result.text)
            if any(passage_in_chunk(p, chunk, rule) for p in passages):
                answer.append(position)
    return QuestionRanks(
        question_id=question.question_id,
        kind=question.kind,
        status=Status.MEASURED,
        depth=depth,
        article_ranks=tuple(article),
        answer_ranks=tuple(answer) if passages else None,
        control=question.control,
    )


def found_and_shown(
    ranks: QuestionRanks, shown: int, view: View = "article"
) -> tuple[bool, bool]:
    """Whether the gold was found within the depth, and within the ``shown``.

    Arm C asks for ``retrieval_top_k`` chunks but puts only ``context_docs``
    into the prompt: a hit at rank 4 with 3 shown was found, yet the model
    never saw it.
    """
    first = ranks.first(view)
    found = first is not None and first <= ranks.depth
    return found, found and first is not None and first <= shown


def _gain(rank: int | None, k: int) -> float:
    """The question's nDCG@k: one relevant item, so the ideal DCG is 1."""
    if rank is None or rank > k:
        return 0.0
    return 1.0 / math.log2(rank + 1)


def question_value(rank: int | None, metric: Metric, k: int) -> float:
    """One question's contribution to ``metric``; ``k`` also caps MRR."""
    if metric == "recall":
        return 1.0 if rank is not None and rank <= k else 0.0
    if metric == "mrr":
        return 1.0 / rank if rank is not None and rank <= k else 0.0
    return _gain(rank, k)


@dataclass(frozen=True)
class ViewMetrics:
    """The figures of one view over the questions it measures.

    Figures are None when no question is measured. ``ci`` keys are
    ``recall@k``, ``ndcg@k`` and ``mrr``.
    """

    measured: int
    hits: dict[int, int]
    recall: dict[int, float | None]
    mrr: float | None
    ndcg: dict[int, float | None]
    ci: dict[str, Interval] = field(default_factory=dict)


@dataclass(frozen=True)
class RetrievalSummary:
    """The metrics over a question set, with what was left out and why.

    Attributes:
        version: ``METRICS_VERSION`` of the definitions used
        depth: The depth the figures are computed within: the search depth,
            or the cutoff when one is given (e.g. ``context_docs``)
        ks: The k reported; those above ``depth`` are dropped
        total: Every question passed in
        control: Control questions, never in the metrics
        search_errors: Non-control questions whose search failed
        excluded: Other non-control questions left out, by status
        no_passage: Measured questions without a gold passage, left out of
            the answer view only
        by_kind: The same per question kind (without a further breakdown)
    """

    version: int
    depth: int
    ks: tuple[int, ...]
    total: int
    control: int
    search_errors: int
    excluded: dict[str, int]
    no_passage: int
    by_article: ViewMetrics
    by_answer: ViewMetrics
    by_kind: dict[str, RetrievalSummary] = field(default_factory=dict)


def _common_depth(ranks: Sequence[QuestionRanks]) -> int:
    depths = {r.depth for r in ranks}
    if len(depths) > 1:
        raise ValueError(f"questions searched to different depths: {sorted(depths)}")
    return depths.pop() if depths else MAX_DEPTH


def _check_ids(ranks: Sequence[QuestionRanks]) -> None:
    seen = Counter(r.question_id for r in ranks)
    twice = sorted(q for q, n in seen.items() if n > 1)
    if twice:
        raise ValueError(f"questions passed more than once: {twice[:5]}")


def _view_metrics(
    firsts: Sequence[int | None],
    ks: tuple[int, ...],
    depth: int,
    config: BootstrapConfig | None,
) -> ViewMetrics:
    # Every figure depends on the first rank alone, so a resample reduces to a
    # histogram of first ranks; index depth + 1 holds the misses.
    slots = [r if r is not None and r <= depth else depth + 1 for r in firsts]

    def figures(sample: Sequence[int]) -> dict[str, float]:
        hist = [0] * (depth + 2)
        for i in sample:
            hist[slots[i]] += 1
        n = len(sample)
        out: dict[str, float] = {}
        cumulative = 0
        dcg = 0.0
        rr = 0.0
        by_rank: dict[int, tuple[int, float]] = {}
        for rank in range(1, depth + 1):
            cumulative += hist[rank]
            dcg += hist[rank] / math.log2(rank + 1)
            rr += hist[rank] / rank
            by_rank[rank] = (cumulative, dcg)
        for k in ks:
            hits, gain = by_rank[k]
            out[f"recall@{k}"] = hits / n
            out[f"ndcg@{k}"] = gain / n
        out["mrr"] = rr / n
        return out

    n = len(slots)
    if n == 0:
        return ViewMetrics(
            measured=0,
            hits={k: 0 for k in ks},
            recall={k: None for k in ks},
            mrr=None,
            ndcg={k: None for k in ks},
        )
    point = figures(range(n))
    hits = {k: sum(1 for s in slots if s <= k) for k in ks}
    return ViewMetrics(
        measured=n,
        hits=hits,
        recall={k: point[f"recall@{k}"] for k in ks},
        mrr=point["mrr"],
        ndcg={k: point[f"ndcg@{k}"] for k in ks},
        ci=bootstrap(n, figures, config) if config else {},
    )


def summarize(
    ranks: Iterable[QuestionRanks],
    *,
    ks: Sequence[int] = KS,
    cutoff: int | None = None,
    bootstrap_config: BootstrapConfig | None = None,
    by_kind: bool = True,
) -> RetrievalSummary:
    """The metrics over one question set searched against one target.

    Args:
        ranks: One entry per question, all searched to the same depth
        ks: The k to report; those above the effective depth are dropped
        cutoff: Count only ranks up to this position, e.g. ``context_docs``
            for "shown to the model" against the depth's "found"
        bootstrap_config: Draw intervals when given
        by_kind: Add the per-kind breakdown

    Raises:
        ValueError: a question appears twice, or depths differ
    """
    rows = list(ranks)
    _check_ids(rows)
    depth = _common_depth(rows)
    if cutoff is not None:
        if cutoff < 1:
            raise ValueError(f"cutoff must be positive, got {cutoff}")
        depth = min(depth, cutoff)
    if any(k < 1 for k in ks):
        raise ValueError(f"k must be positive: {list(ks)}")
    reported = tuple(sorted({k for k in ks if k <= depth}))

    scored = [r for r in rows if not r.control]
    statuses = Counter(r.status for r in scored)
    excluded = {
        s.value: statuses[s]
        for s in Status
        if s not in (Status.MEASURED, Status.SEARCH_ERROR) and statuses[s]
    }
    measured = [r for r in scored if r.status is Status.MEASURED]

    def view(name: View) -> ViewMetrics:
        firsts = [r.first(name) for r in measured if r.counts_in(name)]
        return _view_metrics(firsts, reported, depth, bootstrap_config)

    kinds: dict[str, RetrievalSummary] = {}
    if by_kind:
        for kind in sorted({r.kind for r in rows}):
            kinds[kind] = summarize(
                [r for r in rows if r.kind == kind],
                ks=ks,
                cutoff=cutoff,
                bootstrap_config=bootstrap_config,
                by_kind=False,
            )

    return RetrievalSummary(
        version=METRICS_VERSION,
        depth=depth,
        ks=reported,
        total=len(rows),
        control=len(rows) - len(scored),
        search_errors=statuses[Status.SEARCH_ERROR],
        excluded=excluded,
        no_passage=sum(1 for r in measured if r.answer_ranks is None),
        by_article=view("article"),
        by_answer=view("answer"),
        by_kind=kinds,
    )


@dataclass(frozen=True)
class PairedComparison:
    """Two variants over the questions both measured.

    Discordant pairs and the McNemar p-value are about the hit at ``k``;
    the difference and its interval are about ``metric`` (A minus B).

    Attributes:
        version: ``METRICS_VERSION``
        questions: Questions in the comparison
        skipped: Questions left out because either side did not measure them
        both: Hit by both
        only_a: Hit by A, missed by B
        only_b: Hit by B, missed by A
        neither: Missed by both
        mcnemar_p: The exact two-sided McNemar p-value
        difference: A minus B on ``metric``; None with no questions
    """

    version: int
    view: View
    metric: Metric
    k: int
    questions: int
    skipped: int
    both: int
    only_a: int
    only_b: int
    neither: int
    mcnemar_p: float
    difference: Interval | None


def compare_variants(
    a: Iterable[QuestionRanks],
    b: Iterable[QuestionRanks],
    *,
    view: View = "article",
    k: int = 5,
    metric: Metric = "recall",
    cutoff: int | None = None,
    bootstrap_config: BootstrapConfig | None = None,
) -> PairedComparison:
    """Variant A against variant B on the same questions, paired by id.

    Only questions both variants measured in ``view`` are compared: a search
    error or an exclusion on either side drops the pair, never counts as a
    miss.

    Args:
        cutoff: Count only ranks up to this position on both sides
        bootstrap_config: The interval of the difference resamples questions,
            keeping each pair together; the default config when None
    """
    left = list(a)
    right = list(b)
    _check_ids(left)
    _check_ids(right)
    depth = min(_common_depth(left), _common_depth(right))
    if cutoff is not None:
        depth = min(depth, cutoff)
    if not 1 <= k <= depth:
        raise ValueError(f"k={k} is outside the depth both variants share ({depth})")

    by_id = {r.question_id: r for r in right}
    pairs: list[tuple[int | None, int | None]] = []
    ids = {r.question_id for r in left} | set(by_id)
    for row in left:
        other = by_id.get(row.question_id)
        if other is not None and row.counts_in(view) and other.counts_in(view):
            pairs.append((row.first(view), other.first(view)))

    def hit(rank: int | None) -> bool:
        return rank is not None and rank <= k

    table = Counter((hit(x), hit(y)) for x, y in pairs)
    only_a = table[True, False]
    only_b = table[False, True]

    diffs = [
        question_value(_within(x, depth), metric, _cap(metric, k, depth))
        - question_value(_within(y, depth), metric, _cap(metric, k, depth))
        for x, y in pairs
    ]

    def mean(sample: Sequence[int]) -> dict[str, float]:
        return {"diff": sum(diffs[i] for i in sample) / len(sample)}

    config = bootstrap_config or BootstrapConfig()
    interval = bootstrap(len(diffs), mean, config).get("diff")
    return PairedComparison(
        version=METRICS_VERSION,
        view=view,
        metric=metric,
        k=k,
        questions=len(pairs),
        skipped=len(ids) - len(pairs),
        both=table[True, True],
        only_a=only_a,
        only_b=only_b,
        neither=table[False, False],
        mcnemar_p=mcnemar_exact(only_a, only_b),
        difference=interval,
    )


def _within(rank: int | None, depth: int) -> int | None:
    return rank if rank is not None and rank <= depth else None


def _cap(metric: Metric, k: int, depth: int) -> int:
    # MRR is taken over the whole depth, as in ``summarize``; the others at k.
    return depth if metric == "mrr" else k
