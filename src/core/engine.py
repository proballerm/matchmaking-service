from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable, Deque, Dict, Iterable, List, Optional, Protocol
from uuid import uuid4

from core.match_store import InMemoryMatchStore, MatchStore
from core.matcher import Matchmaker
from core.models import MatchRecord, QueueEntry
from core.queue import MatchmakingQueue
from core.state_store import InMemoryStateStore, StateStore


class QueueBackend(Protocol):
    def add_player(self, player_id: str, rating: float, join_time: datetime) -> None: ...
    def remove_players(self, player_ids: Iterable[str]) -> None: ...
    def claim_players(self, player_ids: Iterable[str]) -> bool: ...
    def get_entries(self) -> List[QueueEntry]: ...
    def size(self) -> int: ...
    def count_joined_by(self, moment: datetime) -> int: ...


class MatchmakingEngine:
    """Framework-independent matchmaking engine."""

    def __init__(
        self,
        matchmaker: Optional[Matchmaker] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        queue: Optional[QueueBackend] = None,
        match_store: Optional[MatchStore] = None,
        state_store: Optional[StateStore] = None,
        legacy_history: int = 0,
    ):
        self.queue: QueueBackend = queue or MatchmakingQueue()
        self.match_store: MatchStore = match_store or InMemoryMatchStore()
        self.matchmaker = matchmaker or Matchmaker()
        self.state_store: StateStore = state_store or InMemoryStateStore(
            base_threshold=self.matchmaker.base_threshold,
            min_threshold=self.matchmaker.min_threshold,
            max_threshold=self.matchmaker.max_threshold,
            target_avg_wait=self.matchmaker.target_avg_wait,
            adapt_rate=self.matchmaker.adapt_rate,
        )
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

        # The process-local feed behind GET /matches. Delivery uses the per-player
        # inboxes, so this stays off unless a client still needs it.
        self.created_matches: Deque[MatchRecord] = deque(maxlen=max(0, legacy_history))

    @property
    def legacy_enabled(self) -> bool:
        return self.created_matches.maxlen != 0

    def enqueue_player(
        self,
        player_id: str,
        rating: float,
        now: Optional[datetime] = None,
    ) -> bool:
        now = now or self._now_fn()
        try:
            self.queue.add_player(player_id, rating, now)
        except ValueError:
            return False

        self.state_store.increment("total_enqueues")
        return True

    def dequeue_player(self, player_id: str) -> bool:
        return self.queue.claim_players([player_id])

    def run_matchmaking_once(self, now: Optional[datetime] = None) -> List[MatchRecord]:
        now = now or self._now_fn()
        if self.matchmaker.policy == "adaptive":
            self.matchmaker.current_threshold = self.state_store.get_threshold()
        failed_before = self.matchmaker.failed_claims
        new_records: List[MatchRecord] = []
        normal_waits: List[float] = []
        late = {"late_no_opponent": 0, "late_processing": 0}

        def claim(player: QueueEntry, partner: QueueEntry, forced: bool) -> bool:
            record = self._build_match_record(player, partner, now, forced)
            if not self.match_store.claim_and_publish(self.queue, record):
                return False
            new_records.append(record)
            self._count_late(player, partner, now, late)
            self._count_late(partner, player, now, late)
            if not forced:
                normal_waits.extend(
                    (now - entry.join_time).total_seconds() for entry in (player, partner)
                )
            return True

        self.matchmaker.try_form_matches(
            self.queue,
            claim_match=lambda player, partner: claim(player, partner, forced=False),
            now=now,
        )

        if normal_waits and self.matchmaker.policy == "adaptive":
            self.matchmaker.current_threshold = self.state_store.adapt_threshold(
                sum(normal_waits) / len(normal_waits)
            )

        forced_matches = self.matchmaker.enforce_sla(
            self.queue,
            now,
            claim_match=lambda player, partner: claim(player, partner, forced=True),
        )

        counts = {
            "total_matches": len(new_records),
            "sla_forced_matches": len(forced_matches),
            "failed_claims": self.matchmaker.failed_claims - failed_before,
            **late,
        }
        for field, amount in counts.items():
            if amount:
                self.state_store.increment(field, amount)

        self.created_matches.extend(new_records)
        return new_records

    def _count_late(
        self,
        player: QueueEntry,
        partner: QueueEntry,
        now: datetime,
        late: Dict[str, int],
    ) -> None:
        """Record why a player waited beyond the escalation limit.

        Anyone queued when the limit passed could have been paired with this
        player. If the eventual partner only joined later, nobody was available.
        Otherwise the wait came from the tick interval, contention or load.
        """
        deadline = player.join_time + timedelta(seconds=self.matchmaker.max_wait_time)
        if now <= deadline:
            return
        reason = "late_no_opponent" if partner.join_time > deadline else "late_processing"
        late[reason] += 1

    def get_pending_matches(self, player_id: str) -> List[MatchRecord]:
        return self.match_store.get_pending(player_id)

    def acknowledge_match(self, player_id: str, match_id: str) -> bool:
        return self.match_store.acknowledge(player_id, match_id)

    def get_and_clear_matches(self) -> List[MatchRecord]:
        out = list(self.created_matches)
        self.created_matches.clear()
        return out

    def get_metrics(self, now: Optional[datetime] = None) -> Dict[str, float]:
        overdue_since = (now or self._now_fn()) - timedelta(
            seconds=self.matchmaker.max_wait_time
        )
        if self.matchmaker.policy == "adaptive":
            threshold = self.state_store.get_threshold()
        else:
            threshold = self.matchmaker.base_threshold
        metrics = self.state_store.get_metrics()
        total_matches = metrics["total_matches"]
        sla_matches = metrics["sla_forced_matches"]
        metrics.update(
            {
                "queue_depth": float(self.queue.size()),
                "sla_forced_percentage": (sla_matches / total_matches) * 100 if total_matches else 0.0,
                "current_threshold": float(threshold),
                "overdue_waiting": float(self.queue.count_joined_by(overdue_since)),
            }
        )
        return metrics

    def _build_match_record(
        self,
        player: QueueEntry,
        partner: QueueEntry,
        now: datetime,
        sla_forced: bool,
    ) -> MatchRecord:
        return MatchRecord(
            match_id=str(uuid4()),
            player_ids=(player.player_id, partner.player_id),
            created_at=now,
            rating_diff=abs(player.rating - partner.rating),
            sla_forced=sla_forced,
            threshold_at_match=float(self.matchmaker.threshold_for(player.join_time, now)),
            player_ratings=(player.rating, partner.rating),
        )
