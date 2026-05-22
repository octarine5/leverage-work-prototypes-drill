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

# install python deps first for layer caching
COPY requirements.txt ./
RUN pip install --upgrade pip && \
    pip install -r requirements.txt && \
    pip install \
        fastapi==0.115.0 \
        uvicorn[standard]==0.30.6 \
        pydantic==2.9.2 \
        prometheus-client==0.20.0 \
        opentelemetry-api==1.27.0 \
        opentelemetry-sdk==1.27.0

# copy the engine + observability shim
COPY pull_vs_push_ingestion_demo.py ./pull_vs_push_ingestion_demo.py
COPY kafka_pull_ingestion_demo.py   ./kafka_pull_ingestion_demo.py
COPY monitoring/observability.py    ./monitoring/observability.py

# non-root
RUN useradd --create-home --uid 10001 svc && chown -R svc:svc /app
USER svc

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=2s --start-period=10s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

# Entry point for the FastAPI shim that wraps KafkaPullIngestionEngine.
# The kafka_pull_ingestion_demo module exposes `app` (built on startup with
# the engine bound to KAFKA_BOOTSTRAP_SERVERS / KAFKA_TOPIC env vars).
# For environments without Kafka, the engine starts in degraded mode and
# /ready returns 503 until the broker is reachable.
CMD ["uvicorn", "kafka_pull_ingestion_demo:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
