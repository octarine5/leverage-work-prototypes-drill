# SDLC.md — p19 LLM Serving

Engineering lifecycle: branching, CI/CD with TTFT regression gate, release,
runbook. Owner: Inference Platform.

## 1. Branching model

Trunk-based with short-lived feature branches.

```
main  ─────●──────●──────●──────●──────●────►   (always releasable)
            \      \      \      \
             f1     f2     f3     hotfix-*
```

| Branch | Lifetime | Merge gate |
|---|---|---|
| `main` | permanent | green CI + 1 review + SLO gate pass |
| `feature/<slug>` | ≤ 3 days | rebase before merge; squash on merge |
| `hotfix/<incident>` | hours | fast-track via on-call review; backport to release tag |
| `release/<vX.Y>` | until next minor | only cherry-picks; tagged `vX.Y.Z` |

Rules:
- No long-lived branches. If a feature can't land behind a flag in 3 days,
  break it down further.
- Engine modules (`scheduler`, `kv_cache`, `speculative`) ship dark behind
  `LLM_ENGINE=stub|real` env flag, default `stub` until perf gate passes.

## 2. CI/CD pipeline

Stages run in order; later stages depend on all earlier stages green.

```
┌─ lint ─┐   ┌─ unit ─┐   ┌─ integration ─┐   ┌─ perf gate ─┐   ┌─ image ─┐   ┌─ deploy ─┐
│ ruff   │ → │ pytest │ → │  contract     │ → │  TTFT p99   │ → │ docker  │ → │ argocd   │
│ mypy   │   │  cov ≥ │   │  schema       │   │  regression │   │ buildx  │   │  staging │
└────────┘   │  80%   │   │  /v1/* shape  │   │  vs baseline│   └─────────┘   └──────────┘
             └────────┘   └───────────────┘   └─────────────┘
```

### 2.1 Perf gate (the load-bearing one)

The TTFT regression gate is the gate that distinguishes this project from a
generic web service. It runs against a single-GPU rig (or CPU stub in CI) and
compares against a committed baseline file `loadtest/baselines/<model>.json`.

Pass criteria (all must hold):

| Metric | Budget | Source |
|---|---|---|
| TTFT p99 | ≤ baseline + 10% | locust `00_warmup` proxy or `llm_ttft_seconds` |
| Inter-token p99 | ≤ baseline + 10% | `llm_intertoken_seconds` |
| Error rate | < 0.05% | locust totals |
| Throughput (req/s) | ≥ baseline − 5% | locust totals |

Failure → CI red → block merge. To intentionally move the baseline, the PR
must include `loadtest/baselines/<model>.json` updated **and** a `PERF:`
trailer in the commit explaining the regression and approval.

### 2.2 Deploy

- Staging: every `main` commit, auto.
- Prod: tagged release `vX.Y.Z`, manual approval. Canary 5% → 25% → 100%
  gated by `llm_ttft_seconds:p99` SLO from staging-to-prod comparison.

## 3. Release process

1. Cut `release/vX.Y` from `main` once feature freeze is announced.
2. Bake on staging for 24 h; review the Grafana dashboard
   (`monitoring/grafana/dashboard.json`).
3. Tag `vX.Y.0`. Image is auto-built and pushed to the registry.
4. Roll forward with canary; bake each step for 30 min.
5. Post-release: file changelog under `docs/releases/`, attach perf delta
   from the gate.

Hotfix path: branch from the tag, single commit, expedited canary
(5% → 100% in 15 min).

## 4. Runbooks

### 4.1 GPU OOM (out-of-memory) on a serving pod

**Symptom.** `CUDA out of memory` in pod logs; `llm_active_sequences` drops
to 0; `http_requests_total{status="500"}` spikes.

**Triage (≤ 5 min).**
1. Check `llm_kv_cache_occupancy_ratio` — if > 0.95 immediately before crash,
   eviction was too slow. If sudden, a single oversized prompt is the culprit.
2. Inspect last 10 prompts in the structured log; look for `prompt_tokens > 8k`.
3. Confirm scheduler is in `continuous` mode (`LLM_SCHEDULER=continuous`).

**Mitigation.**
- Reduce `LLM_MAX_NEW_TOKENS_PER_REQ` from 2048 → 1024.
- Lower `LLM_KV_BLOCKS` reservation if competing services share the GPU.
- If single-prompt OOM, add an admission filter rejecting `prompt_tokens > 7k`
  until model is upgraded to longer context.
- Restart the pod (K8s will reroute; bounded request loss < error budget).

**Postmortem trigger.** Any OOM that exhausts > 50% of the error budget in
a rolling hour.

### 4.2 Model swap rollback

**Symptom.** After `/admin/models/{id}/swap`, p99 latency 3× baseline or
error rate > 1%.

**Decision (≤ 2 min).**
- If `llm_model_swap_drain_seconds` already > 30 s, the old model is gone —
  rollback is a forward swap to the previous tag.

**Procedure.**
1. `curl -X POST $POD/admin/models/<previous_model_id>/load` on each replica.
2. Wait for `GET /ready` to return `model: loaded` on all replicas.
3. `curl -X POST $POD/admin/models/<previous_model_id>/swap` (the swap is
   atomic per-pod; sequencer drains in-flight gracefully).
4. Verify `llm_ttft_seconds:p99` recovers within 5 minutes.
5. Page the model owner; do not retry the new model until root cause is
   identified (typically a tokenizer mismatch or a config drift).

### 4.3 KV cache eviction storm

**Symptom.** `llm_kv_cache_occupancy_ratio` oscillates between 0.4 and 0.95
in < 30 s cycles; inter-token p99 doubles; `llm_active_sequences` thrashes.

**Why it happens.** A workload mix dominated by long-context sequences
forces the scheduler to evict and re-prefill smaller sequences repeatedly.
The cache becomes ping-pong, not a cache.

**Mitigation.**
1. **Short-term** — engage the burst valve: set
   `LLM_ADMISSION_LONGCTX_RATIO=0.3` to cap long-context sequences at 30% of
   in-flight slots. This breaks the oscillation by reserving headroom.
2. **Medium-term** — bump KV blocks (`LLM_KV_BLOCKS`) if GPU has spare HBM;
   each +10% blocks ≈ +10% concurrency headroom.
3. **Long-term** — segregate long-context traffic onto a dedicated pool
   (`tenant: longctx`) routed via the upstream gateway.

**Do NOT.**
- Disable eviction (`LLM_KV_EVICT=off`): you'll OOM within minutes.
- Increase batch size: makes the eviction churn worse, not better.

## 5. Definition of Done

A PR is done when:
- [ ] Code change has unit + contract tests; coverage on changed lines ≥ 80%.
- [ ] Every new public route emits at least one labelled metric.
- [ ] `make loadtest` passes the SLO gate locally (or `PERF:` trailer
      justifies baseline move).
- [ ] Docs updated: `PROPOSAL`, `DESIGN`, `PRODUCT`, or runbook section as
      relevant.
- [ ] At least one reviewer from the Inference Platform team approved.
