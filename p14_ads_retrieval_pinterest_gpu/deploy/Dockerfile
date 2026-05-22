FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# system deps (bake in only what the service truly needs)
RUN apt-get update && apt-get install -y --no-install-recommends \
      curl \
    && rm -rf /var/lib/apt/lists/*

# install python deps. The prototype only needs numpy; the service additionally
# pulls fastapi/uvicorn + observability. A real GPU build would derive FROM
# nvidia/cuda:12.4.0-runtime-ubuntu22.04 and add torch + cuvs; this slim image
# keeps the container path testable on developer laptops without a GPU.
RUN pip install --upgrade pip && pip install \
      "fastapi>=0.115" \
      "uvicorn[standard]>=0.30" \
      "numpy>=1.26" \
      "prometheus-client>=0.20" \
      "opentelemetry-api>=1.27" \
      "opentelemetry-sdk>=1.27" \
      "pydantic>=2.7"

# copy the prototype (single-file entry point today) + monitoring helper
COPY offline_ann_pinterest_ads_prototype.py ./
COPY monitoring/observability.py ./observability.py

# non-root
RUN useradd --create-home --uid 10001 svc && chown -R svc:svc /app
USER svc

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=2s --start-period=10s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

# Entry point: the prototype script. In production this is replaced by
# `uvicorn ads_retrieval_gpu.app:app` once the modules in DESIGN.md §3 ship.
CMD ["python", "offline_ann_pinterest_ads_prototype.py"]
