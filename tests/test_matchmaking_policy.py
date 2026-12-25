from datetime import datetime, timedelta, timezone

import pytest

from core.engine import MatchmakingEngine
from core.matcher import Matchmaker
from core.queue import MatchmakingQueue

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


class UnclaimableQueue(MatchmakingQueue):
    """Lists players that can never be claimed, as an inconsistent store would."""

    def __init__(self, unclaimable=None):
        super().__init__()
        self.unclaimable = unclaimable
        self.claim_attempts = 0

    def claim_players(self, player_ids):
        self.claim_attempts += 1
        if self.unclaimable is None or self.unclaimable & set(player_ids):
            return False
        return super().claim_players(player_ids)


def engine_with(ratings, queue=None, **matchmaker_options) -> MatchmakingEngine:
    engine = MatchmakingEngine(
        matchmaker=Matchmaker(**matchmaker_options), queue=queue, now_fn=lambda: at(0)
    )
    for index, rating in enumerate(ratings):
        assert engine.enqueue_player(f"p{index}", rating, at(index / 1000))
    return engine


# --- 20-second escalation ---------------------------------------------------


def test_escalation_stops_when_every_claim_fails():
    queue = UnclaimableQueue()
    engine = engine_with([0, 1000, 2000, 3000], queue=queue, max_failed_claims=3)

    assert engine.run_matchmaking_once(at(30)) == []
    assert queue.claim_attempts <= 3
    assert engine.get_metrics()["failed_claims"] == queue.claim_attempts


def test_escalation_skips_an_unclaimable_pair_and_serves_the_rest():
    queue = UnclaimableQueue(unclaimable={"p0"})
    engine = engine_with([1000, 2000, 4000, 7000], queue=queue)

    matches = engine.run_matchmaking_once(at(30))

    assert [match.player_ids for match in matches] == [("p2", "p3")]


def test_threshold_pass_bounds_failed_claims():
    queue = UnclaimableQueue()
    engine = engine_with([1000] * 100, queue=queue, max_failed_claims=4)

    engine.run_matchmaking_once(at(1))

    assert queue.claim_attempts == 4


def test_single_overdue_player_stays_queued_and_is_reported():
    engine = engine_with([1000])

    assert engine.run_matchmaking_once(at(60)) == []

    metrics = engine.get_metrics(at(60))
    assert metrics["queue_depth"] == 1.0
    assert metrics["overdue_waiting"] == 1.0


def test_odd_queue_leaves_exactly_one_player():
    engine = engine_with([1000, 1500, 2000, 2500, 3000])

    matches = engine.run_matchmaking_once(at(30))

    assert len(matches) == 2
    assert len({player for match in matches for player in match.player_ids}) == 4
    assert engine.get_metrics()["queue_depth"] == 1.0


def test_extreme_ratings_wait_for_the_escalation_limit():
    engine = engine_with([0, 1_000_000])

    assert engine.run_matchmaking_once(at(19.9)) == []
    (match,) = engine.run_matchmaking_once(at(20.1))
    assert match.sla_forced is True
    assert match.rating_diff == 1_000_000


def test_escalation_picks_the_closest_available_rating():
    engine = engine_with([1000, 5000, 1300, 700])

    first, second = engine.run_matchmaking_once(at(30))

    assert first.player_ids == ("p0", "p2")
    assert second.player_ids == ("p1", "p3")


def test_late_match_is_attributed_to_a_missing_opponent():
    engine = engine_with([1000])
    engine.enqueue_player("late-opponent", 1000, at(40))

    assert len(engine.run_matchmaking_once(at(41))) == 1

    metrics = engine.get_metrics()
    assert metrics["late_no_opponent"] == 1.0
    assert metrics["late_processing"] == 0.0


def test_late_match_is_attributed_to_processing_when_an_opponent_was_waiting():
    engine = engine_with([1000, 1500])

    assert len(engine.run_matchmaking_once(at(25))) == 1

    metrics = engine.get_metrics()
    assert metrics["late_no_opponent"] == 0.0
    assert metrics["late_processing"] == 2.0


# --- rating threshold policies ----------------------------------------------


def test_adaptive_threshold_never_leaves_its_limits():
    engine = engine_with([])
    for step in range(20):
        engine.enqueue_player(f"a{step}", 1000, at(step * 100))
        engine.enqueue_player(f"b{step}", 1000, at(step * 100))
        engine.run_matchmaking_once(at(step * 100))
    assert engine.get_metrics()["current_threshold"] == 50.0

    for step in range(20, 40):
        engine.enqueue_player(f"a{step}", 1000, at(step * 100))
        engine.enqueue_player(f"b{step}", 1000, at(step * 100))
        engine.run_matchmaking_once(at(step * 100 + 60))
    assert engine.get_metrics()["current_threshold"] == 400.0


def test_fixed_policy_never_changes_its_threshold():
    engine = engine_with([1000, 1000], policy="fixed")

    engine.run_matchmaking_once(at(15))

    assert engine.get_metrics()["current_threshold"] == 100.0


def test_time_expansion_widens_with_each_players_own_wait():
    engine = engine_with([1000, 1200], policy="time_expansion")

    assert engine.run_matchmaking_once(at(6)) == []
    (match,) = engine.run_matchmaking_once(at(7))
    assert match.sla_forced is False
    assert match.threshold_at_match == pytest.approx(205.0)


def test_time_expansion_is_capped_at_the_maximum():
    matchmaker = Matchmaker(policy="time_expansion")

    assert matchmaker.threshold_for(at(0), at(0)) == 100.0
    assert matchmaker.threshold_for(at(0), at(500)) == 400.0


def test_unknown_policy_is_rejected():
    with pytest.raises(ValueError, match="unknown policy"):
        Matchmaker(policy="magic")
