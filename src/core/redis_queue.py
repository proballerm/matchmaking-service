from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, List

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from core.models import QueueEntry


REDIS_TIMEOUT_SECONDS = 2.0

CLAIM_PLAYERS_SCRIPT = """
for index = 1, #ARGV do
    if redis.call('ZSCORE', KEYS[1], ARGV[index]) == false then
        return 0
    end
end

redis.call('ZREM', KEYS[1], unpack(ARGV))
redis.call('HDEL', KEYS[2], unpack(ARGV))
return 1
"""


class RedisMatchmakingQueue:
    """Redis-backed queue shared safely across API and worker processes."""

    def __init__(self, client: Redis, namespace: str = "matchmaking") -> None:
        self.client = client
        self.queue_key = f"{namespace}:queue"
        self.ratings_key = f"{namespace}:ratings"

    @classmethod
    def from_url(cls, redis_url: str, namespace: str = "matchmaking") -> "RedisMatchmakingQueue":
        # Calls run on the API event loop, so an unreachable Redis has to fail
        # quickly. The single immediate retry replaces a connection that went
        # stale while Redis restarted.
        client = Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
            socket_timeout=REDIS_TIMEOUT_SECONDS,
            retry=Retry(NoBackoff(), 1),
        )
        client.ping()
        return cls(client, namespace)

    def add_player(self, player_id: str, rating: float, join_time: datetime) -> None:
        if join_time.tzinfo is None:
            raise ValueError("join_time must be timezone-aware UTC")

        score = join_time.astimezone(timezone.utc).timestamp()
        with self.client.pipeline(transaction=True) as pipe:
            pipe.zadd(self.queue_key, {player_id: score}, nx=True)
            pipe.hsetnx(self.ratings_key, player_id, str(float(rating)))
            added, _ = pipe.execute()

        if added == 0:
            raise ValueError(f"player already queued: {player_id}")

    def remove_players(self, player_ids: Iterable[str]) -> None:
        ids = list(dict.fromkeys(player_ids))
        if not ids:
            return

        with self.client.pipeline(transaction=True) as pipe:
            pipe.zrem(self.queue_key, *ids)
            pipe.hdel(self.ratings_key, *ids)
            pipe.execute()

    def claim_players(self, player_ids: Iterable[str]) -> bool:
        """Atomically claim players for exactly one matchmaking worker.

        Redis executes the Lua script as one indivisible operation. The claim
        succeeds only when every requested player is still present; otherwise
        no player is removed.
        """
        ids = list(dict.fromkeys(player_ids))
        if not ids:
            return False

        claimed = self.client.eval(
            CLAIM_PLAYERS_SCRIPT,
            2,
            self.queue_key,
            self.ratings_key,
            *ids,
        )
        return bool(claimed)

    def get_entries(self) -> List[QueueEntry]:
        queued = self.client.zrange(self.queue_key, 0, -1, withscores=True)
        if not queued:
            return []

        player_ids = [player_id for player_id, _ in queued]
        ratings = self.client.hmget(self.ratings_key, player_ids)

        entries: List[QueueEntry] = []
        stale_ids: List[str] = []
        for (player_id, joined_at), rating in zip(queued, ratings):
            if rating is None:
                stale_ids.append(player_id)
                continue
            entries.append(
                QueueEntry(
                    player_id=player_id,
                    rating=float(rating),
                    join_time=datetime.fromtimestamp(float(joined_at), tz=timezone.utc),
                )
            )

        if stale_ids:
            self.client.zrem(self.queue_key, *stale_ids)

        return entries

    def size(self) -> int:
        return int(self.client.zcard(self.queue_key))

    def count_joined_by(self, moment: datetime) -> int:
        return int(self.client.zcount(self.queue_key, "-inf", moment.timestamp()))

    def contains(self, player_id: str) -> bool:
        return self.client.zscore(self.queue_key, player_id) is not None

    def clear(self) -> None:
        self.client.delete(self.queue_key, self.ratings_key)
