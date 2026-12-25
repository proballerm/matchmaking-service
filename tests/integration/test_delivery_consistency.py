from conftest import wait_until


def matched_pair(api):
    api.enqueue("p1", 1000)
    api.enqueue("p2", 1010)
    (match,) = wait_until(lambda: api.pending("p1"))
    return match


def test_polling_repeatedly_returns_the_same_match(start_api):
    api = start_api(workers=2)
    match = matched_pair(api)

    assert all(api.pending("p1") == [match] for _ in range(20))


def test_duplicate_acknowledgement_changes_nothing(start_api, redis_server, namespace):
    api = start_api(workers=2)
    match_id = matched_pair(api)["match_id"]
    remaining_key = f"{namespace}:match_remaining_acks"
    redis = redis_server.client()

    assert api.acknowledge("p1", match_id).status_code == 200
    assert api.acknowledge("p1", match_id).status_code == 404
    assert redis.hget(remaining_key, match_id) == "1"

    assert api.acknowledge("p2", match_id).status_code == 200
    assert redis.exists(remaining_key, f"{namespace}:matches") == 0
    assert api.metrics()["total_matches"] == 1.0


def test_match_stays_available_when_the_opponent_disconnects(start_api):
    api = start_api()
    match = matched_pair(api)

    # p1 acknowledges and never comes back. p2 returns later.
    api.acknowledge("p1", match["match_id"])

    assert api.pending("p2") == [match]
    assert api.acknowledge("p2", match["match_id"]).status_code == 200


def test_single_player_is_never_paired_with_themselves(start_api):
    api = start_api()
    api.enqueue("alone", 1000)

    ticks = [api.http.post("/tick", json={}).status_code for _ in range(5)]

    assert set(ticks) == {200}
    assert api.pending("alone") == []
    assert api.metrics()["queue_depth"] == 1.0
