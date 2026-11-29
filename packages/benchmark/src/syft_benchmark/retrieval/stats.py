"""Bootstrap intervals over questions and the exact McNemar test.

Stdlib only: a few hundred questions times a few thousand resamples is well
within reach, and the resampling stays reproducible from a seed alone.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class BootstrapConfig:
    """How intervals are drawn.

    Attributes:
        resamples: How many resamples of the questions, with replacement
        confidence: The interval's coverage, e.g. 0.95
        seed: The seed of the resampling, so a report can be reproduced
    """

    resamples: int = 2000
    confidence: float = 0.95
    seed: int = 0

    def __post_init__(self) -> None:
        if self.resamples < 1:
            raise ValueError(f"resamples must be positive, got {self.resamples}")
        if not 0 < self.confidence < 1:
            raise ValueError(f"confidence must be in (0, 1), got {self.confidence}")


@dataclass(frozen=True)
class Interval:
    """A point estimate with its percentile bootstrap interval."""

    estimate: float
    low: float
    high: float


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """The ``q`` quantile (0..1) by linear interpolation between order statistics.

    The same definition as Hyndman and Fan's type 7 (numpy's default).
    """
    if not sorted_values:
        raise ValueError("no values")
    h = (len(sorted_values) - 1) * q
    lo = math.floor(h)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (h - lo) * (sorted_values[hi] - sorted_values[lo])


def bootstrap(
    size: int,
    statistic: Callable[[Sequence[int]], Mapping[str, float]],
    config: BootstrapConfig,
) -> dict[str, Interval]:
    """Percentile intervals of several statistics over one set of resamples.

    Every statistic sees the same resampled questions, so intervals of related
    figures (Recall@1 and Recall@5) come from the same draws.

    Args:
        size: How many questions there are
        statistic: Named figures computed from a list of question indices
        config: Resamples, coverage and seed

    Returns:
        One interval per name ``statistic`` returns; empty when ``size`` is 0.
    """
    if size == 0:
        return {}
    estimate = statistic(range(size))
    rng = random.Random(config.seed)
    population = range(size)
    draws: dict[str, list[float]] = {name: [] for name in estimate}
    for _ in range(config.resamples):
        sample = rng.choices(population, k=size)
        for name, value in statistic(sample).items():
            draws[name].append(value)
    tail = (1 - config.confidence) / 2
    out: dict[str, Interval] = {}
    for name, values in draws.items():
        values.sort()
        out[name] = Interval(
            estimate=estimate[name],
            low=percentile(values, tail),
            high=percentile(values, 1 - tail),
        )
    return out


def bootstrap_mean(values: Sequence[float], config: BootstrapConfig) -> Interval | None:
    """The mean of per-question values with its interval; None when empty."""
    if not values:
        return None

    def mean(sample: Sequence[int]) -> dict[str, float]:
        return {"mean": sum(values[i] for i in sample) / len(sample)}

    return bootstrap(len(values), mean, config)["mean"]


def mcnemar_exact(only_a: int, only_b: int) -> float:
    """The two-sided exact McNemar p-value from the discordant pairs.

    Under the null each discordant question falls either way with probability
    one half, so the count on one side is Binomial(n, 1/2), n = only_a + only_b.
    The p-value is twice the smaller tail, capped at 1; 1 when n is 0.
    """
    if only_a < 0 or only_b < 0:
        raise ValueError("counts must not be negative")
    n = only_a + only_b
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(only_a, only_b) + 1))
    return float(min(Fraction(1), Fraction(2 * tail, 2**n)))
