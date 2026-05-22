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
COPY pyproject.toml ./
RUN pip install --upgrade pip && pip install -e . || \
    pip install fastapi uvicorn prometheus-client opentelemetry-api opentelemetry-sdk

# copy the rest
COPY src ./src
COPY monitoring/observability.py ./src/observability.py

# non-root
RUN useradd --create-home --uid 10001 svc && chown -R svc:svc /app
USER svc

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=2s --start-period=10s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

# Entry-point: FastAPI app factory exporting `app`
CMD ["uvicorn", "llm_serving.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
