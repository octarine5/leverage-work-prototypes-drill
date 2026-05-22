# PRODUCT.md — Netflix Ads Event Pipeline

## Problem
Netflix's ads stack emits billions of impression / click / quartile / conversion events per day to power frequency capping, billing, vendor callbacks, and analytics. Early iterations shipped *fat tokens* (tracking URLs, pricing, creative metadata inlined into each event), which forced every downstream consumer to decrypt → parse → enrich → hash redundantly. Tokens ballooned past device-side size limits and Kafka throughput plateaued.

## Solution
A reference-token pipeline plus a centralized **Ads Metadata Registry**:

- Tokens carry only `{ad_id, metadata_id, event_name}` — bounded, ~10x smaller.
- A single **Ads Event Publisher** decrypts/enriches/hashes **once**, then fans out a unified event to all consumers (frequency cap, metrics, vendor callbacks, billing).
- Registry holds tracking URLs, creative, campaign, and pricing keyed by `metadata_id`.

This prototype exposes a slim HTTP shim: `POST /event` validates ad_id against the registry and mints a reference token; `GET /registry/{ad_id}` returns metadata for downstream enrichment; `/events`, `/status`, `/metrics`, `/health` round out operations.

## Personas
1. **Ads Platform Engineer** — owns Kafka topics, the Publisher, and the registry. Cares about p99 enrich latency, token size budget, and consumer fan-out correctness.
2. **FinOps** — tracks $/billion-events on Kafka brokers + Flink consumers. Reference tokens directly reduce broker storage, network, and decrypt CPU.
3. **Analytics Team** — consumes the unified event stream into the warehouse for attribution and reach/frequency dashboards. Wants schema stability and idempotent dedup.

## Success Metrics
- Avg token size ≤ 200 B; p95 ≤ 300 B.
- Publisher enrich p99 ≤ 5 ms; end-to-end produced→indexed lag p95 ≤ 2 s.
- Parse/decrypt ops reduced ≥ 60% vs baseline (one decrypt per event, not per consumer).
- Registry lookup hit rate ≥ 99.9% (cold-miss falls back to control plane fetch).

## Non-Goals
Bidding, ad serving, creative approval, identity resolution. This pipeline begins **after** an ad is served; it transports + enriches the resulting events.
