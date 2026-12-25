"""In-memory rating indexes over one queue snapshot.

Both indexes refer to players by their position in arrival order, so a lower
position always means a longer wait.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from typing import Deque, DefaultDict, List, Optional, Sequence


class RatingBuckets:
    """Finds the longest-waiting player inside a rating window.

    Players are grouped into fixed-width rating buckets, each kept in arrival
    order. A lookup only opens the buckets that overlap the window.
    """

    def __init__(self, ratings: Sequence[float], width: float) -> None:
        self.comparisons = 0
        self._ratings = ratings
        self._width = max(width, 1.0)
        self._removed = [False] * len(ratings)
        self._buckets: DefaultDict[int, Deque[int]] = defaultdict(deque)
        for position, rating in enumerate(ratings):
            self._buckets[math.floor(rating / self._width)].append(position)

    def is_removed(self, position: int) -> bool:
        return self._removed[position]

    def remove(self, position: int) -> None:
        self._removed[position] = True

    def oldest_within(self, rating: float, threshold: float) -> Optional[int]:
        # The small margin keeps players sitting exactly on the threshold from
        # being lost to floating-point rounding of the bucket number.
        low = math.floor((rating - threshold) / self._width - 1e-6)
        high = math.floor((rating + threshold) / self._width + 1e-6)
        best: Optional[int] = None

        for key in range(low, high + 1):
            bucket = self._buckets.get(key)
            if bucket is None:
                continue
            while bucket and self._removed[bucket[0]]:
                bucket.popleft()
            for position in bucket:
                if best is not None and position >= best:
                    break
                if self._removed[position]:
                    continue
                self.comparisons += 1
                if abs(rating - self._ratings[position]) <= threshold:
                    best = position
                    break
        return best


class NearestRating:
    """Finds the player with the closest rating, preferring the longest wait.

    Players sorted by rating form a linked list, so the nearest remaining
    neighbours stay one step away as players are removed.
    """

    def __init__(self, ratings: Sequence[float]) -> None:
        self.comparisons = 0
        self._ratings = ratings
        order = sorted(range(len(ratings)), key=lambda position: ratings[position])
        self._previous: List[Optional[int]] = [None] * len(ratings)
        self._next: List[Optional[int]] = [None] * len(ratings)
        for left, right in zip(order, order[1:]):
            self._next[left] = right
            self._previous[right] = left

    def remove(self, position: int) -> None:
        before, after = self._previous[position], self._next[position]
        if before is not None:
            self._next[before] = after
        if after is not None:
            self._previous[after] = before

    def nearest(self, position: int) -> Optional[int]:
        """Return the closest player to ``position``, the oldest one remaining."""
        below, above = self._previous[position], self._next[position]
        if below is not None:
            # Equal ratings are linked oldest to newest: step back to the oldest.
            earlier = self._previous[below]
            while earlier is not None and self._ratings[earlier] == self._ratings[below]:
                below, earlier = earlier, self._previous[earlier]

        candidates = [other for other in (below, above) if other is not None]
        self.comparisons += len(candidates)
        return min(
            candidates,
            key=lambda other: (abs(self._ratings[other] - self._ratings[position]), other),
            default=None,
        )
