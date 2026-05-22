FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLATFORM_ARTIFACTS_DIR=/app/artifacts \
    PLATFORM_DB_URL=sqlite:////app/artifacts/platform.db \
    PLATFORM_MNIST_DATA_DIR=/app/artifacts/data

WORKDIR /app

# system deps: torch wheel needs libgomp; curl is for healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
      curl \
      libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# install python deps first for layer caching
COPY pyproject.toml ./
RUN pip install --upgrade pip && pip install -e .

# copy the rest
COPY mlplatform ./mlplatform
COPY monitoring/observability.py ./mlplatform/observability.py
COPY scripts ./scripts

# pre-create artifacts dir so SQLite + checkpoint writes work as non-root
RUN mkdir -p /app/artifacts/checkpoints /app/artifacts/exports /app/artifacts/data

# non-root
RUN useradd --create-home --uid 10001 svc && chown -R svc:svc /app
USER svc

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=2s --start-period=10s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

# Entry point: FastAPI app factory in mlplatform.api.app
# (CLI alternative: `platform server --host 0.0.0.0 --port 8000`)
CMD ["uvicorn", "mlplatform.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
