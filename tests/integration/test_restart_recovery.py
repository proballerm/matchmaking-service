from conftest import wait_until


def test_waiting_players_survive_an_api_restart(start_api):
    api = start_api()
    assert api.enqueue("p1", 1000).status_code == 200
    assert api.metrics()["queue_depth"] == 1.0

    api.stop()
    api.start()

    assert api.metrics()["queue_depth"] == 1.0
    assert api.enqueue("p1", 1000).status_code == 409

    api.enqueue("p2", 1010)
    (match,) = wait_until(lambda: api.pending("p1"))
    assert match["player_ids"] == ["p1", "p2"]


def test_unacknowledged_match_survives_an_api_restart(start_api):
    api = start_api()
    api.enqueue("p1", 1000)
    api.enqueue("p2", 1010)
    before = wait_until(lambda: api.pending("p1"))

    api.stop()
    api.start()

    assert api.pending("p1") == before
    assert api.pending("p2") == before
    assert api.acknowledge("p1", before[0]["match_id"]).status_code == 200
