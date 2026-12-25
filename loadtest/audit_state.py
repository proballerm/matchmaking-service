"""Checks Redis after a load test for lost or doubly assigned players.

Clients stop polling an id once they acknowledge its match, so a second
assignment made after that is only visible in the server state.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable

from redis import Redis


def audit(
    client: Redis, namespace: str, finished_players: Iterable[str], players_left: int
) -> Dict[str, Any]:
    state = client.hgetall(f"{namespace}:state")
    enqueued = int(state.get("total_enqueues", 0))
    matches = int(state.get("total_matches", 0))
    queued = client.zcard(f"{namespace}:queue")

    with client.pipeline(transaction=False) as pipe:
        for player_id in finished_players:
            pipe.llen(f"{namespace}:player_matches:{player_id}")
        reassigned = sum(length > 0 for length in pipe.execute())

    return {
        "enqueued": enqueued,
        "matches": matches,
        "queued": queued,
        "left_queue": players_left,
        # Below zero means players were matched more often than they queued,
        # above zero means players disappeared.
        "unaccounted_players": enqueued - 2 * matches - queued - players_left,
        "finished_players_with_another_match": reassigned,
        "undelivered_matches": client.hlen(f"{namespace}:matches"),
        "failed_claims": int(state.get("failed_claims", 0)),
        "forced_matches": int(state.get("sla_forced_matches", 0)),
        "late_no_opponent": int(state.get("late_no_opponent", 0)),
        "late_processing": int(state.get("late_processing", 0)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--redis-url", default="redis://localhost:6379/0")
    parser.add_argument("--namespace", default="matchmaking")
    parser.add_argument("--players", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    with args.players.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    finished = [row["player_id"] for row in rows if row["acknowledged"] == "True"]
    left = sum(row["outcome"] == "timed_out" for row in rows)

    client = Redis.from_url(args.redis_url, decode_responses=True)
    result = audit(client, args.namespace, finished, left)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    if result["finished_players_with_another_match"] or result["unaccounted_players"] < 0:
        sys.exit(f"duplicate assignments found: {result}")


if __name__ == "__main__":
    main()
