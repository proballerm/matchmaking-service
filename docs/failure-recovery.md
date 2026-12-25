# Failure and recovery

Each behaviour below is covered by a test. The integration tests start a real `redis-server` and real Uvicorn processes.

| Situation | What happens | Test |
|---|---|---|
| Four processes race for one pair | One match is created, the other claims fail | `integration/test_worker_concurrency.py` |
| Four processes race over 1,000 queued players | Nobody is assigned twice and nobody disappears | `integration/test_worker_concurrency.py` |
| API restarts while players are queued | They are still queued and get matched | `integration/test_restart_recovery.py` |
| API restarts after a match is published | Both players can still fetch it | `integration/test_restart_recovery.py` |
| Redis goes down | Requests answer `503` within the timeout, `/health` answers `503` and `matchmaking_storage_up` is 0 | `integration/test_redis_recovery.py` |
| Redis comes back | The API reconnects by itself, matching resumes, and queued players and matches are intact | `integration/test_redis_recovery.py` |
| A player polls repeatedly | The same match is returned until it is acknowledged | `integration/test_delivery_consistency.py` |
| A match is acknowledged twice | The second call answers `404` and changes nothing | `integration/test_delivery_consistency.py` |
| The opponent disconnects | The other player can still fetch and acknowledge the match | `integration/test_delivery_consistency.py` |
| Only one player is queued | No match, no loop, and the player is reported as overdue after 20 seconds | `test_matchmaking_policy.py` |
| Every claim fails | The tick stops after a bounded number of attempts | `test_matchmaking_policy.py` |
| Matches are created and acknowledged for a long time | API memory stays flat and Redis keeps no match data | `performance/test_memory_growth.py` |

## When Redis is unavailable

Redis calls time out after 2 seconds and are retried once, immediately. The retry replaces a connection that went stale while Redis restarted.

Clients should retry a `503` with a delay, because the failed request may still have reached Redis:

- **Enqueue:** poll the inbox first. If the first attempt went through and the player was already matched, enqueueing again would queue them a second time. A `409` means they are still queued.
- **Acknowledge:** retry freely. A `404` means the first attempt went through.

## What is not covered

- **Redis durability.** Compose uses an append-only file that Redis syncs once per second, so a crash of the Redis host can lose about a second of writes. The restart test syncs on every write.
- **Counters.** A tick adds its matches to the counters after publishing them. A worker killed in between leaves the counters low. The matches themselves are not affected.
- **Matches nobody acknowledges.** They stay in Redis until both players acknowledge them, and there is no expiry. Players who leave for good therefore leave a small record behind.
- **Redis failover.** There is one Redis instance and no replica.
