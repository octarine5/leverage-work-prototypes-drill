# SDLC — Billion-Scale Vector Index on OpenSearch

How a change moves from idea to production for `app.py` (proxy) and the eventual OpenSearch+FAISS cluster it stands in for. Companion to `PRODUCT.md` and `DESIGN.md`.

## 1. Change taxonomy

| Class | Examples | Risk | Path |
|---|---|---|---|
| **Index-knob** | `refresh_interval`, `flush_threshold_mb`, `segments_per_tier`, `index_thread_qty` | Med (ingest perf + I/O amp) | shadow → canary index → blue/green swap |
| **Cluster-shape** | shards, replicas, node count, instance type | High (p99 cliff, heap fit) | staging soak → 10% prod traffic → ramp |
| **API contract** | `/v1/knn/search` schema, batch endpoint | Med | additive only; `/v2/` for breaking; consumer pin |
| **Embedding schema** | dim change (e.g. 400 → 768) | High (recall, memory) | new index name + alias swap after recall gate |
| **Library bump** | OpenSearch minor, FAISS, Lucene | Med | full ingest soak on staging; recall regression check |
| **App code** (`app.py`, `observability.py`) | route, metric, validation | Low | unit + perf smoke; standard CI |

## 2. Branch & release flow

```
feature/* ── PR ──► main ── tag vX.Y.Z ──► staging ── soak 24h ──► canary 5% ──► 25% ──► 100%
                                                                    │
                                                                    └─► auto-rollback on recall<0.92 or p99>180ms
```

- Trunk-based; PRs ≤ 400 lines; squash merge.
- Every merge to `main` is a candidate release; SemVer; release notes auto-generated.
- Tags drive staging deploy. Promotion to prod is **manual** for cluster-shape changes, **automated** (with gates) for index-knob and app code.

## 3. CI pipeline (per PR)

1. **Lint + format** — ruff, mypy strict.
2. **Unit tests** — `pytest`; cover the proxy `argpartition` path and observability wiring.
3. **Sim tests** — run `uber_opensearch_vector_tuning_sim.py::baseline_and_tuned_cases` and assert tuned p99 < baseline p99 (regression guard on the formulas themselves).
4. **Perf smoke** — boot `app:app`, run 30-s Locust at 20 concurrent users, assert p95 < 50 ms for the NumPy proxy (see `PERFORMANCE.md`).
5. **Contract tests** — `httpx` against `/search`, `/status`, `/health`, `/ready`, `/metrics`.
6. **Docs build** — markdown lint + dead-link check on `docs/*.md`.

## 4. Pre-prod environments

| Env | Purpose | Data | Traffic | Gate to next |
|---|---|---|---|---|
| **Local** | dev loop | proxy 50k vectors | hand | unit + smoke green |
| **Staging** | full cluster, scaled-down | 100M real vectors | replay 10% prod | 24 h soak, recall ≥ 0.94 |
| **Canary** | 1 of 100 nodes | 1B real | 5% prod | p99 < 130 ms 1 h |
| **Prod** | full | 1B real | 100% | — |

## 5. Release gates (must all pass before alias-swap to a new index)

1. **Recall gate** — recall@10 ≥ 0.95 on held-out 10k queries vs brute-force.
2. **Latency gate** — p99 < 120 ms over 1 h at staging-replayed traffic.
3. **Heap-fit gate** — `knn_graph_bytes / node_heap_bytes` < 0.85 per node (memory-fit cliff in `simulate_query`).
4. **Merge-backlog gate** — `merge_queue_depth` < 50 segments per shard for 10 min.
5. **Cost gate** — projected $/1M queries ≤ $0.30.

Any failure → block swap; old alias remains.

## 6. Operational hygiene

- **Runbooks** keyed to alerts (heap pressure, merge storm, recall drift, p99 spike).
- **Backups**: snapshots to S3 every 6 h; restore drills monthly.
- **Capacity planning**: re-run `simulate_query` quarterly with projected docs/QPS/K; widen shards before measured saturation.
- **Postmortems**: blameless; required for any SLO breach > 1 h.
- **On-call**: SRE primary, search platform secondary; ML eng pageable only for embedding-schema incidents.

## 7. Versioning

| Artifact | Scheme | Notes |
|---|---|---|
| API | `/v1/`, `/v2/` | additive within major; consumers pin to alias not raw index |
| Embedding schema | `schema_v=1.0.0` in payload | new dim → new index, swap after recall gate |
| Index | `vectors-YYYYMMDD-HHmm-{schema_v}` | alias `vectors-live` flips |
| Service | SemVer (`p3-billion-vector-index v0.1.0`) | matches git tag |

## 8. Risks tracked in SDLC

| Risk | Detection | Mitigation |
|---|---|---|
| Memory-fit cliff after silent growth | heap-fit gate + Grafana panel | pre-emptive shard split |
| Merge storm from too-aggressive refresh | merge-backlog gate | revert refresh knob; force-merge off-peak |
| Recall regression from FAISS bump | recall gate pre-swap | hold alias; roll back library |
| Cost creep from idle replicas | weekly cost report | scale replicas with QPS percentile, not peak |
| Bad embedding rollout from ML team | recall gate + 24 h dual-index | alias rollback in <2 min |
