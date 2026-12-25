# Algorithm and policy comparison

Two separate questions:

1. **Search:** does looking opponents up by rating beat scanning the whole queue?
2. **Policy:** how should the allowed rating difference change while players wait?

## 1. Original scan against the rating index

Both matchers get the same generated queue. Claims always succeed at once, so only the search is timed. Times are the median of five runs, with a threshold of 100.

<!-- table:algorithm -->
| Queue | Players | Original (ms) | Indexed (ms) | Speed-up | Original comparisons | Indexed comparisons | Original peak (KiB) | Indexed peak (KiB) | Matches | Rating gap |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Burst of new players | 100 | 0.22 | 0.21 | 1.1× | 284 | 139 | 25 | 34 | 49 | 50.2 |
| Burst of new players | 500 | 1.07 | 1.13 | 0.9× | 1,056 | 1,055 | 117 | 109 | 249 | 46.1 |
| Burst of new players | 1,000 | 2.41 | 2.25 | 1.1× | 2,282 | 2,305 | 205 | 215 | 499 | 45.9 |
| Burst of new players | 5,000 | 23.78 | 12.17 | 2.0× | 11,608 | 16,134 | 1,482 | 988 | 2,498 | 46.9 |
| Burst of new players | 10,000 | 75.76 | 23.73 | 3.2× | 23,380 | 34,592 | 2,222 | 1,968 | 4,998 | 48.0 |
| Nobody within reach | 100 | 0.29 | 0.09 | 3.2× | 4,950 | 49 | 6 | 86 | 0 | – |
| Nobody within reach | 500 | 6.81 | 0.47 | 14.4× | 124,750 | 259 | 25 | 434 | 0 | – |
| Nobody within reach | 1,000 | 27.26 | 1.10 | 24.8× | 499,500 | 488 | 49 | 878 | 0 | – |
| Nobody within reach | 5,000 | 705.58 | 5.65 | 124.8× | 12,497,500 | 2,502 | 219 | 4,360 | 0 | – |
| Nobody within reach | 10,000 | 3,049.32 | 12.49 | 244.1× | 49,995,000 | 5,001 | 438 | 8,729 | 0 | – |
| Everyone past 20 s | 100 | 0.55 | 0.21 | 2.6× | 2,500 | 95 | 18 | 20 | 50 | 21.2 |
| Everyone past 20 s | 500 | 10.13 | 1.25 | 8.1× | 62,500 | 495 | 88 | 109 | 250 | 5.6 |
| Everyone past 20 s | 1,000 | 39.98 | 2.42 | 16.5× | 250,000 | 992 | 172 | 227 | 500 | 3.4 |
| Everyone past 20 s | 5,000 | 1,128.92 | 12.35 | 91.4× | 6,250,000 | 4,993 | 820 | 1,130 | 2,500 | 0.6 |
| Everyone past 20 s | 10,000 | 6,307.23 | 46.29 | 136.3× | 25,000,000 | 9,995 | 1,638 | 2,267 | 5,000 | 0.4 |
<!-- /table -->

![Cycle time of both matchers by queue size](charts/algorithm.png)

- **Same matches.** The benchmark stops if the pairings differ, and `tests/test_matcher_equivalence.py` checks it on more queues. Fairness is therefore identical, not just comparable.
- **Burst of new players:** no real gain up to 1,000 players and about 3× at 10,000. The original scan finds a partner within a few steps when most players are compatible. The index even makes more comparisons here. It wins on time because it no longer copies the rest of the queue for each player.
- **Nobody within reach:** this is the worst case. The scan compares every pair, which is quadratic. The index only opens nearby ratings.
- **Everyone past 20 s:** the original escalation re-read and re-sorted the whole queue for every match. The new one sorts once.
- **Memory:** the index usually needs more, up to 9 MiB for 10,000 players in the worst case.

### Whole cycles with Redis

A real tick also reads the queue from Redis and commits every match there. In the overdue rows ratings are 500 apart, so every pair goes through the escalation.

<!-- table:redis-cycle -->
| Queue | Players | Before (ms) | After (ms) | Speed-up |
|---|---:|---:|---:|---:|
| Burst of new players | 100 | 10 | 10 | 1.0× |
| Burst of new players | 500 | 49 | 48 | 1.0× |
| Burst of new players | 1,000 | 94 | 93 | 1.0× |
| Burst of new players | 5,000 | 489 | 466 | 1.0× |
| Everyone past 20 s | 100 | 32 | 11 | 2.9× |
| Everyone past 20 s | 500 | 447 | 51 | 8.7× |
| Everyone past 20 s | 1,000 | 1,267 | 97 | 13.0× |
| Everyone past 20 s | 5,000 | 27,125 | 492 | 55.1× |
<!-- /table -->

The index makes no difference to a normal tick, where one Redis round trip per match takes nearly all the time. Committing matches in batches would be the next thing to try there.

The backlog case is where it matters. A tick blocks its worker, so with 5,000 overdue players the original service would have stopped answering requests for 27 seconds.

## 2. Fixed, adaptive or time-based threshold

| Policy | Allowed rating difference |
|---|---|
| Fixed | Always 100 |
| Adaptive | One shared value between 50 and 400 that follows recent waits, aiming for 5 seconds |
| Time-based | Starts at 100 for each player and reaches 400 after 20 seconds |

All three use the 20-second escalation. The simulation drives the real engine with a simulated clock and one tick per second. Every policy sees the same players arriving at the same moments, over 30 seeds of 10 minutes each. ± is a 95% confidence interval across seeds.

| Population | Arrivals |
|---|---|
| Uniform | 2 per second, ratings 800 to 1,800 |
| Concentrated | 2 per second, ratings around 1,200 (standard deviation 100) |
| Skilled minority | 2 per second, 5% of players around 2,200 and the rest around 1,200 |
| Arrival spikes | 0.5 per second, plus 100 players within 5 seconds every 2 minutes |
| Low population | One player every 10 seconds, ratings 800 to 1,800 |

<!-- table:policies -->
| Population | Policy | Avg wait (s) | P95 wait (s) | Avg rating gap | P95 rating gap | Forced matches |
|---|---|---:|---:|---:|---:|---:|
| Uniform | Fixed | 2.03 ± 0.02 | 7.4 | 48.6 ± 0.6 | 95 | 0.4% |
| Uniform | Adaptive | 3.12 ± 0.03 | 12.3 | 30.2 ± 0.5 | 65 | 1.8% |
| Uniform | Time-based | 1.58 ± 0.01 | 5.0 | 71.7 ± 0.6 | 153 | 0.0% |
| Concentrated | Fixed | 1.25 ± 0.02 | 3.7 | 49.4 ± 0.6 | 95 | 0.7% |
| Concentrated | Adaptive | 1.95 ± 0.03 | 7.1 | 27.9 ± 0.5 | 49 | 2.2% |
| Concentrated | Time-based | 1.05 ± 0.01 | 2.9 | 62.2 ± 0.6 | 129 | 0.0% |
| Skilled minority | Fixed | 1.99 ± 0.03 | 7.8 | 60.8 ± 1.2 | 98 | 3.4% |
| Skilled minority | Adaptive | 2.94 ± 0.04 | 14.2 | 41.6 ± 1.1 | 93 | 6.3% |
| Skilled minority | Time-based | 1.54 ± 0.02 | 4.8 | 76.9 ± 1.3 | 155 | 0.8% |
| Arrival spikes | Fixed | 2.43 ± 0.04 | 14.4 | 58.4 ± 1.1 | 100 | 4.8% |
| Arrival spikes | Adaptive | 2.90 ± 0.04 | 17.3 | 46.4 ± 1.2 | 140 | 5.7% |
| Arrival spikes | Time-based | 1.73 ± 0.03 | 8.1 | 74.7 ± 1.0 | 193 | 0.3% |
| Low population | Fixed | 11.14 ± 0.43 | 26.5 | 213.5 ± 12.1 | 641 | 56.5% |
| Low population | Adaptive | 10.36 ± 0.63 | 26.4 | 221.4 ± 13.4 | 641 | 46.1% |
| Low population | Time-based | 8.52 ± 0.38 | 26.3 | 227.9 ± 12.0 | 641 | 17.4% |
<!-- /table -->

![Average wait and average rating gap by population and policy](charts/policies.png)

- **Adaptive gives the fairest matches and the longest waits** in the four busier populations. With waits below its 5-second target it tightens the threshold towards 50, so it trades wait time for fairness.
- **Time-based gives the shortest waits and the widest gaps.** It almost never needs the escalation when the population is busy, because the limit has already widened by then.
- **Fixed sits between them** in the busier populations.
- **With few players the gaps end up about the same**, 214 to 228. Time-based still has the shortest average wait. The P95 wait is about 26 seconds for every policy, because players are waiting for someone to join at all.

So the adaptive policy is not better than a fixed threshold in general. It is the right choice when fairness matters more than a second or two of waiting. A weakness worth knowing: it learns only from players who matched within the threshold. If nobody can match, it gets no signal to widen, and only the escalation helps.

The simulation leaves out network delay, polling and players who give up.
