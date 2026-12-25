"""Compares the threshold policies on identical seeded arrivals.

Run with ``python -m benchmark.compare_policies --output FILE``.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, Dict, List

from simulation.policies import POPULATIONS, arrivals_for, simulate

# The order the report uses.
POLICIES = ("fixed", "adaptive", "time_expansion")


def percentile(values: List[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def interval(values: List[float]) -> float:
    """Half-width of a 95% interval for the mean, treating each seed as one sample."""
    return 1.96 * statistics.stdev(values) / math.sqrt(len(values))


def evaluate(case: tuple, seeds: int) -> Dict[str, Any]:
    population, policy = case
    runs = [simulate(arrivals_for(population, seed), policy) for seed in range(seeds)]
    waits = [wait for run in runs for wait in run.waits]
    gaps = [gap for run in runs for gap in run.rating_gaps]
    return {
        "population": population,
        "policy": policy,
        "seeds": seeds,
        "matches": len(gaps),
        "average_wait_s": statistics.fmean(waits),
        "average_wait_ci95": interval([statistics.fmean(run.waits) for run in runs]),
        "p95_wait_s": percentile(waits, 0.95),
        "average_rating_gap": statistics.fmean(gaps),
        "average_rating_gap_ci95": interval([statistics.fmean(run.rating_gaps) for run in runs]),
        "p95_rating_gap": percentile(gaps, 0.95),
        "forced_match_rate": sum(run.forced_matches for run in runs) / len(gaps),
        "unmatched_players": sum(run.unmatched for run in runs),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seeds", type=int, default=30)
    args = parser.parse_args()

    cases = [(population, policy) for population in POPULATIONS for policy in POLICIES]
    with ProcessPoolExecutor() as pool:
        results = list(pool.map(partial(evaluate, seeds=args.seeds), cases))

    for row in results:
        print(
            f"{row['population']:17} {row['policy']:15} wait {row['average_wait_s']:5.2f}s "
            f"p95 {row['p95_wait_s']:5.1f}s  gap {row['average_rating_gap']:6.1f}  "
            f"forced {row['forced_match_rate']:6.2%}  unmatched {row['unmatched_players']}"
        )
    args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
