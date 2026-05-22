# SDLC — RAMEN-Style Push Platform

Status: design prototype. Companion to `PRODUCT.md` and `DESIGN.md`.
Captures how this service is built, tested, shipped, and operated.

## 1. Repo layout (target)

```
p10_uber_push_platform/
├── app.py                        # FastAPI shim (POST /push, /ack, GET /pending, /status)
├── ramen_proto_benchmark.py      # in-process baseline vs improved benchmark
├── monitoring/observability.py   # Prometheus + OTLP wiring
├── docs/{PROPOSAL,DESIGN,PRODUCT,SDLC,PERFORMANCE}.md
└── src/push_platform/            # production modules (sketched in DESIGN.md §3)
    ├── transport_sse.py
    ├── transport_grpc.py
    ├── inflight.py
    ├── dispatcher.py
    ├── flow_control.py
    └── observability.py
```

## 2. Branch + review flow

- Trunk-based; short-lived feature branches.
- Required reviewers: 1 platform-eng + 1 SRE for any change to
  `transport_*`, `inflight.py`, or `flow_control.py`.
- ADR change → DESIGN.md update in the same PR.

## 3. Test strategy

| Layer | Tool | What it covers | Gate |
|---|---|---|---|
| Unit | pytest | inflight clear-per-ack, dispatcher routing | PR blocking |
| Property | hypothesis | inflight invariants under random ack order | PR blocking |
| Integration | pytest + httpx | FastAPI shim (`/push`, `/ack`, `/pending`) | PR blocking |
| Load | locust | ack-lag p99, RPS under 20 concurrent users | nightly |
| Benchmark | `ramen_proto_benchmark.py` | baseline-SSE vs improved-gRPC ack-lag delta | weekly |
| Soak | k6 | 24 h streams; inflight gauge must stay flat | pre-release |

Coverage target: 80% on `inflight.py` and `dispatcher.py` (the memory-critical
modules); 60% elsewhere.

## 4. CI/CD

1. `ruff check` + `mypy --strict` on `src/push_platform/`.
2. Unit + integration tests.
3. Container build → staging deploy.
4. Locust smoke (30 s, 20 users) gates promotion to prod.
5. Prod deploy via cohort feature flag (see PRODUCT.md §Rollout).

## 5. Observability contract

Metrics emitted (names are stable; renames require dashboard + alert update):

- `ack_lag_seconds` histogram — primary SLI for ADR-001.
- `inflight_bytes` gauge per connection — bounds memory.
- `ack_calls_total` counter — drops to ~0 once gRPC inline acks land.
- `stream_drop_rate` derived from connect/disconnect counters.
- HTTP + tracing wired by `monitoring/observability.py`.

Dashboards: ack-lag p50/p99, inflight per cohort, stream uptime, cost / 1B
notifications.

## 6. On-call & runbook hooks

| Symptom | Probable cause | First action |
|---|---|---|
| `ack_lag_seconds` p99 > 2 s | flow-control window too small / HOL | tune window; if persists, flip cohort to SSE |
| `inflight_bytes` climbing | ack path broken | force-disconnect affected conns; check ADR-002 clear logic |
| `reconnect_rate` spike | client bug | flip feature flag back to SSE (ADR-003) |
| `stream_drop_rate` spike | edge LB | page platform-LB; sticky-routing check |

## 7. Change-management cadence

- Weekly: review error-budget burn vs DESIGN.md §1 SLO table.
- Monthly: ADR review; revisit open questions in DESIGN.md §6.
- Per-release: confirm SSE fallback still green (ADR-003).

---
*Last updated: 2026-05-21. Owner: Push Platform Eng + SRE.*
