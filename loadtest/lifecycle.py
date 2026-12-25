"""Records what happens to each simulated player, separately from HTTP latency."""

from __future__ import annotations

import csv
import math
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set


@dataclass
class PlayerSession:
    """One stay in the queue. A player rejoins under a new id."""

    player_id: str
    rating: float
    accepted_perf: float
    accepted_at: datetime
    outcome: str = "waiting"
    queue_wait_s: Optional[float] = None
    server_wait_s: Optional[float] = None
    discovery_delay_s: Optional[float] = None
    opponent_rating: Optional[float] = None
    rating_difference: Optional[float] = None
    forced: Optional[bool] = None
    acknowledged: Optional[bool] = None
    match_ids: Set[str] = field(default_factory=set)


def percentile(ordered: Sequence[float], fraction: float) -> float:
    """Nearest-rank percentile of an already sorted sequence."""
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def distribution(values: Sequence[Optional[float]]) -> Dict[str, Optional[float]]:
    ordered = sorted(value for value in values if value is not None)
    if not ordered:
        return {"average": None, "p50": None, "p95": None, "p99": None, "max": None}
    return {
        "average": sum(ordered) / len(ordered),
        "p50": percentile(ordered, 0.50),
        "p95": percentile(ordered, 0.95),
        "p99": percentile(ordered, 0.99),
        "max": ordered[-1],
    }


class LifecycleRecorder:
    def __init__(
        self,
        perf_counter: Callable[[], float] = time.perf_counter,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._perf_counter = perf_counter
        self._wall_clock = wall_clock
        self.sessions: List[PlayerSession] = []
        self._matches: Dict[str, Dict[str, Any]] = {}

    def accepted(self, player_id: str, rating: float) -> PlayerSession:
        session = PlayerSession(player_id, rating, self._perf_counter(), self._wall_clock())
        self.sessions.append(session)
        return session

    def waited(self, session: PlayerSession) -> float:
        return self._perf_counter() - session.accepted_perf

    def discovered(self, session: PlayerSession, matches: List[Dict[str, Any]]) -> None:
        """Record a poll that returned at least one match."""
        for match in matches:
            session.match_ids.add(match["match_id"])
            self._matches[match["match_id"]] = match
        if session.outcome == "matched":
            return

        first = matches[0]
        # Wall-clock comparison with the server: only exact on a shared host.
        created_at = datetime.fromisoformat(first["created_at"])
        session.outcome = "matched"
        session.queue_wait_s = self.waited(session)
        session.server_wait_s = (created_at - session.accepted_at).total_seconds()
        session.discovery_delay_s = (self._wall_clock() - created_at).total_seconds()
        session.rating_difference = first["rating_diff"]
        session.forced = first["sla_forced"]
        ratings = first.get("player_ratings")
        if ratings and session.player_id in first["player_ids"]:
            session.opponent_rating = ratings[1 - first["player_ids"].index(session.player_id)]

    def acknowledged(self, session: PlayerSession, succeeded: bool) -> None:
        session.acknowledged = succeeded

    def timed_out(self, session: PlayerSession) -> None:
        session.outcome = "timed_out"

    def summary(self) -> Dict[str, Any]:
        matched = [s for s in self.sessions if s.outcome == "matched"]
        timed_out = [s for s in self.sessions if s.outcome == "timed_out"]
        waiting = [s for s in self.sessions if s.outcome == "waiting"]
        finished = len(matched) + len(timed_out)
        matches = list(self._matches.values())
        elapsed = self.waited(self.sessions[0]) if self.sessions else 0.0

        return {
            "players": len(self.sessions),
            "players_matched": len(matched),
            "players_timed_out": len(timed_out),
            # Cut off by the end of the run, so they count as neither.
            "still_waiting_at_end": len(waiting),
            "longest_unfinished_wait_s": max(map(self.waited, waiting), default=0.0),
            "completion_rate": len(matched) / finished if finished else 0.0,
            "timeout_rate": len(timed_out) / finished if finished else 0.0,
            "acknowledged": sum(s.acknowledged is True for s in matched),
            "acknowledgement_failures": sum(s.acknowledged is False for s in matched),
            "duplicate_assignments": sum(len(s.match_ids) > 1 for s in self.sessions),
            "matches": len(matches),
            "matches_per_second": len(matches) / elapsed if elapsed else 0.0,
            "forced_match_rate": (
                sum(m["sla_forced"] for m in matches) / len(matches) if matches else 0.0
            ),
            "average_rating_difference": (
                sum(m["rating_diff"] for m in matches) / len(matches) if matches else None
            ),
            "queue_wait_s": distribution([s.queue_wait_s for s in matched]),
            "server_wait_s": distribution([s.server_wait_s for s in matched]),
            "discovery_delay_s": distribution([s.discovery_delay_s for s in matched]),
        }

    def write_players_csv(self, path: Path) -> None:
        columns = [f.name for f in fields(PlayerSession) if f.name != "accepted_perf"]
        with Path(path).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, columns, extrasaction="ignore")
            writer.writeheader()
            for session in self.sessions:
                row = asdict(session)
                row["accepted_at"] = session.accepted_at.isoformat()
                row["match_ids"] = " ".join(sorted(session.match_ids))
                writer.writerow(row)
