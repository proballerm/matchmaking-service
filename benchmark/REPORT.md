# Benchmark report

All numbers here were measured. The tables are generated from the files in [data/](data) by `python -m benchmark.build_report`.

## Setup

<!-- table:environment -->
| Item | Value |
|---|---|
| CPU | Intel(R) Xeon(R) Processor @ 2.30GHz, 4 cores |
| Memory | 15.7 GiB |
| Operating system | Ubuntu 24.04.5 LTS, 6.18.44-fc-v5705 |
| Docker | 29.10.2, no container CPU or memory limits |
| Redis | redis:7-alpine, append-only file on, same host |
| Commit | `99fa686` |
| Date (UTC) | 2026-12-25 |
<!-- /table -->

The API, Redis and Locust shared this one machine, so they competed for the same four cores.

Each scenario ran three times, and every run started from empty containers and volumes. Tables show the median, with the lowest and highest run in brackets. Runs lasted 3 minutes, except 50 users at 2 minutes. The ramp-up is included in the numbers.

**Workload.** Each simulated user joins with a random rating between 800 and 1,800, polls every 0.05 to 0.25 seconds, acknowledges the match and rejoins as a new player. One in nine actions reads `/metrics` instead. A player who waits 60 seconds gives up. The service ran the adaptive policy with a one-second tick.

## Load on one worker

<!-- table:load -->
| Simulated users | Peak reached | Requests/s | API p95 (ms) | Match wait p95 (s) | Matches/s | HTTP errors |
|---|---:|---:|---:|---:|---:|---:|
| 50 | 50 | 398 (396–400) | 5 (5–8) | 1.96 (1.95–1.96) | 21.1 (20.9–21.1) | 0.00% |
| 100 | 100 | 762 (745–775) | 49 (40–61) | 1.74 (1.72–1.74) | 45.4 (45.3–45.5) | 0.00% |
| 200 | 200 | 1,215 (1,207–1,240) | 160 (150–160) | 1.12 | 93.0 (93.0–93.1) | 0.00% |
| 500 | 500 | 1,200 (1,164–1,201) | 470 (470–500) | 1.53 (1.53–1.55) | 145.3 (138.0–146.1) | 0.00% |
| 1,000 | 1,000 | 1,100 (951–1,101) | 1,100 (1,100–1,300) | 2.20 (2.19–2.52) | 147.6 (126.6–147.9) | 0.00% |
<!-- /table -->

![Requests per second, API latency and match wait against simulated users](charts/load.png)

One worker levels off at about 1,200 requests per second from 200 users on. At that point the API container uses 88 to 94% of one core, Redis about 7% and Locust about a third of one, so the API process is the limit. It handles Redis calls on its event loop, one at a time, and cannot use a second core.

Beyond that, extra users only add latency. At 1,000 users throughput drops slightly and p95 latency passes one second, though every request still succeeded.

## Did players get matched?

<!-- table:matchmaking -->
| Users | Wait avg (s) | Wait p99 (s) | Queued p95 (s) | Discovery p95 (s) | Rating gap | Forced | Completion | Timeouts | Duplicates |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 50 | 1.12 | 2.11 | 1.85 | 0.27 | 23.8 | 0.00% | 100.00% | 0 | 0 |
| 100 | 1.00 | 1.94 | 1.64 | 0.29 | 24.2 | 0.00% | 100.00% | 0 | 0 |
| 200 | 0.80 | 1.70 | 0.78 | 0.42 | 24.1 | 0.00% | 100.00% | 0 | 0 |
| 500 | 0.85 | 1.83 | 0.97 | 0.82 | 24.2 | 0.00% | 100.00% | 0 | 0 |
| 1,000 | 1.23 | 2.53 | 1.00 | 1.58 | 24.2 | 0.00% | 100.00% | 0 | 0 |
<!-- /table -->

"Wait" runs from the accepted enqueue until the client sees its match. It is split in two: "queued" ends when the server creates the match, and "discovery" is the rest, until the next poll returns it.

- Every player who finished got a match, and nobody timed out.
- The wait is mostly the one-second tick. It is longer at 50 users because the adaptive threshold sits at its minimum of 50, and in a small queue some players need a second tick to find someone that close.
- From 500 users on, players spend more of the wait on discovery: the match exists, but the busy API is slow to answer the poll.
- **The 20-second escalation never fired in these runs.** Someone suitable was always queued. [The policy comparison](ALGORITHM_COMPARISON.md) and the tests cover that path.

## One, two and four workers

500 users in every column.

<!-- table:workers -->
| Metric | 1 worker | 2 workers | 4 workers |
|---|---:|---:|---:|
| Requests/s | 1,200 (1,164–1,201) | 2,294 (2,035–2,603) | 2,740 (2,519–2,899) |
| Matches/s | 145.3 (138.0–146.1) | 230.7 (225.2–232.6) | 232.9 (230.7–233.0) |
| API p95 (ms) | 470 (470–500) | 250 (200–300) | 210 (180–240) |
| Match wait p95 (s) | 1.53 (1.53–1.55) | 1.04 (1.03–1.07) | 1.11 (1.10–1.12) |
| API CPU (% of one core) | 94 | 172 (170–172) | 223 (222–224) |
| Redis CPU (% of one core) | 7 | 11 | 15 |
| Locust CPU (% of one core) | 33 | 62 (60–63) | 68 (66–72) |
| Host CPU (% of 400) | 152 | 277 (276–278) | 361 (357–362) |
| API memory, peak (MiB) | 64 (64–65) | 136 | 220 (219–220) |
| Failed claims per match | 0.00 | 0.11 | 0.31 |
| Matches created, all runs | 77,694 | 124,372 | 125,986 |
| Duplicate assignments | 0 | 0 | 0 |
| Players unaccounted for | 0 | 0 | 0 |
<!-- /table -->

- **Two workers nearly double the requests per second** and cut p95 latency by almost half.
- **Four workers add only about 20% more.** The whole machine is at 90% CPU by then, with Locust on the same four cores, so this run does not show how far four workers could go on their own.
- **Matches per second stop at about 230.** The tick sets that limit, not the CPU: with 500 users who wait up to a second for each match, no more can be made.
- **Contention is visible.** Each worker runs its own tick over the same queue. With four workers there are about three failed claims for every ten matches. That work is wasted but harmless, because the claim is atomic.

## Before and after

The original service and the new one under the same load test:

<!-- table:baseline -->
| 200 users, 1 worker | Before (`d79b2a9`) | After |
|---|---:|---:|
| Requests/s | 1,245 (1,223–1,248) | 1,215 (1,207–1,240) |
| API p95 (ms) | 150 | 160 (150–160) |
| Matches/s | 92.9 (92.9–93.0) | 93.0 (93.0–93.1) |
| Match wait p95 (s) | 1.13 | 1.12 |
| Average rating gap | 24.2 (24.1–24.2) | 24.1 (24.1–24.3) |
<!-- /table -->

Under ordinary load the two versions perform the same, within the variation between runs. The rating index does not show up here because the queue holds at most 200 players. Its effect is in [large backlogs](ALGORITHM_COMPARISON.md).

### Memory

The original engine kept every match in a list that only `GET /matches` emptied. Clients that use the per-player inbox never call it, so the list grew for as long as the service ran. That feed is now off by default and has a fixed size when enabled.

One 8-minute run per version, 200 users:

<!-- table:memory -->
| Version | Matches | After 1 min (MiB) | At the end (MiB) | Growth (MiB) |
|---|---:|---:|---:|---:|
| Before (`d79b2a9`) | 45,464 | 53 | 71 | +19 |
| After | 45,596 | 51 | 51 | +0 |
<!-- /table -->

![API memory over eight minutes, before and after](charts/memory.png)

The growth works out to about 500 bytes per match. The run is short, but `tests/performance/test_memory_growth.py` checks the same property on every test run.

## How duplicates are checked

- Each client records every match id it sees. A second one for the same player counts as a duplicate.
- Clients stop polling a player once the match is acknowledged. After each run, `loadtest/audit_state.py` therefore looks in Redis for finished players who were given another match.
- The same script balances the books: players enqueued must equal two per match, plus those still queued, plus those who gave up.

## Limits of these results

- One machine did everything. On separate machines the worker comparison in particular would look different.
- Users wait for a response before sending the next request, so they slow down when the service does. A service with independent arrivals would build up a queue instead.
- Ratings were uniform and the queue was busy. [The policy comparison](ALGORITHM_COMPARISON.md) covers sparse and uneven populations.
- Client and server clocks are compared to split the wait. That is only valid because they ran on the same host.

## Raw data

[data/](data) holds the Locust CSV files, the resource samples and a JSON summary for every run. `data/locust-html.tar.xz` contains the Locust HTML reports. The per-player CSV files are not included because they add up to more than 150 MB. `loadtest/run_matrix.sh` writes them again.
