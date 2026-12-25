from __future__ import annotations

import json
import os
import random
import sys
import uuid
from pathlib import Path

from locust import FastHttpUser, between, events, task

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lifecycle import LifecycleRecorder  # noqa: E402

RATING_MIN = int(os.getenv("LOADTEST_RATING_MIN", "800"))
RATING_MAX = int(os.getenv("LOADTEST_RATING_MAX", "1800"))
MATCH_TIMEOUT_SECONDS = float(os.getenv("LOADTEST_MATCH_TIMEOUT", "60"))
MAX_FAILURE_RATE = float(os.getenv("LOADTEST_MAX_FAILURE_RATE", "0.01"))
MIN_COMPLETION_RATE = float(os.getenv("LOADTEST_MIN_COMPLETION_RATE", "0.99"))

recorder = LifecycleRecorder()


class MatchmakingUser(FastHttpUser):
    """Simulates players who join, poll, acknowledge a match and rejoin."""

    wait_time = between(0.05, 0.25)

    def on_start(self) -> None:
        self.session = None
        self.join_queue()

    def join_queue(self) -> None:
        self.session = None
        player_id = f"load-{uuid.uuid4()}"
        rating = random.randint(RATING_MIN, RATING_MAX)
        with self.client.post(
            "/enqueue",
            json={"player_id": player_id, "rating": rating},
            name="POST /enqueue",
            catch_response=True,
        ) as response:
            if response.status_code == 200:
                self.session = recorder.accepted(player_id, rating)
                response.success()
            else:
                response.failure(f"enqueue failed: {response.status_code}")

    @task(8)
    def poll_for_match(self) -> None:
        if self.session is None:
            self.join_queue()
            return

        matches = self.fetch_matches()
        if not matches and recorder.waited(self.session) > MATCH_TIMEOUT_SECONDS:
            matches = self.leave_queue()
            if not matches:
                recorder.timed_out(self.session)
                self.join_queue()
                return
        if not matches:
            return

        recorder.discovered(self.session, matches)
        # Every match has to be acknowledged, so evaluate them all.
        recorder.acknowledged(
            self.session, all([self.acknowledge(match["match_id"]) for match in matches])
        )
        self.join_queue()

    def fetch_matches(self) -> list:
        with self.client.get(
            f"/players/{self.session.player_id}/matches",
            name="GET /players/:id/matches",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"poll failed: {response.status_code}")
                return []
            response.success()
            return response.json()["matches"]

    def acknowledge(self, match_id: str) -> bool:
        with self.client.post(
            f"/players/{self.session.player_id}/matches/ack",
            json={"match_id": match_id},
            name="POST /players/:id/matches/ack",
            catch_response=True,
        ) as response:
            if response.status_code == 200:
                response.success()
                return True
            response.failure(f"ack failed: {response.status_code}")
            return False

    def leave_queue(self) -> list:
        """Give up waiting. Returns a match that was made just before leaving."""
        with self.client.post(
            "/dequeue",
            json={"player_id": self.session.player_id},
            name="POST /dequeue",
            catch_response=True,
        ) as response:
            if response.status_code == 404:
                response.success()
                return self.fetch_matches()
            if response.status_code == 200:
                response.success()
            else:
                response.failure(f"dequeue failed: {response.status_code}")
            return []

    @task(1)
    def read_metrics(self) -> None:
        self.client.get("/metrics", name="GET /metrics")


def find_problems(failure_rate: float, summary: dict) -> list[str]:
    problems = []
    if failure_rate > MAX_FAILURE_RATE:
        problems.append(f"HTTP failure rate {failure_rate:.2%} is above {MAX_FAILURE_RATE:.2%}")
    if summary["matches"] == 0:
        problems.append("no player received a match")
    elif summary["completion_rate"] < MIN_COMPLETION_RATE:
        problems.append(
            f"completion rate {summary['completion_rate']:.2%} is below {MIN_COMPLETION_RATE:.2%}"
        )
    if summary["duplicate_assignments"]:
        problems.append(f"{summary['duplicate_assignments']} players got more than one match")
    return problems


@events.test_stop.add_listener
def validate_matchmaking(environment, **_kwargs) -> None:
    """Write the player results and fail the run if matchmaking did not work."""
    summary = recorder.summary()

    if prefix := os.getenv("LOADTEST_OUTPUT_PREFIX"):
        Path(f"{prefix}_lifecycle.json").write_text(json.dumps(summary, indent=2) + "\n")
        recorder.write_players_csv(Path(f"{prefix}_players.csv"))

    stats = environment.runner.stats.total
    problems = find_problems(stats.fail_ratio if stats.num_requests else 0.0, summary)
    for problem in problems:
        print(f"BENCHMARK FAILED: {problem}", file=sys.stderr)
    if problems:
        environment.process_exit_code = 1
