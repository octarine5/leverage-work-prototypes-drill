# p21 Model Training Platform — Product Doc

Sibling docs: `PROPOSAL.md` (business sizing), `DESIGN.md` (engineering anchors).
This doc covers **personas**, **feature inventory**, and **differentiation** from the
LLM-scale sibling project (`ml-training-platform`).

## 1. Scope vs. sibling project

| Project | Workload | Scale | Purpose |
|---|---|---|---|
| `p21-model-training-platform` (**this**) | MNIST / CIFAR CNN | <1 M params | **Prototype drill** — exercise the four-pillar pattern + the production-readiness scaffold end-to-end in <90s on a laptop. |
| `ml-training-platform` (sibling) | LLM, phased shard-mask trainer, partial-N serving | up to 100 B params | **Production** — same four-pillar mental model, but on real LLM workloads, with the principle judge and shard-mask phases. |

If you are looking for "how do I train a frontier model", read the sibling doc.
If you are looking for "how do I onboard the production-readiness loop and finish in 15 minutes", you are in the right place.

## 2. Personas

### 2.1 MNIST / CV researcher (Mia)
- **Role.** ML researcher who works in 28×28 to 224×224 image space, prototyping
  CNNs and small ResNets.
- **Pain.** Notebook-per-pillar workflow loses state on every restart; no
  standard place to compare teacher vs. distilled student on a fixed val set;
  no easy LoRA path because all the LoRA tutorials assume HuggingFace LLMs.
- **What this platform gives her.**
  - One CLI flow (`platform data prepare`, `platform arch train`,
    `platform distill`, `platform deploy export`, `platform deploy predict`)
    that produces side-by-side metrics per `run_id`.
  - `GET /api/v1/architecture/runs` and `GET /api/v1/distillation/lora/inspect`
    let her diff teacher vs. student vs. LoRA-merged students in one view.
  - Weight-stats endpoint (`/api/v1/architecture/runs/{id}/weights`) gives
    per-layer norm / sparsity without re-loading the checkpoint by hand.
- **Success.** Mia ships a new student arch + its KD config + its LoRA
  fine-tune + an ONNX export, in one afternoon, with reproducible
  `run_id`s she can paste into a doc.

### 2.2 MLOps engineer (Oscar)
- **Role.** Owns the production-readiness scaffold (Docker, k8s, Prometheus,
  Grafana, Locust SLO gate) for the broader ML platform team.
- **Pain.** Has no small workload to validate the scaffold against between
  LLM releases; debugging a Grafana dashboard wired against a 12-hour
  training run is too slow.
- **What this platform gives him.**
  - `monitoring/observability.py` is the **same** module the LLM sibling
    pulls in — wired here against an MNIST app so he can validate dashboards
    in seconds.
  - `loadtest/locustfile.py` enforces the **same** SLO contract (p99 <500 ms
    submission, p99 <100 ms predict, <0.1 % error budget) the LLM platform
    will inherit — but at a workload he can ramp on a laptop.
  - `deploy/k8s/deployment.yaml` + `monitoring/prometheus.yml` are drop-in
    references; the sibling repo copies them with only the image name
    changed.
- **Success.** Oscar lands a new alert rule or a new dashboard panel here
  first, validates it in <5 min, then promotes it to the LLM stack with
  zero rewrites.

### 2.3 Drill student (Dee)
- **Role.** New hire, rotation engineer, or interview candidate working
  through the platform-engineering drill.
- **Pain.** Cannot learn a production loop by reading slides; needs a
  working end-to-end loop they can break and fix in 90 s cycles.
- **What this platform gives her.**
  - `scripts/smoke_test.sh` runs data → teacher → student → distill →
    LoRA → merge → ONNX export → predict → drift, in under 90 s.
  - Every step has a CLI surface, a REST surface, and a test. Breakages
    surface in the locust SLO gate or in `pytest`.
  - The four-pillar layout (`pillar1_data`, `pillar2_architecture`,
    `pillar3_distillation`, `pillar4_deployment`) makes the mental model
    visible in the filesystem.
- **Success.** Dee finishes the drill, can recite the four pillars from
  memory, and can point to the line of code that owns each SLO.

## 3. Feature inventory — four pillars

### Pillar 1 · Data (`mlplatform/pillar1_data`)
- MNIST download + deterministic train/val split.
- Dataset profiler (mean, std, class distribution).
- REST: `POST /api/v1/data/prepare`, `GET /api/v1/data/profile`,
  `GET /api/v1/data/status`.

### Pillar 2 · Architecture (`mlplatform/pillar2_architecture`)
- `TeacherCNN` (larger reference) and `StudentCNN` (5× smaller, the
  distillation target).
- `SingleTrainer` (in-process synchronous trainer).
- `DataParallelSimTrainer` — thread-pooled multi-shard simulator that
  overlaps `_shard_forward_backward` and synchronizes only at the
  optimizer step (the same pattern PyTorch DDP uses with NCCL at scale).
- REST: `POST /api/v1/architecture/train`,
  `GET /api/v1/architecture/runs`,
  `GET /api/v1/architecture/runs/{run_id}`,
  `GET /api/v1/architecture/runs/{run_id}/weights`,
  `GET /api/v1/architecture/models`.

### Pillar 3 · Distillation (`mlplatform/pillar3_distillation`)
- **Knowledge distillation** — KL-divergence soft-target loss with
  temperature `T` and α-weighted CE blend; teacher checkpoint loaded
  from a prior `run_id`.
- **LoRA fine-tuning** — low-rank `A @ B` adapters injected into
  `fc1`, `fc2`; trainable-param ratio reported by
  `get_lora_param_count` (typical 184× reduction).
- **LoRA merge** — fuses adapter into base, saves new checkpoint
  under a fresh `run_id`.
- REST: `POST /api/v1/distillation/distill`,
  `POST /api/v1/distillation/finetune`,
  `GET /api/v1/distillation/lora/inspect`,
  `POST /api/v1/distillation/lora/merge`.

### Pillar 4 · Deployment (`mlplatform/pillar4_deployment`)
- **Export** — TorchScript (`torch.jit.script`) and **ONNX**
  (`torch.onnx.export`, opset-17, weight-sharing).
- **Predict** — base64 PNG in, top-1 class + confidence + latency out;
  the deployed model is loaded once per `deployed_model_id` and pinned
  in process.
- **Monitor** — `MetricsCollector` keeps rolling latency percentiles
  and a class-distribution histogram per deployed model; PSI drift
  computed against a 500-sample reference window.
- REST: `POST /api/v1/deployment/export`,
  `POST /api/v1/deployment/predict`,
  `GET /api/v1/deployment/models`,
  `GET /api/v1/deployment/monitor/{id}/metrics`,
  `GET /api/v1/deployment/monitor/{id}/drift`.

## 4. Cross-cutting features

| Capability | Surface | Source of truth |
|---|---|---|
| Liveness | `GET /health` | `mlplatform/api/app.py` |
| Readiness | `GET /readiness` | checks artifacts dir + DB |
| Prometheus metrics | `GET /metrics` | `monitoring/observability.py` (`install_observability`) |
| OpenTelemetry tracing | OTLP (off by default) | enabled when `OTEL_EXPORTER_OTLP_ENDPOINT` is set |
| CLI parity | `platform …` | `mlplatform/cli/app.py` (Typer) |
| Persistence | SQLite WAL (drill) | `mlplatform/database.py` + `models_db.py` |
| Container | `deploy/Dockerfile` | multi-stage, copies `monitoring/observability.py` in |
| K8s | `deploy/k8s/*.yaml` | Deployment + Service + HPA + ServiceMonitor |
| Load test | `loadtest/locustfile.py` | SLO gate on p99 + error rate |
| Smoke | `scripts/smoke_test.sh` | <90 s end-to-end on a laptop |

## 5. Differentiation summary

| Dimension | This drill | LLM sibling | Vertex / SageMaker | Kubeflow + KServe |
|---|---|---|---|---|
| Time to first end-to-end loop | <90 s | days | hours | days |
| Distillation primitive built in | yes (KD + LoRA) | yes (KD + LoRA + judge) | no | no |
| Local / on-prem | yes | yes | no | yes |
| Production-readiness scaffold shared with prod | yes (this repo *is* the scaffold validator) | yes | n/a (managed) | partial |
| Workload scale | MNIST | up to 100 B params | any | any |
| Drill / onboarding mode | yes | no | no | no |

The drill **is** the validator of the production-readiness scaffold.
That is what makes it different from the half-dozen MNIST tutorials online:
the scaffold here is the same scaffold the LLM sibling ships, and the SLO
gate here is the same SLO gate the LLM sibling enforces.
