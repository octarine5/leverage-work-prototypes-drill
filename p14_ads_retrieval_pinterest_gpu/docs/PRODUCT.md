# PRODUCT.md - p14-ads-retrieval-pinterest-gpu

## Mission
Serve sub-50ms candidate ad retrieval over a 1B-item index by routing head
queries through a KV cache and tail queries through a GPU residual ANN, with a
CPU fallback for resilience. The prototype here is the CPU NumPy proxy of the
production GPU pipeline.

## Personas

### Ads ML Engineer ("Aanya")
Owns the embedding model + GPU index build. Cares about recall@1000, embedding
freshness, A/B tooling.
- Pain: long iteration cycles (rebuild index = 6h). Wants shadow-eval gates.
- Win: a `/retrieve` API stable enough to swap the index under it without
  client churn.

### Retrieval Ops ("Rohan")
Runs the service 24/7. Cares about p99, error rate, GPU OOM and embedding-
refresh lag.
- Pain: opaque "GPU just slow today" incidents; can't tell head/tail split.
- Win: `retrieval_served_path_total` Prometheus counter exposes hot/cold split
  in real time; runbook covers OOM + stuck refresh.

### FinOps ("Fatima")
Owns the GPU budget. Cares about $/query and idle GPU capacity.
- Pain: GPUs reserved for peak sit at 25% util off-peak.
- Win: KV-hit ratio + GPU utilization in the same Grafana board; right-size
  reservations by hour.

## Features

### Now (prototype)
- `POST /retrieve` - single query, top-K dot-product over a NumPy index.
- `POST /batch_retrieve` - list of queries, sequential (no batching yet).
- `GET /index/status` - size + dim, for warm-up probes.
- `GET /health`, `/ready`, `/metrics` - via `monitoring/observability.py`.

### Next (Wave-4)
- Hybrid CPU+GPU routing: head queries -> KV blob, tail -> GPU ANN, with CPU
  fallback when GPU SLO budget is burned.
- True batch endpoint that fuses requests on the GPU side (target: 8x
  throughput vs sequential).
- Per-`model_version` index slots so we can shadow-eval a new embedding
  alongside the live one.

### Later
- Live index refresh (drop in a new shard without restart).
- Multi-tenant quotas + per-advertiser recall reporting.
- Cross-region replicas with a hedged-request client.

## Roadmap to real GPU index

1. **M0 - today.** CPU NumPy single-file prototype + FastAPI shim. Validates
   API contract and load-test harness.
2. **M1 - 4 weeks.** Replace NumPy matmul with FAISS-GPU IVF-PQ index on a
   single A10. Maintain identical API. Target recall@1000 >= 0.92, p99 < 50ms
   at 200 QPS.
3. **M2 - 8 weeks.** Two-tier routing (KV head + GPU tail) with served-path
   metric. Target p99 < 35ms.
4. **M3 - 12 weeks.** Live refresh + shadow-eval gate in CI. Target zero-
   downtime weekly index swaps.
5. **M4 - 16 weeks.** Multi-region + hedged client. Target 99.99% availability.

## Success metrics

| Metric              | Today  | M1     | M3     |
| ------------------- | ------ | ------ | ------ |
| p99 latency         | 60ms   | 50ms   | 35ms   |
| recall@1000         | n/a    | 0.92   | 0.95   |
| $ / 1k queries      | $0.40  | $0.18  | $0.10  |
| index swap downtime | full   | <30s   | 0s     |
