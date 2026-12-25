# Matchmaking Service

[![CI](https://github.com/proballerm/matchmaking-service/actions/workflows/ci.yml/badge.svg)](https://github.com/proballerm/matchmaking-service/actions/workflows/ci.yml)

A skill-based matchmaking backend built with FastAPI and Redis. Players queue with a rating, any number of API workers pair them through atomic Lua scripts, and each player collects the match from a durable inbox.

## Measured results

| What was measured | Result |
|---|---|
| One worker, 200 simulated users | 1,215 requests/s, API p95 160 ms |
| One worker, 1,000 simulated users | 1,100 requests/s, API p95 1.1 s. Past 200 users one worker is out of CPU |
| Four workers, 500 simulated users | 2,740 requests/s, API p95 210 ms |
| Correctness over 487,877 matches | No duplicate assignments, no lost players, no HTTP errors |
| Tick with 5,000 overdue players | 27.1 s with the original matcher, 0.49 s with the rating-indexed one |
| API memory over 8 minutes of load | Grew by 19 MiB before the fix, flat after it |

These numbers come from one 4-core cloud VM that also ran Redis and the load generator. [The benchmark report](benchmark/REPORT.md) has the full setup, every run and what limited each one.

![Requests per second, API latency and match wait from 50 to 1,000 simulated users](benchmark/charts/load.png)

## Architecture

```text
 players / Locust
        |  enqueue, poll, acknowledge
        v
 Uvicorn workers  (each serves the API and runs a matchmaking tick every second)
        |  Lua scripts
        v
      Redis       (queue, match inboxes, shared threshold, counters)

 Prometheus scrapes /prometheus, Grafana reads Prometheus
```

[docs/architecture.md](docs/architecture.md) explains a tick step by step. [docs/failure-recovery.md](docs/failure-recovery.md) lists what happens when a worker, a player or Redis goes away, and which test covers it.

![Grafana dashboard during a load test with 200 users and two workers](docs/grafana-dashboard.png)

## Which matchmaking policy is better?

It depends on what you want. The default adaptive policy makes the fairest matches but players wait longer than with a fixed threshold. Letting each player's range widen while they wait gives the shortest waits and the largest rating gaps.

| Uniform population | Avg wait (s) | P95 wait (s) | Avg rating gap | Forced matches |
|---|---:|---:|---:|---:|
| Fixed | 2.03 | 7.4 | 48.6 | 0.4% |
| Adaptive (default) | 3.12 | 12.3 | 30.2 | 1.8% |
| Time-based | 1.58 | 5.0 | 71.7 | 0.0% |

![Average wait and rating gap for each policy and player population](benchmark/charts/policies.png)

[ALGORITHM_COMPARISON.md](benchmark/ALGORITHM_COMPARISON.md) has the full tables, including the original matcher against the rating-indexed one.

## Run it

```bash
docker compose up --build
```

| Address | What it is |
|---|---|
| `http://localhost:8000/docs` | API documentation |
| `http://localhost:8000/metrics` | Metrics as JSON |
| `http://localhost:8000/prometheus` | Metrics for Prometheus |
| `http://localhost:9090` | Prometheus |
| `http://localhost:3000` | Grafana, user `admin`, password `admin` |

Start more workers with `API_WORKERS=4 docker compose up --build`.

## Reproduce the benchmarks

```bash
python -m venv .venv && source .venv/bin/activate   # Windows Git Bash: .venv/Scripts/activate
pip install -e ".[dev,report]"
```

One load test against a running stack:

```bash
USERS=200 SPAWN_RATE=20 RUN_TIME=3m bash loadtest/run_benchmark.sh
```

The full matrix, three runs per scenario, each from empty containers and volumes. It takes a little over an hour:

```bash
bash loadtest/run_matrix.sh
```

The algorithm and policy comparisons take about two minutes and need no containers:

```bash
python -m benchmark.algorithm_scaling --output benchmark/data/algorithm.json
python -m benchmark.compare_policies --output benchmark/data/policies.json
```

A load test fails, with a non-zero exit code, when nobody is matched, fewer than 99% of finished players got a match, a player got two matches, or more than 1% of requests failed.

## API

| Request | Body | Result |
|---|---|---|
| `POST /enqueue` | `{"player_id": "p1", "rating": 1200}` | `409` when already queued |
| `POST /dequeue` | `{"player_id": "p1"}` | `404` when not queued |
| `GET /players/p1/matches` | | Matches waiting to be acknowledged |
| `POST /players/p1/matches/ack` | `{"match_id": "..."}` | `404` when not pending |
| `GET /health` | | `503` when Redis is unreachable |

Any endpoint that needs Redis answers `503` while it is down.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | unset | Redis connection URL. When unset, the service keeps state in memory and supports one worker |
| `REDIS_NAMESPACE` | `matchmaking` | Prefix for all Redis keys |
| `MATCHMAKING_POLICY` | `adaptive` | `adaptive`, `fixed` or `time_expansion` |
| `TICK_INTERVAL_SECONDS` | `1.0` | Seconds between matchmaking ticks |
| `ENABLE_BACKGROUND_TICK` | `1` | Runs the tick loop inside the API |
| `MAX_FAILED_CLAIMS_PER_TICK` | `25` | Failed claims after which a pass stops until the next tick |
| `LEGACY_MATCH_HISTORY` | `0` | Matches kept for the old `GET /matches` feed. At 0 the feed is off and answers `410` |
| `API_WORKERS` | `1` | Uvicorn workers started by Compose |
| `PROMETHEUS_MULTIPROC_DIR` | set by Compose | Directory the workers share HTTP metrics through |

Load test settings are listed at the top of `loadtest/locustfile.py` and `loadtest/run_benchmark.sh`.

## Tests

```bash
pytest -q
```

The integration tests start their own `redis-server` and Uvicorn processes. They are skipped when `redis-server` is not installed. CI runs everything on Python 3.11 and 3.12, then a 15-second load test.

## Limitations and tradeoffs

- **20 seconds is an escalation limit, not a guarantee.** Past it the rating limit is dropped, but a lone player still waits for an opponent. The service reports how many players are overdue and why.
- **Redis calls block the event loop.** This keeps the code simple and makes one CPU core the limit of a worker. More workers are the way to scale.
- **Every worker runs its own tick.** No worker is special, so any of them can fail, but they compete for the same players and lose some claims.
- **Acknowledged matches are deleted.** There is no match history. Matches that nobody acknowledges stay in Redis without an expiry.
- **One Redis instance.** There is no replica or failover.
- **No authentication or rate limiting.** Run it behind something that provides both.
