# SDLC.md — Netflix Ads Event Pipeline

## Lifecycle Stages

### 1. Design
- ADRs for token shape (reference vs inline), registry consistency model (eventually-consistent w/ TTL cache), and publisher fan-out (single decrypt → N consumers).
- Schema review with Analytics + FinOps before any registry field is added; new fields go to the registry, **not** the token.

### 2. Build
- FastAPI shim (`app.py`) backs local dev + integration tests. Production publisher is a Flink job consuming Kafka.
- Registry is a versioned KV (DynamoDB-style) seeded from the ad-serving control plane; the shim ships an in-memory equivalent for prototyping.
- Hooks: `pre-commit` runs `ruff`, `pytest -q`, and a token-size lint asserting no field outside the allowlist enters the wire schema.

### 3. Test
- Unit tests cover token mint + registry lookup + unknown ad_id rejection.
- Locust load test (`/tmp/p11_locustfile.py`) drives `POST /event` + `GET /status` at 20 concurrent users for 30s; baseline target ≥ 2k rps, p95 < 50 ms.
- Contract tests: Analytics warehouse schema diff blocks merge if a registry field is removed without deprecation window.

### 4. Release
- Canary 1% → 10% → 100% partition-by-partition. Rollback = stop consumer + replay from saved Kafka offset checkpoint (ADR-003 style "batch_start_pointer").
- Feature flag `publisher.reference_tokens` lets us A/B inline vs reference tokens to validate FinOps wins.

### 5. Operate
- SLOs in `monitoring/observability.py`: `http_request_duration_seconds`, `freshness_lag_seconds`, plus domain counters for parse/enrich/registry-miss.
- Runbook covers: registry cold-cache, publisher consumer lag, Kafka partition skew, vendor callback retry storms.
- On-call rotation: Ads Platform owns publisher; Analytics owns sink correctness; FinOps owns cost dashboards.

### 6. Iterate
- Quarterly token-size audit (drift hunt). Any new tag pushed to registry must include `cost_per_billion_events` estimate signed off by FinOps.

## Roles & Reviews
- Code review: 1 platform eng + 1 domain consumer (analytics or vendor handler).
- Architectural review: required when changing token schema, registry consistency, or fan-out topology.
