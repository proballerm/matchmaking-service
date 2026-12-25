import gc
import tracemalloc

import fakeredis

from core.engine import MatchmakingEngine
from core.match_store import RedisMatchStore
from core.redis_queue import RedisMatchmakingQueue
from core.state_store import RedisStateStore


def play(engine: MatchmakingEngine, rounds: int, label: str) -> None:
    """Queue, match and acknowledge pairs the way the load test clients do."""
    for index in range(rounds):
        players = [f"{label}-{index}-a", f"{label}-{index}-b"]
        for player in players:
            engine.enqueue_player(player, 1000)
        (match,) = engine.run_matchmaking_once()
        for player in players:
            assert engine.acknowledge_match(player, match.match_id)


def growth(engine: MatchmakingEngine, rounds: int) -> int:
    play(engine, 200, "warm-up")
    gc.collect()
    tracemalloc.start()
    try:
        play(engine, rounds, "measured")
        gc.collect()
        return tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()


def test_engine_memory_stays_flat_after_matches_are_acknowledged():
    # Keeping every record costs several hundred bytes per match.
    assert growth(MatchmakingEngine(), rounds=5000) < 200_000


def test_enabled_legacy_feed_stays_within_its_limit():
    engine = MatchmakingEngine(legacy_history=100)

    assert growth(engine, rounds=5000) < 200_000
    assert len(engine.created_matches) == 100


def test_redis_keeps_nothing_once_every_match_is_acknowledged():
    client = fakeredis.FakeRedis(decode_responses=True)
    engine = MatchmakingEngine(
        queue=RedisMatchmakingQueue(client),
        match_store=RedisMatchStore(client),
        state_store=RedisStateStore(client),
    )

    play(engine, 200, "redis")

    assert client.keys("*") == ["matchmaking:state"]
