# RAMEN-Style Push Platform (SSE → gRPC) — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Our existing SSE/HTTP-1.1 push platform batches client acks every 30 s, leaving delivery state unknown for up to half a minute. Time-sensitive messages (driver ping, dispatch, surge update, payment confirmation) can't be safely resent because we don't know what landed. Inflight queues balloon under bursty load; large (>1 MB) payloads cause head-of-line blocking. We need real-time delivery visibility and lower inflight memory at the same scale.

**Primary users / consumers.** Marketplace dispatch, payments, support messaging, notifications fan-out. ~10M concurrent connections in steady state.

**Existing alternatives.** SSE + periodic ack (today; the problem), polling (terrible UX), Firebase/APNs (no on-prem control, no business-event semantics), in-house but kept on SSE (avoids the gRPC ops lift but doesn't fix correctness).

**Success criteria (12-month).** Ack-confirmation lag p99 < 1 s (vs 30 s baseline); inflight queue memory cut 10x; zero unknown-state messages for time-sensitive classes; zero downtime cutover with SSE fallback.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Real-time push / messaging infra | $12B | Real-time engagement infra 2026 forecast |
| **SAM** | Large-fleet bidirectional push | $2.5B | Major marketplaces + comms platforms |
| **SOM** | Internal capture | $30M | Internal cross-product consolidation |
| **Internal value** | Marketplace efficiency + ops savings | $20M/yr | $12M dispatch-latency revenue + $8M infra consolidation |

**Demand signal.** Dispatch, payments, and support comms have all asked for sub-second delivery visibility; total fan-out is 10M+ steady connections.

## 3. Infra performance boost (quantified)

Baseline = SSE/HTTP-1.1 with `/ramen/ack` every 30s.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Ack-confirmation lag p99 | ~30 s | < 1 s | -97% | gRPC bidirectional stream w/ real-time acks |
| Inflight queue bytes (per conn) | ~MB scale | <100 KB | -90%+ | Per-message inflight clear |
| Ack call overhead | hundreds/s | 0 (rides stream) | -100% | Acks on same stream |
| Notification delivery p99 | ~32 s | <1.5 s | -95% | Stream-side ack + faster resend |
| Concurrent connections | 10M | 10M+ | + | Same fleet, less per-conn memory |
| HOL blocking on large payloads | frequent | rare | + | gRPC flow control + separate streams |

**Why these numbers are achievable.**
- gRPC bidirectional streaming gives per-message ack on the same connection; no second HTTP path needed.
- Inflight memory drops because we clear per-message instead of per-batch.
- Separate streams + flow control mitigate HOL blocking from occasional >1 MB payloads.

## 4. Risk & non-goals

- **Non-goals.** Not modeling QUIC/Cronet connect-latency wins (separate workstream); no client SDK rewrite for non-mobile platforms in v1.
- **Top risks.** gRPC stream-write concurrency bugs; flow-control deadlocks under burst; SSE fallback path rotting if not exercised.
- **Migration cost.** ~6 months gradual cutover with feature flags; client SDK updates required.

## 5. Decision asks

- [ ] Headcount: 6 eng for 12 months (server, client SDK, SRE).
- [ ] Budget: $1.5M for fleet + edge load balancer changes.
- [ ] Cross-team dependency from: mobile SDK, network/edge, every product surface consuming push.

---
*Last updated: 2026-05-21. Owner: Push Platform.*
