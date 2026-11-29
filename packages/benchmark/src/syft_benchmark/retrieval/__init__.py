"""Retrieval quality: one versioned calculation of Recall@k, MRR and nDCG@k."""

from syft_benchmark.retrieval.arm_c import ArmCRecord, ranks_from_arm_c
from syft_benchmark.retrieval.matching import MatchRule, normalize_text
from syft_benchmark.retrieval.metrics import (
    KS,
    MAX_DEPTH,
    METRICS_VERSION,
    Gold,
    PairedComparison,
    QuestionRanks,
    QuestionSearch,
    RetrievalSummary,
    SearchResult,
    Status,
    ViewMetrics,
    compare_variants,
    found_and_shown,
    rank_question,
    summarize,
)
from syft_benchmark.retrieval.stats import (
    BootstrapConfig,
    Interval,
    bootstrap_mean,
    mcnemar_exact,
)

__all__ = [
    "KS",
    "MAX_DEPTH",
    "METRICS_VERSION",
    "ArmCRecord",
    "BootstrapConfig",
    "Gold",
    "Interval",
    "MatchRule",
    "PairedComparison",
    "QuestionRanks",
    "QuestionSearch",
    "RetrievalSummary",
    "SearchResult",
    "Status",
    "ViewMetrics",
    "bootstrap_mean",
    "compare_variants",
    "found_and_shown",
    "mcnemar_exact",
    "normalize_text",
    "rank_question",
    "ranks_from_arm_c",
    "summarize",
]
