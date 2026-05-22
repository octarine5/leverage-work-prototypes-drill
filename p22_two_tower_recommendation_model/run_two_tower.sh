#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# Two-Tower end-to-end pipeline
# Run from project root: bash run_two_tower.sh
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

# ── Defaults (override with env vars) ────────────────────────────────────────
EPOCHS=${EPOCHS:-10}
BATCH_SIZE=${BATCH_SIZE:-512}
LR=${LR:-1e-3}
OUTPUT_DIM=${OUTPUT_DIM:-64}
TEMPERATURE=${TEMPERATURE:-0.05}
TOPK=${TOPK:-10}
USE_IVFPQ=${USE_IVFPQ:-false}   # set to "true" for large catalogs

echo "╔══════════════════════════════════════════════╗"
echo "║     Two-Tower Recommendation Pipeline        ║"
echo "╚══════════════════════════════════════════════╝"

# ── Phase 1: Generate Data ────────────────────────────────────────────────────
echo ""
echo "▶ Phase 1: Generating synthetic dataset..."
python -m data.generate_data \
    --n_users 5000 \
    --n_items 10000 \
    --n_interactions 200000 \
    --out_dir data/raw

# ── Phase 2: Train Two-Tower Model ───────────────────────────────────────────
echo ""
echo "▶ Phase 2: Training Two-Tower model..."
python -m two_tower.train \
    --raw_dir       data/raw \
    --artifact_dir  artifacts/two_tower \
    --epochs        "${EPOCHS}" \
    --batch_size    "${BATCH_SIZE}" \
    --lr            "${LR}" \
    --output_dim    "${OUTPUT_DIM}" \
    --temperature   "${TEMPERATURE}" \
    --topk          "${TOPK}"

# ── Phase 3: Build Faiss Index ────────────────────────────────────────────────
echo ""
echo "▶ Phase 3: Building Faiss ANN index..."
if [ "${USE_IVFPQ}" = "true" ]; then
    python -m two_tower.build_index \
        --raw_dir      data/raw \
        --artifact_dir artifacts/two_tower \
        --use_ivfpq    \
        --nlist        100
else
    python -m two_tower.build_index \
        --raw_dir      data/raw \
        --artifact_dir artifacts/two_tower
fi

# ── Phase 4: Evaluate ─────────────────────────────────────────────────────────
echo ""
echo "▶ Phase 4: Evaluating Two-Tower..."
python -m eval.evaluate \
    --model         two_tower \
    --raw_dir       data/raw \
    --two_tower_dir artifacts/two_tower \
    --n_eval_users  300

# ── Phase 5: Start Serving ────────────────────────────────────────────────────
echo ""
echo "▶ Phase 5: Starting Two-Tower API server..."
echo "   Endpoint: POST http://localhost:8000/recommend"
echo "   Press Ctrl+C to stop."
echo ""
uvicorn two_tower.serve.api:app --host 0.0.0.0 --port 8000
