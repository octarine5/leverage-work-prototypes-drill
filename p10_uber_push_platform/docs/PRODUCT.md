# Product — RAMEN-Style Push Platform

Status: design prototype. Companion to `DESIGN.md` and `PROPOSAL.md`.
Aligns the SSE→gRPC migration with the platform user base.

## Problem

Uber's RAMEN push fabric originally delivered messages via SSE (server→client
only) with periodic batched acks over a separate HTTP endpoint. The 30-second
ack window left dispatch, payments, and trip events in an opaque "sent but
not confirmed" state — long enough that resend logic produced duplicate
notifications and inflight memory ballooned in the fleet. The platform needs
a transport that delivers a message and confirms it on the same channel in
under a second so downstream products can trust delivery semantics.

## Personas

### 1. Mobile app dev integrating push (primary consumer)
- Owns rider / driver / Eats client code paths.
- Needs: a stable client SDK that surfaces "delivered + acked" as a single
  event; consistent reconnect behavior; backwards-compat during SSE→gRPC
  cutover.
- Anti-need: protocol churn that forces every app team to refactor.
- Success: integration takes <1 sprint; no duplicate-notification bugs filed
  against their consumer.

### 2. Platform engineer (owner of this service)
- Owns `transport_grpc.py`, `inflight.py`, `dispatcher.py`.
- Needs: per-connection inflight cap, bidirectional gRPC plumbing, feature
  flag to flip between SSE and gRPC transports per recipient cohort.
- Anti-need: silent transport regression that only shows up under fleet load.
- Success: gRPC carries ≥99% of traffic, ack-lag p99 <1 s, fleet memory flat
  vs. SSE baseline.

### 3. SRE on call for push fabric
- Owns alerts, rollback, and the SSE fallback.
- Needs: SLO dashboards on `ack_lag_seconds`, `inflight_bytes`,
  `stream_drop_rate`; a single flag flip to revert to SSE; runbook for HOL
  blocking and edge-LB stream drops.
- Anti-need: a regression that requires code revert + redeploy.
- Success: any incident is contained by flag flip in <5 min; error budget
  burn stays inside DESIGN.md SLO table.

## Value & non-goals

| In scope | Out of scope |
|---|---|
| SSE → gRPC bidi cutover with per-message ack | QUIC/Cronet transport (separate workstream) |
| Per-connection inflight cap + immediate clear-on-ack | Push payload schema redesign |
| Feature-flagged rollout with SSE fallback | Cross-region failover semantics |
| Prometheus SLIs that match DESIGN.md table | Long-tail offline recipient persistence policy |

## Success metrics (product view, mirrors DESIGN.md SLOs)

- ack-lag p99 < 1 s (was ~30 s on SSE batched ack).
- inflight bytes / conn < 100 KB steady-state.
- concurrent streams ≥ 10 M without fleet memory regression.
- duplicate-notification bug reports filed by app teams trending to zero.

## Rollout

1. Dual-stack SSE + gRPC behind feature flag.
2. Cohort ramp: 1% → 10% → 50% → 100% by recipient_id hash.
3. Watch `ack_lag_seconds{quantile="0.99"}` and `inflight_bytes` per cohort.
4. Hold SSE fallback for one full release after gRPC GA (ADR-003).

---
*Last updated: 2026-05-21. Owner: Push Platform PM + Platform Eng.*
