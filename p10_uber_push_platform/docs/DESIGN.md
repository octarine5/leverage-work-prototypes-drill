# RAMEN-Style Push Platform (SSE → gRPC) — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | notification delivery p50 | < 200 ms | end-to-end timer | — | > 500 ms |
| Latency | notification delivery p99 | < 1.5 s | end-to-end timer | 0.1% | > 3 s |
| Lag | ack-confirmation p99 | < 1 s | `ack_lag_seconds{quantile="0.99"}` | 0.1% | > 2 s |
| Memory | inflight bytes / conn | < 100 KB | gauge per conn | — | > 1 MB |
| Scale | concurrent connections | ≥ 10M | active streams | — | < 7M (degraded) |
| Availability | stream uptime | ≥ 99.95% | `1 - stream_drop_rate` | 22 min/mo | < 99.9% |
| Cost | $ / 1B notifications | < $40 | (fleet$ + edge$) / 1B | — | > $60 |

**SLO derivation.** Ack lag <1s is the threshold below which resend logic for dispatch/payments is safe. Inflight bytes <100KB keeps fleet memory linear. Delivery p99 <1.5s is what marketplace dispatch requires.

## 2. Interface

### 2.1 Streaming API (sketch from `ramen_proto_benchmark.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| gRPC | `/PushService/StreamMessages` | Bidirectional stream: server pushes msg, client acks | server: `Message{id, payload, class}` | client: `Ack{id, ts}` | stream error |
| POST | `/v1/push` | Server-side enqueue for a recipient | `{recipient_id, payload, class}` | `{msg_id, enqueued: true}` | 4xx |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `push.enqueue` | in | `{recipient_id, payload, class, ttl}` | recipient_id | 7 d |
| `push.delivered` | out | `{msg_id, recipient_id, ack_ts}` | recipient_id | 30 d |
| `push.failed` | out | `{msg_id, reason, retries}` | recipient_id | 30 d |

### 2.3 Backwards-compatibility policy

- gRPC service additive within major; new fields optional.
- Message classes versioned per consumer team.
- SSE fallback service kept for at least one full release after gRPC GA.

## 3. Module map

Sketched from `ramen_proto_benchmark.py`:

```
src/push_platform/
├── transport_sse.py     # legacy SSE + /ramen/ack (baseline)
├── transport_grpc.py    # bidirectional stream + inline ack (improved)
├── inflight.py          # per-conn inflight queue + clear logic
├── dispatcher.py        # enqueue → recipient stream routing
├── flow_control.py      # backpressure + HOL-blocking mitigation
├── benchmark.py         # baseline vs improved ack lag + inflight
└── observability.py     # metrics: ack_lag, inflight_bytes, ack_calls
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `transport_sse.py` | Legacy path | client wire format | Kept for fallback |
| `transport_grpc.py` | Primary path | gRPC service def | Versioned |
| `inflight.py` | Per-conn outstanding messages | clear per ack | Memory-sensitive |
| `dispatcher.py` | Enqueue → stream | recipient routing | Stateful per conn |
| `flow_control.py` | Backpressure | window per stream | Prevents HOL block |

Dependency direction: `dispatcher → transport_*  → inflight + flow_control`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Bidirectional gRPC stream over SSE + separate ack path

- **Context.** SSE is unidirectional; acks must travel a second HTTP path; batching them caused 30 s delivery-state opacity.
- **Options considered.**
  1. Keep SSE + per-message ack via HTTP/1.1 (high overhead).
  2. SSE + WebSocket back-channel (two connections; complex).
  3. gRPC bidirectional stream — acks on same channel.
- **Decision.** Option 3.
- **Trade-off accepted.** gRPC server/client complexity (flow control, stream lifecycle); harder edge LB story.
- **Reversal cost.** Medium — SSE fallback still exists.

### ADR-002 — Per-message inflight clear (vs per-batch)

- **Context.** Inflight queues holding 30 s of messages drove fleet memory; per-message ack lets us clear immediately.
- **Options considered.**
  1. Clear per batch (baseline).
  2. Clear per message (chosen).
  3. Time-window-based clear.
- **Decision.** Option 2 — ack triggers clear.
- **Trade-off accepted.** Stream-write synchronization overhead.
- **Reversal cost.** Low.

### ADR-003 — Keep SSE as documented fallback for fast rollback

- **Context.** gRPC cutover is high-blast-radius; we need a clean revert path.
- **Options considered.**
  1. Hard cutover.
  2. Feature-flagged rollout with SSE fallback (chosen).
  3. Dual-write both transports forever.
- **Decision.** Option 2 — flag-driven, SSE kept healthy for one release post-GA.
- **Trade-off accepted.** Two transports to maintain during cutover window.
- **Reversal cost.** Low — flip the flag.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Stream stuck (HOL) | per-msg latency alert | flow-control window tune + split stream | service |
| Memory leak on inflight | inflight_bytes gauge climb | per-conn cap + force-disconnect | service |
| gRPC client bug spikes reconnects | reconnect_rate alert | flag back to SSE | service |
| Edge LB drops streams | stream_drop_rate | LB config + sticky routing | platform |
| Burst overload | enqueue_lag spike | drop low-priority class | service |

## 6. Open questions

- QUIC/Cronet transport — separate workstream or fold in?
- Long-tail recipient with persistent disconnect — how long to keep inflight before drop?

---
*Last updated: 2026-05-21. Owner: Push Platform.*
