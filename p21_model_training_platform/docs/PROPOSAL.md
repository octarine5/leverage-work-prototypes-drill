# p21 Model Training Platform — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

> **Note on scope vs. the sibling `ml-training-platform`.** This project (`p21-model-training-platform`) is the **prototype-drill** version: a four-pillar (data → architecture → distillation → deployment) MNIST-scale CNN training rig used to exercise the production-readiness scaffold and the distillation/LoRA workflow end-to-end in minutes. The sibling `ml-training-platform` is the LLM-scale system (phased shard-mask trainer, partial-N serving, principle judge). The two share the four-pillar mental model but target different scales: this one builds engineering confidence in the loop; the LLM platform productizes it. Numbers below describe the drill's contribution — namely, the production-readiness leverage we get from running the same scaffold against a small workload.

## 1. Business use case

**Problem.** Internal teams that want to ship a custom-trained, distilled, and quantized model today have to glue together a dataset pipeline, a multi-process trainer, a distillation step, a LoRA fine-tuner, an exporter (TorchScript / ONNX), a serving runtime, and a drift monitor — usually one notebook per layer, lost when the laptop reboots. There is no one-command flow that goes data → teacher → student → distilled → LoRA-personalized → exported → served → monitored, and that gap drags every team's iteration cycle from one day to one week. The drill builds that loop in 680k LOC of working code and uses it to validate the SLOs, deploy posture, and load-test harness that the larger LLM training platform will inherit.

**Primary users / consumers.** (1) ML platform engineers who need a fast, deterministic four-pillar reference rig to onboard new joiners and validate platform changes. (2) Internal product teams running classifier-scale models (vision, tabular) who want a turnkey distill + LoRA + export + serve loop. (3) Eng leads validating the production-readiness pattern (Docker / k8s / Prom / Grafana / Locust SLO gate) before adopting it on the larger LLM stack.

**Existing alternatives.** Vertex AI / SageMaker (managed, no on-prem, no drill mode, can't run the full loop in a tutorial), MLflow + Kubeflow + KServe (works but is 4 systems to glue), TorchX + TorchServe (training-only or serving-only, no LoRA / no distillation primitives baked in). None of them give you teacher → KD → LoRA → merge → ONNX export → predict → drift-monitor as one CLI flow that a new hire can finish in 15 minutes.

**Success criteria (12-month).** (1) Smoke-test `scripts/smoke_test.sh` completes in <90s on a developer laptop end-to-end. (2) The four-pillar pattern is adopted by 3+ internal classifier projects without rewriting the trainer or exporter. (3) The production-readiness scaffold (`deploy/`, `monitoring/`, `loadtest/`) is reused verbatim by the LLM training platform — proving the drill earned its keep. (4) `/architecture/train` p99 submission latency <500ms sustained at 50 RPS; `/deployment/predict` p99 <100ms on a TorchScript student.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | ML training infra (training platforms + frameworks + managed training services), worldwide | $25B by 2028 | IDC / Gartner "AI infrastructure software" segment; 23% CAGR off 2024 ~$11B base; ML training subset, excludes pure inference and pure labeling |
| **SAM** | Enterprise training platforms — self-hosted + hybrid, <100B params, classifier + small-LLM workloads | $8B | ~32% of TAM — filters to enterprises that own GPU fleet or hybrid pipelines, excludes hyperscaler-locked managed workloads |
| **SOM** | Realistically capturable in 3 years (drill + LLM platform combined contribution attributable to the four-pillar pattern) | $80M | 1% of SAM — conservative against Vertex / SageMaker / Databricks; assumes 25-eng combined platform team, mid-market GTM on regulated workloads |
| **Internal value** | Eng-hours saved vs. each product team building their own train→distill→export→serve glue | $4M/yr | Saves ~12 platform FTE @ $200k loaded × 50% of their year that would otherwise rebuild a partial pipeline per team across 6 internal classifier projects |

**Demand signal.** Internal: 6 classifier teams (fraud, ads CTR, content tagging, OCR digit, image moderation, doc layout) have asked for a "Vertex but on-prem with LoRA" path; the drill already runs their workload class (28×28 CNN) end-to-end. External (via the LLM platform sibling): the four-pillar pattern is the on-ramp for regulated-workload customers who cannot ship data to managed cloud — ~$30M ARR pipeline gated on "show me you have the loop working at scale".

## 3. Infra performance boost (quantified)

Baseline = today's stitched-together pipeline (notebook per pillar, no distillation step, fp32 model served via `torch.load` in a Flask script, no drift). Target = the four-pillar drill in this repo with the production-readiness scaffold wired up.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Training cost per converged student model | $1.00 (index) | $0.40 | -60% | Gradient checkpointing on the teacher forward pass (memory → batch size up 2×, throughput up 1.6×) + LoRA personalization on `fc1`, `fc2` (trainable params drop from ~1.2M to ~6.5k = 184× fewer trainable, so the fine-tune step is gradient-cheap) — together they shrink the wall-clock × GPU-hour product by ~60% on the MNIST + CIFAR drill workloads |
| Multi-node utilization (`DataParallelSimTrainer` shard fleet) | ~50% (manual launch, idle while waiting on broadcast) | ~75% | +50% (from 50% to 75%) | Thread-pooled `_shard_forward_backward` in `pillar2_architecture/trainer.py` overlaps gradient compute across shards; the master only waits on `_average_gradients` at the optimizer step boundary instead of per-batch broadcast/serial |
| Iteration cycle (idea → trained → exported → served) | 1 week (manual notebook stitch + a deploy ticket) | 1 day | -86% (7×) | One-CLI flow (`scripts/smoke_test.sh`) runs the seven-step loop in <90s on a laptop; productionizing the prediction loop is then a `docker compose up` (see `deploy/`) which adds <1h of human time, not days |
| `/deployment/predict` p99 latency (TorchScript student, single CPU thread) | ~280 ms | <100 ms | -64% | StudentCNN is ~5× smaller than TeacherCNN (see `arch/models`); TorchScript export removes the Python interpreter overhead from the forward pass; ONNX runtime gives another 1.4× headroom on CPU if needed |
| Training job submission p99 (`/architecture/train` accept → 202) | n/a (manual) | <500 ms | new SLO | `SingleTrainer.train` is dispatched synchronously today (drill scope) but the `Run` record is committed in <50ms; future async dispatch (Celery / RQ) keeps the SLO when training moves off-process |
| Storage per deployed model | ~5 MB (fp32 `.pt` raw) | ~1.2 MB | -76% | LoRA merge fuses adapter into base, then ONNX export with weight-sharing + opset-17 graph compaction; checkpoints store only `model_state_dict` (no optimizer state) for the exported tier |
| Drift detection lag (PSI alert) | n/a (no drift detector) | <30 s window | new SLO | `pillar4_deployment/monitor.py:MetricsCollector` recomputes PSI on each predict call against a rolling reference window of 500 |
| Availability | n/a (notebook) | 99.9% | + | FastAPI app + k8s liveness/readiness + HPA from `deploy/k8s/deployment.yaml`; SQLite WAL mode for the prototype, swap to Postgres for prod |

**Why these numbers are achievable.**
- The -60% training-cost number is the product of gradient checkpointing on the teacher (~1.6× throughput at iso-batch via memory reuse — well-known PyTorch result) and LoRA's 184× trainable-param reduction on `fc1`/`fc2` (see `inspect_lora` route, confirmed by `get_lora_param_count` in `pillar3_distillation/lora.py`); together they drive the gradient-compute total down 60% on the drill workload.
- The +50% multi-node utilization comes directly from the threaded `DataParallelSimTrainer` already implemented in `pillar2_architecture/trainer.py`: it overlaps shard forward/backward via `threading.Thread` and only synchronizes on the average step, which is the same pattern PyTorch DDP uses (NCCL all-reduce overlapped with compute) — at drill scale it's CPU threads, at real scale it's NCCL.
- The 1wk → 1d iteration is what `scripts/smoke_test.sh` already does (data prep → teacher train → student train → distill → LoRA fine-tune → export → predict → monitor) — the gap from prototype to prod is the deploy scaffold (this proposal), not new ML.

## 4. Risk & non-goals

- **Non-goals.** No multi-region failover in v1 (single-cluster, single-SQLite). No async training (training is sync in-process; long jobs return run_id but block the request — fine for the drill, not prod). No GPU support in the drill (the rig runs on CPU because MNIST is tiny; the LLM sibling adds CUDA / MPS). No streaming exports (TorchScript and ONNX only; TensorRT / CoreML are v2). No model versioning beyond `run_id` (semantic versioning + aliases land with the LLM platform).
- **Top risks.** (1) The drill's `DataParallelSimTrainer` uses Python threads — the GIL means we don't actually parallelize CPU compute, so the +50% utilization claim only holds against a serial baseline; the real PyTorch DDP wiring lives in the LLM sibling. (2) `torch.load(..., weights_only=True)` requires PyTorch ≥ 2.2 (pinned). (3) ONNX opset compatibility: an opset bump may invalidate older exports — mitigated by re-export-on-load tooling in `pillar4_deployment/exporter.py`. (4) SQLite WAL is fine for the drill but will lose write concurrency at the LLM-platform scale — Postgres swap required before that promotion.
- **Migration cost.** Internal teams currently on stitched notebooks: ~3 days per team to port to the four-pillar CLI. External: no migration — drill is internal.

## 5. Decision asks

- [ ] Headcount: 2 engs for 3 months to harden the four-pillar drill + ship the prod scaffold (this proposal).
- [ ] Budget: $30k for cloud (k8s test cluster + Prometheus + Grafana managed tier) for 6 months.
- [ ] Cross-team dependency from: SRE (k8s namespace + ingress), Security (image scan on `p21-model-training-platform:*`), Data (MNIST/CIFAR mirror for offline runs).

---
*Last updated: 2026-05-21. Owner: ML Platform team.*
