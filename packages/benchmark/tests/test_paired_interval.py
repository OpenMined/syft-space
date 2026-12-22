"""The lift's likely range: Newcombe's hybrid score interval for paired rates."""

from __future__ import annotations

import math

import pytest

from syft_benchmark.report.paired_interval import (
    BOTH,
    NEITHER,
    ONLY_ALONE,
    ONLY_WITH,
    Z,
    lift_range,
    paired_difference,
    wilson,
)


def test_the_published_example() -> None:
    """The table (1, 1, 7, 12) of Fagerland, Lydersen and Laake (2014), as the
    R package ratesci's paired-contrasts vignette works it with Newcombe's
    hybrid score interval (moverpairci, type "wilson", corc = TRUE):
    -0.5069 to -0.0256."""
    got = paired_difference(both=1, only_with=1, only_alone=7, neither=12)
    assert got is not None
    assert (round(got.low, 4), round(got.high, 4)) == (-0.5069, -0.0256)


def test_one_question_fixed_by_hand() -> None:
    """n = 1, right with, wrong alone: p1 = 1, p2 = 0, phi = 0. Wilson for 1 of
    1 starts at 1 / (1 + z^2) and for 0 of 1 ends at z^2 / (1 + z^2), so the
    low end is 1 - sqrt(2) * z^2 / (1 + z^2); the high end is 1."""
    got = paired_difference(both=0, only_with=1, only_alone=0, neither=0)
    assert got is not None
    assert got.low == pytest.approx(1 - math.sqrt(2) * Z**2 / (1 + Z**2))
    assert got.high == pytest.approx(1.0)
    assert wilson(1, 1).low == pytest.approx(1 / (1 + Z**2))


def test_a_swap_mirrors_the_interval() -> None:
    gain = paired_difference(both=3, only_with=6, only_alone=1, neither=10)
    loss = paired_difference(both=3, only_with=1, only_alone=6, neither=10)
    assert gain is not None and loss is not None
    assert gain.low == pytest.approx(-loss.high)
    assert gain.high == pytest.approx(-loss.low)
    assert gain.low < 0.25 < gain.high


def test_more_questions_narrow_it() -> None:
    small = paired_difference(both=2, only_with=3, only_alone=1, neither=4)
    large = paired_difference(both=20, only_with=30, only_alone=10, neither=40)
    assert small is not None and large is not None
    assert large.high - large.low < small.high - small.low


def test_it_stays_within_the_scale() -> None:
    got = paired_difference(both=0, only_with=40, only_alone=0, neither=0)
    assert got is not None
    assert -1.0 <= got.low <= got.high <= 1.0


def test_nothing_paired_has_no_range() -> None:
    assert paired_difference(0, 0, 0, 0) is None
    assert lift_range({}) == {"lift_low": None, "lift_high": None}


def test_the_range_is_in_whole_points() -> None:
    counts = {BOTH: 1, ONLY_WITH: 1, ONLY_ALONE: 7, NEITHER: 12}
    assert lift_range(counts) == {"lift_low": -51, "lift_high": -3}
