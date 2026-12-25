import time

from conftest import wait_until


def test_redis_outage_fails_fast_and_recovers_without_losing_state(start_api, redis_server):
    api = start_api()
    api.enqueue("matched-1", 1000)
    api.enqueue("matched-2", 1010)
    delivered = wait_until(lambda: api.pending("matched-1"))
    api.enqueue("waiting", 1000)

    redis_server.stop()

    started = time.perf_counter()
    assert api.enqueue("rejected", 1000).status_code == 503
    assert api.http.get("/players/matched-1/matches").status_code == 503
    assert api.http.get("/health").status_code == 503
    assert time.perf_counter() - started < 3.0
    assert "matchmaking_storage_up 0.0" in api.http.get("/prometheus").text

    redis_server.start()

    wait_until(lambda: api.http.get("/health").status_code == 200)
    assert api.pending("matched-1") == delivered
    assert api.metrics()["queue_depth"] == 1.0

    # The background loop has to come back too, not just the request path.
    api.enqueue("late", 1005)
    assert wait_until(lambda: api.pending("waiting"))
