FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# System deps for faiss-cpu, curl for healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Non-root user
RUN useradd --create-home --uid 10001 svc && chown -R svc:svc /app
USER svc

EXPOSE 8080

# Healthcheck — gateway is the canonical entry point; per-service builds
# override the CMD in docker-compose to run two_tower / dlrm.
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
  CMD curl -fsS http://localhost:8080/health || curl -fsS http://localhost:8000/health || curl -fsS http://localhost:8001/health || exit 1

# Default: gateway orchestrator. docker-compose overrides this for
# two-tower / dlrm services with their respective uvicorn commands.
CMD ["uvicorn", "gateway.api:app", "--host", "0.0.0.0", "--port", "8080"]
