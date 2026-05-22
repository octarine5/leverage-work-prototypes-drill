# PERFORMANCE.md - p13-ads-pacing-twitter

> **Stack:** `docker compose up --build` brings up the FastAPI shim plus the
> Redis 7 sidecar that backs pacing recompute pub/sub (per ADR-M1 in
> `docs/PRODUCT.md`). The stack is self-contained; no external Redis is
> required to reproduce the numbers below or to wire up the M1 control plane.

Measured 2026-05-21 against the FastAPI shim in `app.py` (in-memory 24-shard
dict, hardcoded shard-0 leader, single uvicorn worker on an M-class laptop).
Locust headless, 20 users, 5/s ramp, 30 s hold; traffic mix per
`/tmp/p13_locustfile.py` (20 weight `/impression` POST, 5 weight `/pacing`
GET across 51 seeded campaigns of $1000 budget each).

## Results - in-memory shim (real)

| Metric                          | Value         |
| ------------------------------- | ------------- |
| Total requests                  | 4,277         |
| Failures                        | 0 (0.00%)     |
| Throughput                      | ~143 req/s    |
| p50 latency                     | 2 ms          |
| p90 latency                     | 4 ms          |
| p95 latency                     | 5 ms          |
| p99 latency                     | 8 ms          |
| Max latency                     | 20 ms         |
| Avg response size               | 147 B         |

Per-path (from `--csv`):

| Path                | p50 | p95 | p99 | Notes                                |
| ------------------- | --- | --- | --- | ------------------------------------ |
| `POST /impression`  | 2ms | 5ms | 8ms | 3,498 reqs; dominates load (~82%)    |
| `GET /pacing/{id}`  | 2ms | 4ms | 5ms | spread across 51 campaigns           |

Pacing-domain counters at end of run (scraped from `/metrics`):

- `pacing_decisions_total{outcome="served"} = 3501` -> 100% of impressions
  served, no `budget_exhausted` (we under-spent the $51k aggregate budget in
  30s of synthetic traffic).
- `pacing_overflow_dollars_count = 0` -> no overflows. The hard correctness
  SLO (overflow < 0.1%) holds in this synthetic window.
- `pacing_spend_dollars{shard}` populated for 22 of 24 shards; the two empty
  shards correspond to hash slots no seeded campaign landed in (51
  campaigns / 24 shards -> a couple of empty shards is expected).

### Read

- The shim sustains **~143 req/s on one worker** with p99 at **8 ms**.
  Against the docs/DESIGN.md SLO of **p99 < 1 ms on `/pacing/*`**, this is
  **8x over budget**, but the SLO is for a real time-based pacing service
  reading from a local in-process cache - this shim still funnels through
  FastAPI's request stack + Pydantic validation + JSON serialize, which is
  the floor for a Python ASGI service.
- The split is informative: `GET /pacing/{id}` p99 is **5 ms** while
  `POST /impression` p99 is **8 ms**. POSTs cost more because of Pydantic
  body parsing (`Impression` model) and the spend-gauge update that iterates
  the shard's campaign dict.
- Zero failures at 20 concurrent users -> the in-memory map + asyncio handler
  is correct under contention for this load. There's no shared mutable state
  across shards, so the GIL isn't fighting itself.

## Projected - real pacing tier (ZK leader + Redis)  [propsed]

These are projections from the blog post + the M1 architecture in
`docs/PRODUCT.md`. Marked clearly as **not measured here**.

| Metric                    | In-mem (real) | ZK+Redis (proj.) | Delta   |
| ------------------------- | ------------- | ---------------- | ------- |
| p50 latency               | 2 ms          | 0.3 ms           | -85%    |
| p95 latency               | 5 ms          | 0.7 ms           | -86%    |
| p99 latency               | 8 ms          | 0.9 ms           | -89%    |
| Throughput (1 worker)     | 143 rps       | ~3,000 rps       | +21x    |
| Daily-budget accuracy     | n/a           | ±2%              | -       |
| Overflow rate             | 0%(window)    | <0.1%            | -       |
| Shard leader uptime       | n/a           | 99.95%           | -       |

**Why the projected p99 collapses to <1 ms:** the real service reads pacing
params from a **per-pod local cache** populated by Redis pub/sub; it does
not call ZK on the hot path. ZK is only in the control plane (leader
election + manual override). The hot read becomes a dict lookup + minimal
serialization - same as our shim but without the Pydantic-on-every-request
overhead (use msgpack + a compiled response).

### Why this matters

1. **Decisions stay sub-ms** even when ZK is degraded. A ZK partition
   freezes the leader set but does not stall ad serving - we keep reading
   the last-published params from local cache. This is the post's headline
   property and the reason for the 24-shard + leader-election split.
2. **Overflow is bounded by the 10s recompute window.** Worst case: a shard
   leader dies right after publishing low pacing params, and the new leader
   over-corrects for 10s. The error budget (0.1%) covers two such events
   per shard per day.
3. **The 24-way shard count is the throughput cap on the publish path,
   not the read path.** Reads scale horizontally with replicas; writes are
   capped at 24 leaders, each publishing once per 10s -> 2.4 writes/s
   fleet-wide on the control plane. Trivial.

### Why this does *not* win (caveats)

- ZK adds a hard dependency that can split-brain under network partition.
  The manual-override API in `docs/SDLC.md` runbook is the escape hatch -
  not a fallback that triggers automatically.
- A 10 s recompute window means the system is *fundamentally* tolerant of
  budget overshoot up to one tick's worth of spend per campaign. For very
  low-budget campaigns ($1-$10/day) this can mean 100% overshoot in
  absolute terms. The blog post acknowledges this; the fix is a shorter
  tick for low-budget tiers, which we have not modelled.

## Reproducing

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p13_ads_pacing_twitter
python3 -m uvicorn app:app --host 127.0.0.1 --port 8410 &
UVPID=$!; sleep 3
curl -fsS http://127.0.0.1:8410/health
for i in $(seq 0 50); do
  curl -fsS -X POST http://127.0.0.1:8410/campaign/budget \
    -H "Content-Type: application/json" \
    -d "{\"campaign_id\":\"c$i\",\"daily_budget\":1000}" > /dev/null
done
cat > /tmp/p13_locustfile.py <<'PYEOF'
from locust import HttpUser, task, between
import random
class U(HttpUser):
    wait_time = between(0.05, 0.2)
    @task(20)
    def impression(self):
        self.client.post("/impression",
                         json={"campaign_id": f"c{random.randint(0,50)}",
                               "cost": random.uniform(0.1, 2)})
    @task(5)
    def pacing(self):
        self.client.get(f"/pacing/c{random.randint(0,50)}")
PYEOF
timeout 45 python3 -m locust -f /tmp/p13_locustfile.py --headless \
  -u 20 -r 5 -t 30s --host http://127.0.0.1:8410 --csv /tmp/p13_perf
kill $UVPID
```

Artifacts from the run referenced above: `/tmp/p13_perf_stats.csv`,
`/tmp/p13_locust.log`, `/tmp/p13_uvicorn.log`.

## Next levers

1. **M1 - swap in Redis + ZK leader election.** Redis is already wired into
   `docker-compose.yml` (`REDIS_URL=redis://redis:6379/0`); the remaining
   work is the ZK leader-election control plane and porting the publish path
   off the in-memory shard dict. Removes the in-process single point of
   failure with no change in read latency for clients (still a local-cache
   read) but unlocks horizontal pod scaling.
2. **M2 - time-based recompute (10s tick).** Replaces the naive
   `spent + cost > budget` guard with the throttle from
   `main.py::compute_pacing_params`. This is the real pacing algorithm.
3. **Experiment storage packing** (per the blog post): one Redis key per
   campaign holds all experiments -> projected 60% read-traffic reduction
   on the experiment fetch path. Modelled in `main.py`, not yet in `app.py`.
4. **msgpack response bodies** + drop the Pydantic body model in favour of
   manual `await request.json()` on `/impression` - removes the validation
   tax and should pull p99 from 8 ms toward the 1-2 ms floor we'd want
   before adding any real downstream calls.
