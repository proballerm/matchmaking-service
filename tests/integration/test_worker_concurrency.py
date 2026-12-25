from __future__ import annotations

import multiprocessing
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from conftest import wait_until

from core.engine import MatchmakingEngine
from core.match_store import RedisMatchStore
from core.matcher import Matchmaker
from core.redis_queue import RedisMatchmakingQueue
from core.state_store import RedisStateStore

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def build_engine(url: str, namespace: str, **options) -> MatchmakingEngine:
    queue = RedisMatchmakingQueue.from_url(url, namespace=namespace)
    return MatchmakingEngine(
        matchmaker=Matchmaker(**options),
        queue=queue,
        match_store=RedisMatchStore(queue.client, namespace=namespace),
        state_store=RedisStateStore(queue.client, namespace=namespace),
    )


def tick_in_process(url, namespace, now, barrier, results):
    engine = build_engine(url, namespace)
    barrier.wait()
    matches = engine.run_matchmaking_once(now)
    results.put(([match.player_ids for match in matches], engine.matchmaker.failed_claims))


def race(url, namespace, now, processes=4):
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(processes), context.Queue()
    workers = [
        context.Process(target=tick_in_process, args=(url, namespace, now, barrier, results))
        for _ in range(processes)
    ]
    for worker in workers:
        worker.start()
    outcomes = [results.get(timeout=30) for _ in workers]
    for worker in workers:
        worker.join(timeout=10)
        assert worker.exitcode == 0
    pairs = [pair for matched, _ in outcomes for pair in matched]
    return pairs, sum(failed for _, failed in outcomes)


def test_processes_racing_for_one_pair_create_one_match(redis_server, namespace):
    engine = build_engine(redis_server.url, namespace)
    engine.enqueue_player("p1", 1000, NOW)
    engine.enqueue_player("p2", 1010, NOW)

    pairs, _ = race(redis_server.url, namespace, NOW)

    assert pairs == [("p1", "p2")]


def test_racing_processes_never_assign_a_player_twice(redis_server, namespace):
    engine = build_engine(redis_server.url, namespace)
    rng = random.Random(7)
    for index in range(1000):
        joined = NOW + timedelta(milliseconds=index)
        engine.enqueue_player(f"p{index}", rng.uniform(800, 1800), joined)

    pairs, failed_claims = race(redis_server.url, namespace, NOW + timedelta(seconds=30))

    assert failed_claims > 0, "the processes never contended, so this proved nothing"
    assigned = Counter(player for pair in pairs for player in pair)
    assert max(assigned.values()) == 1
    assert len(assigned) + engine.queue.size() == 1000
    metrics = engine.get_metrics()
    assert metrics["total_matches"] == len(pairs)
    assert metrics["failed_claims"] == failed_claims


def test_four_api_workers_deliver_each_player_exactly_one_match(start_api, redis_server, namespace):
    api = start_api(workers=4)
    players = {f"p{index}": 1000 + index % 50 for index in range(400)}

    with ThreadPoolExecutor(max_workers=16) as pool:
        responses = list(pool.map(lambda item: api.enqueue(*item), players.items()))
        assert {response.status_code for response in responses} == {200}
        wait_until(lambda: api.metrics()["queue_depth"] == 0)
        inboxes = dict(zip(players, pool.map(api.pending, players)))

    assert {len(inbox) for inbox in inboxes.values()} == {1}
    seen = Counter(inbox[0]["match_id"] for inbox in inboxes.values())
    assert set(seen.values()) == {2}
    assert len(seen) == 200


def test_http_metrics_are_summed_across_workers(start_api, tmp_path):
    metrics_dir = tmp_path / "prometheus"
    metrics_dir.mkdir()
    api = start_api(workers=4, PROMETHEUS_MULTIPROC_DIR=metrics_dir)

    def fetch_root(_):
        # A new connection each time lets the kernel pick a different worker.
        return api.http.get("/", headers={"Connection": "close"}).status_code

    with ThreadPoolExecutor(max_workers=16) as pool:
        assert set(pool.map(fetch_root, range(200))) == {200}

    pattern = r'^matchmaking_http_requests_total\{method="GET",route="/",status="200"\} (\S+)$'
    totals = {
        float(re.search(pattern, api.http.get("/prometheus").text, re.MULTILINE).group(1))
        for _ in range(10)
    }
    assert totals == {200.0}
    assert len(list(metrics_dir.glob("counter_*.db"))) > 1, "only one worker served requests"
    assert api.http.get("/prometheus").text.count("\nmatchmaking_queue_depth ") == 1
