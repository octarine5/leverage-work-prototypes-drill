# PERFORMANCE.md — p19 LLM Serving

> Wave-3 measurement. **HTTP layer numbers are real.** LLM throughput numbers
> (tokens/sec/GPU, TTFT on a real model) are 📐 design-targets for the
> production engine (vLLM / Triton, Wave-4/5). For a hermetic real-engine
> sanity check the `docker-compose.yml` now bundles an Ollama sidecar
> (`qwen2.5:0.5b`); §8 holds the capture template for those numbers.

## 1. What was measured

| Item | Real or 📐 design-target |
|---|---|
| HTTP wrapper request/response, FastAPI route dispatch, JSON serialisation | ✅ real (this doc) |
| Locust client → uvicorn server round trip, localhost | ✅ real |
| Prometheus middleware overhead | ✅ real (included in numbers below) |
| Continuous batching gain | 📐 design-target |
| Paged-KV concurrency lift | 📐 design-target |
| Speculative decoding acceptance ratio | 📐 design-target |
| Tokens/sec/GPU | 📐 design-target (requires real model + GPU) |

## 2. Test rig

| Item | Value |
|---|---|
| Date | 2026-05-21 |
| Host | macOS, darwin 25.2 (laptop) |
| Python | 3.14 |
| Server | uvicorn 0.47 + FastAPI 0.136, single worker, asyncio |
| Client | locust 2.x, 10 concurrent users, ramp 2/s, 30 s hold |
| Endpoint mix | chat:stream:embed:models:health ≈ 15:8:3:2:1 weighted (see `loadtest/locustfile.py`) |
| Backend | stub responses; deterministic strings, no model call (real-backend capture lives in §8 against the bundled Ollama sidecar) |
| Wire | localhost loopback (no network) |

Reproducer:

```
make install
uvicorn llm_serving.app:app --host 127.0.0.1 --port 8203 &
cd loadtest && locust -f locustfile.py --headless -u 10 -r 2 -t 30s \
    --host http://127.0.0.1:8203 --csv /tmp/p19_perf
```

## 3. Results — HTTP wrapper (REAL)

Total: 300 requests, 0 failures, 30 s wall, **11.66 req/s aggregate**.

| Endpoint | reqs | p50 ms | p95 ms | p99 ms | max ms | err |
|---|---:|---:|---:|---:|---:|---:|
| POST /v1/chat/completions | 153 | 2 | 3 | 4 | 4 | 0 |
| POST /v1/chat/completions (stream) | 80 | 2 | 4 | 5 | 5 | 0 |
| POST /v1/embeddings | 25 | 2 | 4 | 4 | 4 | 0 |
| GET /v1/models | 23 | 2 | 4 | 9 | 9 | 0 |
| GET /health | 9 | 2 | 2 | 2 | 2 | 0 |
| 00_warmup (GET /health) | 10 | 3 | 12 | 12 | 12 | 0 |
| **Aggregated** | **300** | **2** | **3** | **7** | **12** | **0** |

SLO gate (`loadtest/locustfile.py`):

| Gate | Budget | Observed | Status |
|---|---:|---:|---|
| Aggregate p99 | 800 ms | 7 ms | PASS (114× headroom) |
| TTFT-proxy p99 (warmup health) | 500 ms | 12 ms | PASS |
| Error rate | < 0.05% | 0.00% | PASS |

### Headroom interpretation

The HTTP layer adds **~2 ms median, 7 ms p99** of overhead per request on
this host. That is the budget consumed by:
1. asyncio event loop dispatch,
2. starlette routing + Pydantic-like dict validation,
3. Prometheus middleware label hashing + histogram observation,
4. JSON serialisation.

A real LLM workload spends most of its latency in the GPU; the HTTP wrapper
needs to add `<10 ms` to a several-hundred-ms TTFT to be a non-issue. We are
comfortably below that.

## 4. Design-targets — LLM engine (📐 NOT measured here)

These come from public benchmarks of comparable stacks (vLLM, TGI,
TensorRT-LLM) on H100 / A100 hardware. They are the goalposts for Wave-4/5,
not claims about this prototype.

| Metric | Target | Source / basis |
|---|---:|---|
| TTFT p99, Llama-3-8B, prompt ≤ 1k, fp16, H100 | < 200 ms | vLLM 0.6 published benchmarks |
| Inter-token p99, same model | < 35 ms | vLLM 0.6 |
| Throughput, Llama-3-8B, batch 64 | > 2,500 tok/s/GPU | vLLM 0.6 |
| Continuous-batching uplift vs. static | 3–5× | Yu et al., 2022 (Orca) |
| Paged-KV concurrency uplift vs. naive | 2–4× | Kwon et al., 2023 (vLLM paper) |
| Speculative-decoding acceptance ratio | 1.6–2.0 | Leviathan et al., 2023 |
| Model swap drain (p99) | < 5 s | engineering target |

When Wave-4 lands, this section gets replaced with measured numbers from a
single-H100 rig; the table above moves to a "previously projected" footnote.

## 5. Known limitations of this measurement

1. **Stub backend in §3** — chat/completion handlers return a fixed string in
   that run. Real work is GPU-bound and dwarfs the HTTP overhead measured
   there; §8 covers the real-engine sanity capture against the bundled
   `ollama` sidecar (CPU, tiny model), and Wave-4/5 covers the production
   GPU rig.
2. **Loopback** — no network hop, no TLS termination. Production traffic
   adds ~1–3 ms RTT + TLS handshake amortisation.
3. **Single client host** — 10 concurrent users on the same machine as the
   server; we are not yet measuring under cross-host congestion.
4. **30 s hold** — too short to surface GC pauses, connection-pool churn,
   or memory growth. The pre-release gate (Wave-5) runs 6 min at 200 users.
5. **Single worker** — production runs N workers per pod, K pods per replica
   set; per-worker overhead may differ slightly at higher concurrency.

## 6. Next measurement milestones

- **Wave-4 (engine real)** — replace stub with vLLM-backed scheduler; rerun
  with Llama-3-8B on one H100; commit baseline file to
  `loadtest/baselines/llama-3-8b.json`.
- **Wave-5 (perf gate live)** — TTFT regression gate enforced in CI on every
  PR touching `src/llm_serving/`.
- **GA** — multi-tenant fairness benchmark (heavy + light tenants
  interleaved); chargeback accuracy spot-check ±2%.

## 7. Raw artifacts

- locust CSV: `/tmp/p19_perf_stats.csv` (regenerated by reproducer)
- locust log: `/tmp/p19_locust.log`
- uvicorn log: `/tmp/p19_uvicorn.log`

## 8. Captured against booted Ollama

> Template — fill in once `docker compose up -d --wait` has been run on a host
> with Docker available. Backend is the bundled `qwen2.5:0.5b` Ollama sidecar
> from `docker-compose.yml`; the goal is a hermetic real-engine sanity check,
> not a Wave-4/5 production-grade certification.

### 8.1 Test environment (booted)

| Item | Value |
|---|---|
| Date | _TBD — fill in on first capture_ |
| Host | _TBD (e.g. macOS arm64 / Linux x86_64)_ |
| Docker | _TBD (e.g. Docker Desktop 4.34 / Engine 27.x)_ |
| Compose | `docker compose up -d --wait` against project root |
| Ollama image | `ollama/ollama:0.4.5` |
| Model | `qwen2.5:0.5b` (~400 MB, CPU-friendly) |
| Service | `p19-llm-serving:local` (this image), `LLM_DEFAULT_MODEL=qwen2.5:0.5b` |
| Load tool | locust 2.x, same `loadtest/locustfile.py` as §3 |

Reproducer:

```
docker compose up -d --wait
docker compose ps                                  # all should report healthy
cd loadtest && locust -f locustfile.py --headless -u 10 -r 2 -t 30s \
    --host http://127.0.0.1:8000 --csv /tmp/p19_ollama_perf
docker compose logs ollama | tail -n 50            # capture pull / warm-up
docker compose down                                # keep -v out unless nuking volumes
```

### 8.2 Per-endpoint latency (real, booted)

| Endpoint | reqs | p50 ms | p95 ms | p99 ms | max ms | err |
|---|---:|---:|---:|---:|---:|---:|
| POST /v1/chat/completions | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| POST /v1/chat/completions (stream) | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| POST /v1/embeddings | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| GET /v1/models | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| GET /health | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |

### 8.3 Reconciliation with §3 / §4

| Metric | §3 stub (loopback) | §4 design-target (Llama-3-8B / H100) | §8 captured (qwen2.5:0.5b / CPU via Ollama) | Notes |
|---|---:|---:|---:|---|
| Chat p50 | 2 ms | < 200 ms TTFT | _TBD_ | §8 should be 100×–1000× §3 (real model) and well above §4 (smaller hardware) |
| Chat p99 | 4 ms | — | _TBD_ | — |
| Aggregate p99 | 7 ms | — | _TBD_ | — |
| HTTP overhead | 2 ms median | — | §8 − §3 chat numbers | Subtract to isolate Ollama-call cost |

§8 validates that the wrapper survives a real upstream (timeouts, streaming chunking, error mapping); it is **not** a substitute for the Wave-4/5 GPU benchmark.
