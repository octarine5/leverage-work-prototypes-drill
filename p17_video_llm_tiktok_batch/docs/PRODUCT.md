# PRODUCT.md - p17-video-llm-tiktok-batch

## Mission
Moderate every video uploaded to a TikTok-scale UGC platform (>5B/day) with a
multimodal LLM, at a $/video that lets us scan *everything* rather than just a
sampled slice. The prototype here is a FastAPI stub that mirrors the batch API
contract; the production target is Inferentia2 with tensor parallelism, INT8
quantization, static batching, and replica packing (per the AWS+ByteDance
post that anchors `main.py`).

## Personas

### Trust & Safety Ops ("Tomas")
Owns the moderation queue and the human-review escalation. Cares about end-to-
end latency from upload to first label, false-negative rate, and queue drain
time during ingest spikes.
- Pain: today only ~30% of uploads get LLM-grade moderation; the rest hit a
  cheaper-but-noisier classifier. Hard categories (self-harm context, novel
  hate symbols) need the LLM.
- Win: `/moderate/batch` covers 100% of uploads. `queue_depth` Prometheus
  gauge + a 30-min wall-clock SLO let oncall see drain time at a glance.

### ML Engineer ("Mei")
Owns the multimodal model + the Neuron compile pipeline. Cares about post-
quantization accuracy drift, sequence-bucket fit, and the cost/accuracy
Pareto frontier.
- Pain: each model version needs a fresh Neuron compile + INT8 calibration
  + accuracy gate; today this is a manual 2-day loop.
- Win: `autobench` (in `main.py`) sweeps the TP / batch / replica space with
  a p99 filter, so each release ships with the best config under SLO.

### FinOps ("Farida")
Owns the Inf2 reservation budget. Cares about $/1M videos, idle Neuron-core
hours, and replica packing efficiency.
- Pain: under-packed `inf2.48xlarge` nodes burn ~$30/hr each while sitting
  at 40% utilization. Want to bin-pack INT8 replicas tighter.
- Win: `/v1/replicas` report + `replicas_per_instance` knob landing the cost
  target of < $50 / 1M videos (vs ~$120 on the GPU baseline).

## Features

### Now (prototype)
- `POST /moderate/batch` - batch submit a list of video URLs, returns
  per-video label + confidence.
- `GET /job/{bid}` - fetch results for a batch by id.
- `GET /status` - aggregate counts (jobs, videos moderated).
- `GET /health`, `/ready`, `/metrics` - via `monitoring/observability.py`.
- `main.py` simulator + autobench - the design-exercise lever search
  (TP / static batch / INT8 / n-gram / replicas).

### Next (Wave-4)
- Real Neuron runtime path behind the same `/moderate/batch` contract;
  bucket assignment {256, 512, 1024} per DESIGN.md ADR-002.
- INT8 calibration + weekly accuracy-drift gate (DESIGN.md ADR-003).
- Async job model: `POST /v1/jobs` accepts an S3 prefix, `GET /v1/jobs/{id}`
  polls progress + qps (DESIGN.md §2.1).
- `moderation.requests` / `moderation.results` Kafka streams replacing the
  HTTP poll path for high-throughput ingest.

### Later
- Speculative decoding for the long-bucket (1024) traffic.
- Multi-region Inf2 fleets with hedged routing.
- Per-tenant moderation policy (advertiser overrides, regional law).

## Roadmap to production Inf2

1. **M0 - today.** FastAPI stub + simulator + autobench. Validates API
   contract and the optimization-lever vocabulary.
2. **M1 - 6 weeks.** Wire one Neuron-compiled multimodal model behind
   `/moderate/batch`; static batching at bucket=512 only. Target p99 < 400ms,
   2x cost reduction vs GPU baseline.
3. **M2 - 12 weeks.** All three sequence buckets + INT8 + replica packing
   (2-4 replicas per `inf2.48xlarge`). Target p99 < 200ms (DESIGN.md SLO),
   < $50 / 1M videos.
4. **M3 - 16 weeks.** Async job API + Kafka streams + auto-scaling Inf2
   fleet. Target 5B videos/day sustained, < 30 min queue drain at peak.
5. **M4 - 20 weeks.** Speculative decoding + multi-region. Target 99.9%
   availability + p99 < 150ms.

## Success metrics

| Metric                        | Today  | M1      | M2     | M3     |
| ----------------------------- | ------ | ------- | ------ | ------ |
| Coverage (% uploads scanned)  | 30%    | 60%     | 100%   | 100%   |
| p99 per-video latency         | n/a    | 400ms   | 200ms  | 200ms  |
| $ / 1M videos                 | ~$120  | $60     | $50    | $45    |
| Queue drain at peak (wall)    | n/a    | < 60min | < 30min | < 15min |
| Post-quant accuracy drift     | n/a    | < 1pp   | < 0.5pp | < 0.5pp |
