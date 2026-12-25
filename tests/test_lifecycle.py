import csv
from datetime import datetime, timedelta, timezone

import pytest

from loadtest.lifecycle import LifecycleRecorder

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.elapsed = 0.0

    def perf(self):
        return 500.0 + self.elapsed

    def wall(self):
        return START + timedelta(seconds=self.elapsed)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def recorder(clock):
    return LifecycleRecorder(perf_counter=clock.perf, wall_clock=clock.wall)


def match(match_id, created_after, players=("a", "b"), ratings=(1000, 1040), forced=False):
    return {
        "match_id": match_id,
        "player_ids": list(players),
        "player_ratings": list(ratings),
        "created_at": (START + timedelta(seconds=created_after)).isoformat(),
        "rating_diff": abs(ratings[0] - ratings[1]),
        "sla_forced": forced,
    }


def test_wait_is_split_into_queueing_and_discovery(recorder, clock):
    session = recorder.accepted("a", 1000)
    clock.elapsed = 5.0
    recorder.discovered(session, [match("m1", created_after=4.0)])
    recorder.acknowledged(session, True)

    summary = recorder.summary()

    assert summary["queue_wait_s"]["p95"] == pytest.approx(5.0)
    assert summary["server_wait_s"]["p95"] == pytest.approx(4.0)
    assert summary["discovery_delay_s"]["p95"] == pytest.approx(1.0)
    assert summary["acknowledged"] == 1
    assert session.opponent_rating == 1040


def test_players_who_never_get_a_match_lower_the_completion_rate(recorder, clock):
    recorder.discovered(recorder.accepted("a", 1000), [match("m1", 0)])
    recorder.timed_out(recorder.accepted("b", 1000))
    recorder.accepted("still-waiting", 1000)

    summary = recorder.summary()

    assert summary["completion_rate"] == 0.5
    assert summary["timeout_rate"] == 0.5
    assert summary["still_waiting_at_end"] == 1


def test_a_run_without_matches_has_zero_completion(recorder):
    recorder.accepted("a", 1000)

    assert recorder.summary()["matches"] == 0
    assert recorder.summary()["completion_rate"] == 0.0


def test_match_quality_counts_each_match_once(recorder, clock):
    shared = match("m1", 0, forced=True)
    recorder.discovered(recorder.accepted("a", 1000), [shared])
    recorder.discovered(recorder.accepted("b", 1040), [shared])
    recorder.discovered(recorder.accepted("c", 1000), [match("m2", 0, ("c", "d"), (1000, 1020))])
    clock.elapsed = 10.0

    summary = recorder.summary()

    assert summary["matches"] == 2
    assert summary["matches_per_second"] == pytest.approx(0.2)
    assert summary["average_rating_difference"] == 30.0
    assert summary["forced_match_rate"] == 0.5


def test_second_distinct_match_is_a_duplicate_but_a_repeat_poll_is_not(recorder):
    session = recorder.accepted("a", 1000)
    recorder.discovered(session, [match("m1", 0)])
    recorder.discovered(session, [match("m1", 0)])
    assert recorder.summary()["duplicate_assignments"] == 0

    recorder.discovered(session, [match("m1", 0), match("m2", 0)])
    assert recorder.summary()["duplicate_assignments"] == 1


def test_players_csv_has_one_row_per_player(recorder, tmp_path):
    recorder.discovered(recorder.accepted("a", 1000), [match("m1", 0)])
    recorder.timed_out(recorder.accepted("b", 1100))

    path = tmp_path / "players.csv"
    recorder.write_players_csv(path)

    rows = list(csv.DictReader(path.open()))
    assert [(row["player_id"], row["outcome"]) for row in rows] == [
        ("a", "matched"),
        ("b", "timed_out"),
    ]
