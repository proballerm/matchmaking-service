"""Times the original and the rating-indexed matcher on identical snapshots.

No Redis and no clients are involved: claims always succeed immediately, so the
numbers isolate the search itself. Run with ``python -m benchmark.algorithm_scaling``.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List

from benchmark.legacy_matcher import LegacyMatchmaker
from core.matcher import Matchmaker
from core.models import QueueEntry

SIZES = (100, 500, 1_000, 5_000, 10_000)
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
THRESHOLD = 100.0


class SnapshotQueue:
    """A queue whose own cost per claim does not grow with its size."""

    def __init__(self, entries: List[QueueEntry]) -> None:
        self._entries = {entry.player_id: entry for entry in entries}

    def get_entries(self) -> List[QueueEntry]:
        return list(self._entries.values())

    def claim_players(self, player_ids: List[str]) -> bool:
        for player_id in player_ids:
            del self._entries[player_id]
        return True


def _entries(ratings: List[float], waited: float) -> List[QueueEntry]:
    joined = NOW - timedelta(seconds=waited)
    return [
        QueueEntry(f"p{index}", rating, joined + timedelta(microseconds=index))
        for index, rating in enumerate(ratings)
    ]


def crowded(size: int) -> List[QueueEntry]:
    """A burst of new players, rated like the load test. Nearly all can match."""
    rng = random.Random(size)
    return _entries([rng.uniform(800, 1800) for _ in range(size)], waited=1)


def unmatchable(size: int) -> List[QueueEntry]:
    """Worst case: everyone is further apart than the threshold."""
    ratings = [index * THRESHOLD * 1.5 for index in range(size)]
    random.Random(size).shuffle(ratings)
    return _entries(ratings, waited=1)


def overdue(size: int) -> List[QueueEntry]:
    """A backlog in which every player has passed the 20-second limit."""
    rng = random.Random(size)
    return _entries([rng.uniform(800, 1800) for _ in range(size)], waited=30)


SCENARIOS: Dict[str, Callable[[int], List[QueueEntry]]] = {
    "crowded": crowded,
    "unmatchable": unmatchable,
    "overdue": overdue,
}
MATCHERS = {"original": LegacyMatchmaker, "indexed": Matchmaker}


def _run(scenario: str, entries: List[QueueEntry], matcher: Any):
    queue = SnapshotQueue(entries)
    if scenario == "overdue":
        return matcher.enforce_sla(queue, NOW)
    return matcher.try_form_matches(queue)


def measure(scenario: str, size: int, algorithm: str, repeats: int) -> Dict[str, Any]:
    entries = SCENARIOS[scenario](size)
    ratings = {entry.player_id: entry.rating for entry in entries}

    timings = []
    for _ in range(repeats):
        matcher = MATCHERS[algorithm](base_threshold=THRESHOLD)
        started = time.perf_counter()
        matches = _run(scenario, entries, matcher)
        timings.append(time.perf_counter() - started)

    # Tracing slows execution down, so memory gets a run of its own.
    tracemalloc.start()
    _run(scenario, entries, MATCHERS[algorithm](base_threshold=THRESHOLD))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()

    pairs = [tuple(match.player_ids) for match in matches]
    gaps = [abs(ratings[a] - ratings[b]) for a, b in pairs]
    return {
        "scenario": scenario,
        "players": size,
        "algorithm": algorithm,
        "median_ms": statistics.median(timings) * 1000,
        "min_ms": min(timings) * 1000,
        "max_ms": max(timings) * 1000,
        "comparisons": matcher.comparisons,
        "peak_memory_kib": peak / 1024,
        "matches": len(pairs),
        "average_rating_difference": statistics.fmean(gaps) if gaps else None,
        "pairs": pairs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()

    results = []
    for scenario in SCENARIOS:
        for size in SIZES:
            original, indexed = (
                measure(scenario, size, algorithm, args.repeats) for algorithm in MATCHERS
            )
            if original.pop("pairs") != indexed.pop("pairs"):
                raise SystemExit(f"{scenario} with {size} players: the pairings differ")
            results += [original, indexed]
            print(
                f"{scenario:12} {size:6} players  "
                f"{original['median_ms']:10.2f} ms -> {indexed['median_ms']:8.2f} ms  "
                f"{original['comparisons']:11} -> {indexed['comparisons']:7} comparisons"
            )
    args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
