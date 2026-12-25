from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, List, Optional, Protocol, Set

from core.models import Match, QueueEntry
from core.rating_index import NearestRating, RatingBuckets

POLICIES = ("adaptive", "fixed", "time_expansion")


class ClaimableQueue(Protocol):
    def get_entries(self) -> List[QueueEntry]: ...
    def claim_players(self, player_ids: List[str]) -> bool: ...


# Receives the longer-waiting player first. Returns False when either player has
# already left the queue, for example because another worker claimed them.
ClaimMatch = Callable[[QueueEntry, QueueEntry], bool]


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class Matchmaker:
    """Pairs waiting players by rating, oldest first.

    ``policy`` decides how far apart two ratings may be:

    - ``adaptive``: one shared threshold that follows recent queue waits.
    - ``fixed``: always ``base_threshold``.
    - ``time_expansion``: starts at ``base_threshold`` and widens with the
      longer-waiting player's own wait, reaching ``max_threshold`` at
      ``max_wait_time``.

    Players waiting ``max_wait_time`` or longer are escalated: they are paired
    with the closest rating available, however far away it is.
    """

    def __init__(
        self,
        base_threshold: float = 100.0,
        min_threshold: float = 50.0,
        max_threshold: float = 400.0,
        target_avg_wait: float = 5.0,
        adapt_rate: float = 10.0,
        max_wait_time: float = 20.0,
        policy: str = "adaptive",
        max_failed_claims: int = 25,
    ):
        if policy not in POLICIES:
            raise ValueError(f"unknown policy: {policy!r}, expected one of {POLICIES}")
        self.base_threshold = base_threshold
        self.current_threshold = base_threshold
        self.min_threshold = min_threshold
        self.max_threshold = max_threshold
        self.target_avg_wait = target_avg_wait
        self.adapt_rate = adapt_rate
        self.max_wait_time = max_wait_time
        self.policy = policy
        self.max_failed_claims = max_failed_claims

        # Running totals. Callers that want per-cycle numbers take differences.
        self.comparisons = 0
        self.failed_claims = 0

    def adapt_threshold(self, avg_wait_time: float) -> None:
        error = avg_wait_time - self.target_avg_wait
        self.current_threshold += self.adapt_rate * error
        self.current_threshold = max(
            self.min_threshold,
            min(self.max_threshold, self.current_threshold),
        )

    def threshold_for(self, join_time: datetime, now: datetime) -> float:
        """Return the rating difference a player accepts at ``now``."""
        if self.policy != "time_expansion":
            return self.current_threshold

        waited = max(0.0, (now - join_time).total_seconds())
        progress = min(1.0, waited / self.max_wait_time) if self.max_wait_time > 0 else 1.0
        return self.base_threshold + progress * (self.max_threshold - self.base_threshold)

    def try_form_matches(
        self,
        queue: ClaimableQueue,
        claim_match: Optional[ClaimMatch] = None,
        now: Optional[datetime] = None,
    ) -> List[Match]:
        """Pair each player with the longest-waiting opponent within threshold."""
        now = _as_utc(now) if now else datetime.now(timezone.utc)
        entries = sorted(queue.get_entries(), key=lambda entry: entry.join_time)
        if len(entries) < 2:
            return []

        claim = claim_match or self._plain_claim(queue)
        narrowest = self.threshold_for(entries[-1].join_time, now)
        index = RatingBuckets([entry.rating for entry in entries], width=narrowest / 2)
        matches: List[Match] = []
        failed_claims = 0

        for position, player in enumerate(entries):
            if index.is_removed(position):
                continue
            # Later players are never more permissive than this one, so if it
            # finds nobody now it cannot be picked later in the pass either.
            index.remove(position)

            partner_position = index.oldest_within(
                player.rating, self.threshold_for(player.join_time, now)
            )
            if partner_position is None:
                continue
            index.remove(partner_position)

            partner = entries[partner_position]
            if claim(player, partner):
                matches.append(Match.create([player.player_id, partner.player_id]))
                continue

            failed_claims += 1
            if failed_claims >= self.max_failed_claims:
                break

        self.comparisons += index.comparisons
        self.failed_claims += failed_claims
        return matches

    def enforce_sla(
        self,
        queue: ClaimableQueue,
        now: datetime,
        claim_match: Optional[ClaimMatch] = None,
    ) -> List[Match]:
        """Escalate overdue players to the closest rating available.

        A failed claim means the snapshot is stale, so the queue is read again.
        At most ``max_failed_claims`` claims may fail before the pass gives up
        and leaves the remaining players to the next tick.
        """
        now = _as_utc(now)
        claim = claim_match or self._plain_claim(queue)
        matches: List[Match] = []
        unclaimable: Set[str] = set()
        failed_claims = 0

        while failed_claims < self.max_failed_claims:
            entries = sorted(
                (e for e in queue.get_entries() if e.player_id not in unclaimable),
                key=lambda entry: entry.join_time,
            )
            failed_pair = self._escalate_snapshot(entries, now, claim, matches)
            if failed_pair is None:
                break

            failed_claims += 1
            still_queued = {entry.player_id for entry in queue.get_entries()}
            if still_queued.issuperset(failed_pair):
                # Both are listed yet cannot be claimed. Set them aside for this
                # pass so they do not hold up everyone behind them.
                unclaimable.update(failed_pair)

        self.failed_claims += failed_claims
        return matches

    def _escalate_snapshot(
        self,
        entries: List[QueueEntry],
        now: datetime,
        claim: ClaimMatch,
        matches: List[Match],
    ) -> Optional[Set[str]]:
        """Pair overdue players. Return the pair whose claim failed, if any."""
        if len(entries) < 2 or not self._is_overdue(entries[0], now):
            return None

        index = NearestRating([entry.rating for entry in entries])
        paired = [False] * len(entries)
        try:
            for position, player in enumerate(entries):
                if paired[position]:
                    continue
                if not self._is_overdue(player, now):
                    return None

                partner_position = index.nearest(position)
                if partner_position is None:
                    return None

                partner = entries[partner_position]
                if not claim(player, partner):
                    return {player.player_id, partner.player_id}

                matches.append(Match.create([player.player_id, partner.player_id]))
                for claimed in (position, partner_position):
                    paired[claimed] = True
                    index.remove(claimed)
            return None
        finally:
            self.comparisons += index.comparisons

    def _is_overdue(self, entry: QueueEntry, now: datetime) -> bool:
        return (now - entry.join_time).total_seconds() >= self.max_wait_time

    @staticmethod
    def _plain_claim(queue: ClaimableQueue) -> ClaimMatch:
        return lambda player, partner: queue.claim_players(
            [player.player_id, partner.player_id]
        )
