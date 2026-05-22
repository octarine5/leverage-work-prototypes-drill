# PERFORMANCE.md — Multi-Stage Ads Ranking DAG

> Real numbers from the in-memory cascade prototype on a single host. Production-scale numbers marked with the geometric-instrument symbol below are *modelled*, not measured.
>
> 📐 = back-of-envelope projection, not a load-test result.

## 1. Test environment (real run, 2026-05-21)

| Item | Value |
|---|---|
| Binary | `app.py` (FastAPI, single uvicorn worker) |
| Host | macOS, single process, in-memory inventory |
| Inventory | 2,000 synthetic ads, 20 categories |
| Stages | pre-filter → ensemble retrieval → bounded scoring (top 100) → diversity (one per cat) |
| Load | Locust headless, 20 users, spawn 5/s, 30 s |
| Endpoint | `POST /rank {"user_id":"u<rnd>","n":50}` |

## 2. Measured results — single host

| Metric | Value | Source |
|---|---|---|
| Total requests | 4,275 | locust stdout |
| Failures | 0 (0.00%) | locust stdout |
| Throughput | ~150 RPS (avg 143.69 RPS over full window) | locust CSV |
| p50 latency | 4 ms | locust percentile table |
| p95 latency | 8 ms | locust percentile table |
| p99 latency | 12 ms | locust percentile table |
| p99.9 latency | 19 ms | locust percentile table |
| Max latency | 22 ms | locust percentile table |
| Min latency | 2 ms | locust CSV |
| Avg latency | 3.93 ms | locust CSV |

**Reading.** The full four-stage cascade fits comfortably under the p99=200 ms SLO from `DESIGN.md` by a factor of ~16x — because the prototype's inventory is 2k, not 50M. The point of the run is to confirm DAG *shape* and observability wiring, not absolute latency.

## 3. Per-stage cost on the prototype (real)

Average cardinality at each stage exit (from `/rank` response `stages` field, observed by smoke call):

| Stage | Items out | Cost shape | Bottleneck if scaled |
|---|---|---|---|
| Pre-filter | ~1,800 (drop ~10%) | O(N) linear scan | RAM bandwidth |
| Ensemble retrieval | 500 | O(N log N) sort | Becomes ANN/IVF/HNSW at scale |
| Bounded scoring | 100 | O(K log K) sort | Heavy NN inference at scale |
| Diversity | ≤ 50 (≤ 20 unique cats) | O(K) loop | Trivial |

## 4. 📐 Production-scale projection (modelled, NOT measured)

Going from 2k ads in-memory to a 50M-item catalog at 50k QPS:

| Lever | Prototype today | 📐 Production target | Why |
|---|---|---|---|
| Inventory | 2k (RAM list) | 50M (sharded store) | Realistic ads + search catalog |
| Pre-filter | python list-comp | 📐 bitmap on shard, < 2 ms p99 | Vectorized eligibility mask |
| Retrieval | sort N=2k by score | 📐 ANN top-k=700 per source, parallel 3 sources, < 25 ms p99 | HNSW / IVF-PQ + CF + popularity |
| k-merge cap | implicit (500) | 📐 explicit cap 1.5k entering heavy scorer | Latency floor lever per `DESIGN.md` ADR-003 |
| Heavy scoring | python `ctr` sort | 📐 GPU NN at 1.5k items/req, < 80 ms p99 | Real scorer |
| Diversity | one-per-cat | 📐 MMR with weight 0.3, < 5 ms p99 | Listwise ordering |
| **End-to-end p99** | **12 ms (real)** | **📐 < 200 ms (target)** | Sum of above + slack |
| Sustained QPS | 150 RPS / 1 worker | 📐 ≥ 50k QPS / fleet | Horizontal scale + sharded retrieval |
| Cost | n/a | 📐 < $12 / 1M rankings | FinOps target from `PROPOSAL.md` |

📐 Latency budget allocation for the 200 ms p99:

```
 5 ms  pre-filter (vectorized eligibility)
25 ms  retrieval ensemble (3 parallel branches, slowest wins)
10 ms  merge + cheap pre-score + k-cap to 1.5k
80 ms  heavy scoring (GPU NN on 1.5k candidates)
 5 ms  continuous filter (post-score eligibility)
 5 ms  diversity ordering
20 ms  network + serialization
50 ms  headroom + tail
────
200 ms p99 target
```

## 5. What the prototype proves (and does not)

**Proves (real):**
- DAG shape executes end-to-end without errors.
- Observability hooks (`/health`, `/metrics`) work with the shared `observability` module.
- Four stages compose cleanly in a single request.
- Locust harness + Prometheus scrape both work for this service.

**Does not prove (📐 only):**
- Latency at 50M inventory.
- Per-stage GPU cost.
- Recall@k of real retrievers.
- Cold-start coverage on real users.
- Cost per 1M rankings.

These need a follow-up load test against a sharded retrieval store and a real scorer — out of scope for the prototype.

## 6. Next perf milestones

1. Swap in real ANN index (HNSW), measure retrieval p99 in isolation.
2. Bench heavy scorer alone at varying k (500 / 1k / 1.5k / 2k) to pick the cap.
3. Run the cascade against a 1M-ad fixture to find the first scale break.
4. Wire per-stage histogram into Prometheus; verify panels.
5. Chaos: kill one retrieval branch under load — verify breaker + DAG continuation (per `SDLC.md` chaos test).

---
*Last updated: 2026-05-21. Numbers in section 2 are real; numbers tagged 📐 in section 4 are projections only.*
