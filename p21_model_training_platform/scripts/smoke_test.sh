#!/usr/bin/env bash
# Smoke test: runs the full platform workflow end-to-end.
# Requires: pip install -e ".[dev]" from the project root.
set -euo pipefail

echo "=== p21 Model Training Platform — Smoke Test ==="
echo ""

echo "[1/7] Prepare MNIST data..."
platform data prepare --batch-size 128
platform data profile

echo ""
echo "[2/7] Train TeacherCNN..."
TEACHER_RUN=$(platform arch train --model teacher --epochs 2 | grep "Run ID:" | awk '{print $NF}')
echo "Teacher Run ID: $TEACHER_RUN"
platform arch inspect "$TEACHER_RUN"

echo ""
echo "[3/7] Train StudentCNN (distributed simulation)..."
STUDENT_RUN=$(platform arch train --model student --epochs 2 --distributed | grep "Run ID:" | awk '{print $NF}')
echo "Student Run ID: $STUDENT_RUN"

echo ""
echo "[4/7] Knowledge Distillation (teacher → student)..."
DISTILL_RUN=$(platform distill run "$TEACHER_RUN" --temp 4.0 --alpha 0.7 --epochs 2 | grep "Run ID:" | awk '{print $NF}')
echo "Distill Run ID: $DISTILL_RUN"

echo ""
echo "[5/7] LoRA Fine-tuning..."
FINETUNE_RUN=$(platform distill finetune "$STUDENT_RUN" --rank 4 | grep "Run ID:" | awk '{print $NF}')
platform distill inspect-lora "$FINETUNE_RUN"

echo ""
echo "[6/7] Export TorchScript and run inference..."
platform deploy export "$DISTILL_RUN" --format torchscript
MODEL_ID=$(platform deploy export "$DISTILL_RUN" --format torchscript 2>&1 | grep "Deployed Model ID:" | awk '{print $NF}')
echo "Model ID: $MODEL_ID"

# Create a blank test image for prediction demo
python3 -c "
from PIL import Image
import numpy as np
img = Image.fromarray(np.zeros((28, 28), dtype=np.uint8), mode='L')
img.save('/tmp/test_digit.png')
print('Test image saved to /tmp/test_digit.png')
"
platform deploy predict "$MODEL_ID" /tmp/test_digit.png

echo ""
echo "[7/7] Monitoring dashboard (single snapshot)..."
platform deploy monitor "$MODEL_ID"

echo ""
echo "=== Smoke Test PASSED ==="
