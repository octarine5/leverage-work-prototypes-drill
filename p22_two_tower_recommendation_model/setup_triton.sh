#!/usr/bin/env bash
# Set up Triton model repository and start the Triton server via Docker.
# Run training first: bash run_two_tower.sh && bash run_dlrm.sh
set -e

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
MODEL_REPO="$REPO_ROOT/triton_models"
TRITON_HTTP_PORT=8500

# Copy ONNX artifacts into the Triton model repo
echo "Copying ONNX models into Triton model repo..."
cp "$REPO_ROOT/artifacts/two_tower/user_tower.onnx" "$MODEL_REPO/user_tower/1/model.onnx"
cp "$REPO_ROOT/artifacts/dlrm/dlrm.onnx"            "$MODEL_REPO/dlrm/1/model.onnx"
echo "  user_tower/1/model.onnx ✓"
echo "  dlrm/1/model.onnx       ✓"

# Start Triton (CPU-only; swap nvcr.io tag for a GPU build if needed)
echo ""
echo "Starting Triton Inference Server on HTTP port $TRITON_HTTP_PORT ..."
docker run --rm -d \
  --name triton_recsys \
  -p ${TRITON_HTTP_PORT}:8000 \
  -v "$MODEL_REPO:/models" \
  nvcr.io/nvidia/tritonserver:24.01-py3 \
  tritonserver --model-repository=/models

echo ""
echo "Triton started. Waiting for it to be ready..."
for i in $(seq 1 30); do
  if curl -sf "http://localhost:${TRITON_HTTP_PORT}/v2/health/ready" > /dev/null 2>&1; then
    echo "Triton is ready."
    break
  fi
  sleep 2
done

echo ""
echo "Start the FastAPI servers:"
echo "  TRITON_URL=localhost:${TRITON_HTTP_PORT} uvicorn two_tower.serve.api:app --port 8000"
echo "  TRITON_URL=localhost:${TRITON_HTTP_PORT} uvicorn dlrm.serve.api:app --port 8001"
echo ""
echo "To stop Triton: docker stop triton_recsys"
