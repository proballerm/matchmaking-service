"""Counts work instead of timing it, so the result does not depend on the machine."""

import pytest

from benchmark.algorithm_scaling import SCENARIOS, measure

SMALL, LARGE = 500, 4000


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_indexed_matcher_does_not_scale_quadratically(scenario):
    small = measure(scenario, SMALL, "indexed", repeats=1)
    large = measure(scenario, LARGE, "indexed", repeats=1)

    # Eight times the players would be 64 times the work if it were quadratic.
    assert large["comparisons"] < 16 * max(small["comparisons"], SMALL)


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_both_matchers_create_the_same_matches(scenario):
    original = measure(scenario, SMALL, "original", repeats=1)
    indexed = measure(scenario, SMALL, "indexed", repeats=1)

    assert indexed["pairs"] == original["pairs"]
    assert indexed["average_rating_difference"] == original["average_rating_difference"]
