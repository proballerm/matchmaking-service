# Architecture

```mermaid
flowchart LR
    clients[Players / Locust] -->|enqueue, poll, acknowledge| api
    subgraph api[API container]
        direction TB
        w1[Uvicorn worker 1<br/>API + tick loop]
        w2[Uvicorn worker N<br/>API + tick loop]
    end
    api -->|Lua scripts| redis[(Redis<br/>queue, inboxes,<br/>threshold, counters)]
    prometheus[Prometheus] -->|/prometheus| api
    grafana[Grafana] --> prometheus
```

Every worker serves requests and runs its own matchmaking tick once per second. Workers do not talk to each other. Redis is the only shared state, and a Lua script decides who wins when two workers want the same player.

## One matchmaking tick

1. Read the whole queue from Redis, oldest player first.
2. **Threshold pass.** Pair each player with the longest-waiting opponent whose rating is close enough.
3. **Escalation pass.** Read the queue again. Pair anyone who has waited 20 seconds or longer with the closest rating available, however far away it is.
4. Update the shared counters and, under the adaptive policy, the threshold.

Each pair is committed by one Lua script. It checks that both players are still queued, removes them, stores the match and adds it to both inboxes. If either player is gone it changes nothing and the claim counts as failed.

A pass stops after 25 failed claims (`MAX_FAILED_CLAIMS_PER_TICK`) and leaves the rest to the next tick. If a player is listed but cannot be claimed, the escalation pass sets that pair aside so the players behind them are still served.

## Finding an opponent

| Step | Structure | Why |
|---|---|---|
| Threshold pass | Rating buckets, each in arrival order | Only buckets that overlap the allowed range are opened |
| Escalation pass | Linked list sorted by rating | The closest remaining player is always a direct neighbour |

Both are built in memory from the snapshot read at the start of the pass. Keeping a second index in Redis would add writes to every enqueue without removing the cost that dominates a normal tick, which is one Redis round trip per match. [ALGORITHM_COMPARISON.md](../benchmark/ALGORITHM_COMPARISON.md) has the measurements.

`tests/test_matcher_equivalence.py` checks that the indexed matcher makes exactly the pairings the original scan made.

## Threshold policies

Set with `MATCHMAKING_POLICY`.

| Policy | Allowed rating difference |
|---|---|
| `adaptive` (default) | One shared value between 50 and 400. It rises when matched players waited more than 5 seconds on average and falls when they waited less |
| `fixed` | Always 100 |
| `time_expansion` | Starts at 100 and grows with each player's own wait, reaching 400 at 20 seconds |

## The 20-second escalation policy

This is an escalation policy, not a guarantee. After 20 seconds the rating limit no longer applies, but a match still needs a second player and a tick to run. The service reports the difference:

| Metric | Meaning |
|---|---|
| `overdue_waiting` | Players queued for more than 20 seconds right now |
| `sla_forced_matches` | Matches made by the escalation pass |
| `late_no_opponent` | Players matched after 20 seconds whose opponent only joined after their limit had passed |
| `late_processing` | Players matched after 20 seconds although their opponent was already queued. The tick interval alone adds up to one second |
| `failed_claims` | Claims lost because a player had already left the queue |

## Metrics with several workers

A scrape reaches one worker, so per-process HTTP metrics would report only that worker's share. `PROMETHEUS_MULTIPROC_DIR` makes the workers write their samples to a shared directory, and whichever worker answers returns the sum. Compose sets it to a tmpfs. Queue and match metrics come from Redis and are already shared.
