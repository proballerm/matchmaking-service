"""Times whole matchmaking cycles against a real Redis.

Uses only the engine's public API, so ``--src`` can point at the ``src`` folder of
another checkout to compare versions:

    python benchmark/redis_cycle.py --src ../old-checkout/src --output old.json
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

NAMESPACE = "cycle-benchmark"
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--src", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    parser.add_argument("--redis-url", default="redis://localhost:6379/0")
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 500, 1000, 5000])
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    sys.path.insert(0, str(args.src.resolve()))
    from core.engine import MatchmakingEngine
    from core.match_store import RedisMatchStore
    from core.redis_queue import RedisMatchmakingQueue
    from core.state_store import RedisStateStore

    queue = RedisMatchmakingQueue.from_url(args.redis_url, namespace=NAMESPACE)
    client = queue.client

    def clear() -> None:
        keys = list(client.scan_iter(f"{NAMESPACE}:*", count=1000))
        if keys:
            client.delete(*keys)

    results = []
    for scenario, waited in (("crowded", 1), ("overdue", 30)):
        for size in args.sizes:
            timings, matches = [], 0
            for repeat in range(args.repeats):
                clear()
                engine = MatchmakingEngine(
                    queue=queue,
                    match_store=RedisMatchStore(client, namespace=NAMESPACE),
                    state_store=RedisStateStore(client, namespace=NAMESPACE),
                )
                # Ratings 500 apart leave every overdue player to the escalation.
                rng = random.Random(repeat)
                ratings = [rng.uniform(800, 1800) for _ in range(size)]
                if scenario == "overdue":
                    ratings = [index * 500.0 for index in range(size)]
                    rng.shuffle(ratings)
                for index, rating in enumerate(ratings):
                    joined = NOW - timedelta(seconds=waited) + timedelta(microseconds=index)
                    queue.add_player(f"p{index}", rating, joined)

                started = time.perf_counter()
                matches = len(engine.run_matchmaking_once(NOW))
                timings.append((time.perf_counter() - started) * 1000)
            results.append({
                "scenario": scenario,
                "players": size,
                "median_ms": statistics.median(timings),
                "min_ms": min(timings),
                "max_ms": max(timings),
                "matches": matches,
            })
            print(f"{scenario:8} {size:6} players {statistics.median(timings):10.1f} ms")
    clear()
    args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
