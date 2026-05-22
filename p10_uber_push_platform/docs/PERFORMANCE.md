# Performance — RAMEN-Style Push Platform

Status: design prototype. Real numbers below come from the in-memory
FastAPI shim (`app.py`) under Locust. Numbers behind the slide-rule marker
(📐) are projected from the design and are **not** measured here — production
bidirectional gRPC behavior at fleet scale is out of scope for this drill.

## 1. Measured — FastAPI shim under Locust (real)

**Setup.**
- `uvicorn app:app --host 127.0.0.1 --port 8407` (single worker, asyncio).
- Locust: 20 users, spawn rate 5/s, 30 s steady, `locustfile.py`
  (15:10:2 weight push/ack/status).
- Host: macOS / Python 3.14, single process, loopback.

**Aggregate (4,331 requests, 0 failures).**

| Metric | Value |
|---|---|
| Throughput | ~148 RPS aggregate |
| `POST /push` count | 2,402 (~82 RPS) |
| `GET /status` count | 305 (~10 RPS) |
| Per-msg `POST /ack/{mid}` paths | ~1,600 unique mids exercised |
| Median latency (all) | 2 ms |
| p95 latency (all) | 4 ms |
| p99 latency (all) | 6 ms |
| p99.9 latency (all) | 18 ms |
| Max latency | 29 ms |
| Failures | 0 / 4,331 |

**`POST /push` only.**

| Metric | Value |
|---|---|
| Count | 2,402 |
| Median | 2 ms |
| p95 | 4 ms |
| p99 | 6 ms |
| Max | 29 ms |

**Read.** A single uvicorn worker handles the push+ack pattern at ~150 RPS
with p99 < 10 ms when state is a Python dict on loopback. This validates the
ADR-002 invariant: **per-message ack does not add user-visible latency to
the push path**. Memory is unbounded by design in the shim — production
would cap per-conn inflight (DESIGN.md §5).

## 2. Projected — production gRPC bidi push at scale (📐)

These targets are from DESIGN.md §1 and are restated here so perf reviewers
can map shim numbers to the eventual SLO surface.

| Dimension | Projected target | Basis |
|---|---|---|
| 📐 ack-lag p99 | < 1 s | inline ack on same stream; no batched HTTP round-trip |
| 📐 ack-lag p99 (SSE baseline) | ~30 s | batched `/ramen/ack` interval (was the problem) |
| 📐 delivery p99 | < 1.5 s | end-to-end timer; dispatch requirement |
| 📐 inflight bytes / conn | < 100 KB | per-conn cap + clear-on-ack (ADR-002) |
| 📐 concurrent streams | ≥ 10 M | fleet horizontal scale; assumes flow control holds HOL |
| 📐 stream uptime | ≥ 99.95% | edge-LB sticky routing required |
| 📐 cost | < $40 / 1B notifications | fleet + edge amortized |

📐 Per `ramen_proto_benchmark.py` (in-process model, not on the wire), the
improved gRPC-style session collapses ack-lag from the SSE 30 s batch
window to ~one tick (effectively sub-second), at the cost of stream-write
synchronization on each ack.

## 3. Gaps the shim does *not* measure

- Real bidirectional flow control / HOL blocking under slow consumers.
- Per-connection memory under 10 M concurrent streams.
- Edge LB stream-drop behavior; reconnect storms.
- SSE → gRPC cohort cutover under live traffic (PRODUCT.md §Rollout).
- Cross-AZ / cross-region failover latency.

These belong in a wire-level benchmark (gRPC + envoy + a load generator
holding open streams), not a FastAPI shim.

## 4. What "good" looks like next

1. Replace the Python-dict inflight with `inflight.py` (DESIGN.md §3),
   wire `inflight_bytes` gauge, re-run shim — gauge must stay flat.
2. Stand up a gRPC bidi prototype, run `ramen_proto_benchmark.py` on the
   wire, confirm ack-lag p99 < 1 s with ≥ 1 k concurrent streams.
3. Add a soak (24 h) before any cohort > 1%.

---
*Last updated: 2026-05-21. Owner: Push Platform Eng.*
