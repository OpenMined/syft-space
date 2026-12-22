"""How sure a lift is: a 95% interval for the difference of two paired rates.

Each question is asked twice, alone and with the data, so the two rates of a
lift are paired: the same questions on both sides. An interval for two
independent rates would be too wide; this one uses the pairing.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import NamedTuple

# Two-sided 95%.
Z = 1.959963984540054

# The keys ``run_view._count_arms`` keeps per breakdown row: questions graded
# in both arms, by which arms got them right.
BOTH = "pair_both"
ONLY_ALONE = "pair_only_alone"
ONLY_WITH = "pair_only_with"
NEITHER = "pair_neither"
PAIR_KEYS = (BOTH, ONLY_ALONE, ONLY_WITH, NEITHER)


class Interval(NamedTuple):
    low: float
    high: float


def wilson(successes: int, n: int, z: float = Z) -> Interval:
    """Wilson's score interval for one proportion."""
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return Interval(max(centre - half, 0.0), min(centre + half, 1.0))


def paired_difference(
    both: int, only_with: int, only_alone: int, neither: int, z: float = Z
) -> Interval | None:
    """Newcombe's hybrid score interval for a difference of paired proportions.

    Method 10 of Newcombe, "Improved confidence intervals for the difference
    between binomial proportions based on paired data", Statistics in
    Medicine 17 (1998) 2635-2650: Wilson intervals without continuity
    correction, Newcombe's corrected correlation. It keeps close to the
    nominal coverage at small n and never leaves [-1, 1].

    With n = both + only_with + only_alone + neither, p1 = (both + only_with)/n
    (right with the data), p2 = (both + only_alone)/n (right alone) and
    (l1, u1), (l2, u2) their Wilson intervals. B = both*neither -
    only_with*only_alone, shrunk towards 0: C = B - n/2 when B > n/2, 0 when
    0 <= B <= n/2, B when B < 0; phi = C / sqrt of the product of the table's
    four margins, 0 when a margin is empty. Then, with d = p1 - p2:

        low  = d - sqrt((p1-l1)^2 - 2*phi*(p1-l1)*(u2-p2) + (u2-p2)^2)
        high = d + sqrt((u1-p1)^2 - 2*phi*(u1-p1)*(p2-l2) + (p2-l2)^2)

    None when no question was graded in both arms.
    """
    n = both + only_with + only_alone + neither
    if n <= 0:
        return None
    p1 = (both + only_with) / n
    p2 = (both + only_alone) / n
    l1, u1 = wilson(both + only_with, n, z)
    l2, u2 = wilson(both + only_alone, n, z)
    margins = (
        (both + only_with)
        * (only_alone + neither)
        * (both + only_alone)
        * (only_with + neither)
    )
    phi = (
        _corrected(both * neither - only_with * only_alone, n) / math.sqrt(margins)
        if margins
        else 0.0
    )
    d = p1 - p2
    below = (p1 - l1) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2
    above = (u1 - p1) ** 2 - 2 * phi * (u1 - p1) * (p2 - l2) + (p2 - l2) ** 2
    return Interval(
        max(d - math.sqrt(max(below, 0.0)), -1.0),
        min(d + math.sqrt(max(above, 0.0)), 1.0),
    )


def _corrected(b: float, n: int) -> float:
    """Newcombe's correction of the table's cross-product difference."""
    if b > n / 2:
        return b - n / 2
    return min(b, 0.0)


def lift_range(counts: Mapping[str, int]) -> dict[str, int | None]:
    """``lift_low`` and ``lift_high`` in whole points, like ``lift``, from a
    row's paired counts (``PAIR_KEYS``); None when nothing is paired.

    Only questions graded in both arms enter, so the range can sit a little
    off a lift whose rates also hold answers graded in one arm only.
    """
    interval = paired_difference(
        counts.get(BOTH, 0),
        counts.get(ONLY_WITH, 0),
        counts.get(ONLY_ALONE, 0),
        counts.get(NEITHER, 0),
    )
    if interval is None:
        return {"lift_low": None, "lift_high": None}
    return {
        "lift_low": round(interval.low * 100),
        "lift_high": round(interval.high * 100),
    }
