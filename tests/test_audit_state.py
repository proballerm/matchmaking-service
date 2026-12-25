import fakeredis

from core.engine import MatchmakingEngine
from core.match_store import RedisMatchStore
from core.redis_queue import RedisMatchmakingQueue
from core.state_store import RedisStateStore
from loadtest.audit_state import audit


def build(client):
    return MatchmakingEngine(
        queue=RedisMatchmakingQueue(client, "audit"),
        match_store=RedisMatchStore(client, "audit"),
        state_store=RedisStateStore(client, "audit"),
    )


def test_healthy_state_accounts_for_every_player():
    client = fakeredis.FakeRedis(decode_responses=True)
    engine = build(client)
    for index in range(5):
        engine.enqueue_player(f"p{index}", 1000)
    engine.run_matchmaking_once()
    engine.enqueue_player("left", 5000)
    engine.dequeue_player("left")

    result = audit(client, "audit", finished_players=[], players_left=1)

    assert result["unaccounted_players"] == 0
    assert result["finished_players_with_another_match"] == 0
    assert result["queued"] == 1


def test_player_assigned_again_after_acknowledging_is_found():
    client = fakeredis.FakeRedis(decode_responses=True)
    engine = build(client)
    engine.enqueue_player("p0", 1000)
    engine.enqueue_player("p1", 1000)
    (match,) = engine.run_matchmaking_once()
    engine.acknowledge_match("p0", match.match_id)

    # The fault being looked for: p0 is put into a second match without queueing.
    client.rpush("audit:player_matches:p0", "second-match")
    client.hincrby("audit:state", "total_matches", 1)

    result = audit(client, "audit", finished_players=["p0"], players_left=0)

    assert result["finished_players_with_another_match"] == 1
    assert result["unaccounted_players"] == -2
