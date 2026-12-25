"""Replays identical arrivals through each threshold policy.

This drives the real MatchmakingEngine with a simulated clock, so the results
describe the service's own code rather than a model of it.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Sequence

from core.engine import MatchmakingEngine
from core.matcher import Matchmaker

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
ARRIVAL_SECONDS = 600
# Long enough after the last arrival for every overdue player to be escalated.
DRAIN_SECONDS = 30


@dataclass(frozen=True)
class Arrival:
    at: float
    rating: float


@dataclass
class PolicyResult:
    waits: List[float] = field(default_factory=list)
    rating_gaps: List[float] = field(default_factory=list)
    forced_matches: int = 0
    unmatched: int = 0


def _steady(rng: random.Random, per_second: float, rating: Callable[[], float]) -> List[Arrival]:
    arrivals, now = [], rng.expovariate(per_second)
    while now < ARRIVAL_SECONDS:
        arrivals.append(Arrival(now, max(0.0, rating())))
        now += rng.expovariate(per_second)
    return arrivals


def _uniform(rng: random.Random) -> List[Arrival]:
    return _steady(rng, 2.0, lambda: rng.uniform(800, 1800))


def _concentrated(rng: random.Random) -> List[Arrival]:
    return _steady(rng, 2.0, lambda: rng.gauss(1200, 100))


def _skilled_minority(rng: random.Random) -> List[Arrival]:
    def rating() -> float:
        return rng.gauss(2200, 100) if rng.random() < 0.05 else rng.gauss(1200, 150)

    return _steady(rng, 2.0, rating)


def _spikes(rng: random.Random) -> List[Arrival]:
    arrivals = _steady(rng, 0.5, lambda: rng.uniform(800, 1800))
    for spike in range(60, ARRIVAL_SECONDS, 120):
        arrivals += [
            Arrival(spike + rng.uniform(0, 5), rng.uniform(800, 1800)) for _ in range(100)
        ]
    return sorted(arrivals, key=lambda arrival: arrival.at)


def _low_population(rng: random.Random) -> List[Arrival]:
    return _steady(rng, 0.1, lambda: rng.uniform(800, 1800))


POPULATIONS: Dict[str, Callable[[random.Random], List[Arrival]]] = {
    "uniform": _uniform,
    "concentrated": _concentrated,
    "skilled_minority": _skilled_minority,
    "spikes": _spikes,
    "low_population": _low_population,
}


def arrivals_for(population: str, seed: int) -> List[Arrival]:
    return POPULATIONS[population](random.Random(f"{population}-{seed}"))


def simulate(
    arrivals: Sequence[Arrival],
    policy: str,
    duration: int = ARRIVAL_SECONDS + DRAIN_SECONDS,
) -> PolicyResult:
    """Run one matchmaking tick per simulated second."""
    engine = MatchmakingEngine(matchmaker=Matchmaker(policy=policy))
    joined = {f"p{index}": arrival.at for index, arrival in enumerate(arrivals)}
    waiting = iter(enumerate(arrivals))
    upcoming = next(waiting, None)
    result = PolicyResult()

    for second in range(duration + 1):
        while upcoming is not None and upcoming[1].at <= second:
            index, arrival = upcoming
            engine.enqueue_player(
                f"p{index}", arrival.rating, START + timedelta(seconds=arrival.at)
            )
            upcoming = next(waiting, None)

        for match in engine.run_matchmaking_once(START + timedelta(seconds=second)):
            result.waits += [second - joined[player] for player in match.player_ids]
            result.rating_gaps.append(match.rating_diff)
            result.forced_matches += match.sla_forced

    result.unmatched = len(arrivals) - len(result.waits)
    return result
