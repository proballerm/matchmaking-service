import fakeredis
from fastapi.testclient import TestClient

import api.app as api
from api.app import app
from core.engine import MatchmakingEngine
from core.redis_queue import RedisMatchmakingQueue


def test_api_enqueue_tick_matches_flow():
    client = TestClient(app)

    r1 = client.post("/enqueue", json={"player_id": "p1", "rating": 1000})
    assert r1.status_code == 200

    r2 = client.post("/enqueue", json={"player_id": "p2", "rating": 1010})
    assert r2.status_code == 200

    r3 = client.post("/tick", json={})
    assert r3.status_code == 200

    r4 = client.get("/players/p1/matches")
    assert r4.status_code == 200
    (match,) = r4.json()["matches"]
    assert match["player_ids"] == ["p1", "p2"]
    assert match["player_ratings"] == [1000, 1010]


def test_legacy_feed_answers_gone_unless_enabled(monkeypatch):
    client = TestClient(app)
    assert client.get("/matches").status_code == 410

    monkeypatch.setattr(api, "engine", MatchmakingEngine(legacy_history=10))
    client.post("/enqueue", json={"player_id": "p1", "rating": 1000})
    client.post("/enqueue", json={"player_id": "p2", "rating": 1010})
    client.post("/tick", json={})
    assert len(client.get("/matches").json()["matches"]) == 1


def test_engine_settings_come_from_the_environment(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("LEGACY_MATCH_HISTORY", "7")
    monkeypatch.setenv("MATCHMAKING_POLICY", "time_expansion")
    monkeypatch.setenv("MAX_FAILED_CLAIMS_PER_TICK", "3")

    engine = api.build_engine()

    assert engine.created_matches.maxlen == 7
    assert engine.matchmaker.policy == "time_expansion"
    assert engine.matchmaker.max_failed_claims == 3


def test_redis_outage_is_reported_as_unavailable(monkeypatch):
    server = fakeredis.FakeServer()
    queue = RedisMatchmakingQueue(fakeredis.FakeRedis(server=server, decode_responses=True))
    monkeypatch.setattr(api, "engine", MatchmakingEngine(queue=queue))
    client = TestClient(app)
    assert client.get("/health").status_code == 200

    server.connected = False

    enqueue = client.post("/enqueue", json={"player_id": "p1", "rating": 1000})
    assert enqueue.status_code == 503
    assert enqueue.json()["detail"] == "matchmaking storage unavailable"
    assert client.get("/health").status_code == 503

    server.connected = True
    assert client.get("/health").status_code == 200
