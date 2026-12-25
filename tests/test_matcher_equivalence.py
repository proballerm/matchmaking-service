"""The indexed matcher must make exactly the pairings the original scan made."""

import random
from datetime import datetime, timedelta, timezone

import pytest

from benchmark.legacy_matcher import LegacyMatchmaker
from core.matcher import Matchmaker
from core.queue import MatchmakingQueue

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def snapshot(ratings, spacing=0.01):
    queue = MatchmakingQueue()
    for index, rating in enumerate(ratings):
        queue.add_player(f"p{index}", rating, START + timedelta(seconds=index * spacing))
    return queue


def rating_sets():
    for seed in range(12):
        rng = random.Random(seed)
        yield [rng.uniform(800, 1800) for _ in range(151)]
        yield [float(rng.randint(800, 1800)) for _ in range(150)]
        yield [rng.gauss(1200, 60) for _ in range(150)]
        yield [rng.uniform(0, 100_000) for _ in range(150)]
        # Many ties, and gaps that land exactly on the threshold.
        yield [float(rng.randrange(0, 2000, 50)) for _ in range(150)]
    yield []
    yield [1000.0]


@pytest.mark.parametrize("threshold", [0.0, 50.0, 100.0, 133.7, 400.0])
def test_threshold_pass_matches_the_original(threshold):
    for ratings in rating_sets():
        pairs = []
        for matcher in (LegacyMatchmaker(), Matchmaker()):
            matcher.current_threshold = threshold
            matches = matcher.try_form_matches(snapshot(ratings))
            pairs.append([match.player_ids for match in matches])
        assert pairs[0] == pairs[1]


@pytest.mark.parametrize("elapsed", [0.0, 20.5, 60.0])
def test_escalation_pass_matches_the_original(elapsed):
    now = START + timedelta(seconds=elapsed)
    for ratings in rating_sets():
        pairs = [
            [match.player_ids for match in matcher.enforce_sla(snapshot(ratings), now)]
            for matcher in (LegacyMatchmaker(), Matchmaker())
        ]
        assert pairs[0] == pairs[1]


def test_index_needs_far_fewer_comparisons_when_the_queue_is_sparse():
    ratings = [index * 150.0 for index in range(1000)]
    random.Random(1).shuffle(ratings)
    legacy, indexed = LegacyMatchmaker(), Matchmaker()

    assert legacy.try_form_matches(snapshot(ratings)) == []
    assert indexed.try_form_matches(snapshot(ratings)) == []

    assert legacy.comparisons == 1000 * 999 / 2
    assert indexed.comparisons < 5000
