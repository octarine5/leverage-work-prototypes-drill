#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# DLRM end-to-end pipeline
# Run from project root: bash run_dlrm.sh
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

# ── Defaults (override with env vars) ────────────────────────────────────────
EPOCHS=${EPOCHS:-10}
BATCH_SIZE=${BATCH_SIZE:-1024}
LR=${LR:-1e-3}
EMB_DIM=${EMB_DIM:-16}

echo "╔══════════════════════════════════════════════╗"
echo "║       DLRM Recommendation Pipeline           ║"
echo "╚══════════════════════════════════════════════╝"

# ── Phase 1: Generate Data ────────────────────────────────────────────────────
echo ""
echo "▶ Phase 1: Generating synthetic dataset..."
python -m data.generate_data \
    --n_users 5000 \
    --n_items 10000 \
    --n_interactions 200000 \
    --out_dir data/raw

# ── Phase 2: Train DLRM ───────────────────────────────────────────────────────
echo ""
echo "▶ Phase 2: Training DLRM model..."
python -m dlrm.train \
    --raw_dir       data/raw \
    --artifact_dir  artifacts/dlrm \
    --epochs        "${EPOCHS}" \
    --batch_size    "${BATCH_SIZE}" \
    --lr            "${LR}" \
    --emb_dim       "${EMB_DIM}"

# ── Phase 3: Evaluate ─────────────────────────────────────────────────────────
echo ""
echo "▶ Phase 3: Evaluating DLRM..."
python -m eval.evaluate \
    --model    dlrm \
    --raw_dir  data/raw \
    --dlrm_dir artifacts/dlrm

# ── Phase 4: Start Serving ────────────────────────────────────────────────────
echo ""
echo "▶ Phase 4: Starting DLRM API server (port 8001)..."
echo "   Endpoint: POST http://localhost:8001/rank"
echo "   Press Ctrl+C to stop."
echo ""
uvicorn dlrm.serve.api:app --host 0.0.0.0 --port 8001
