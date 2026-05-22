from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from mlplatform.database import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="Model Training Platform",
        description="Demo of 4 pillars of model training",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Health checks
    @app.get("/health", tags=["System"])
    def health():
        return {"status": "ok"}

    @app.get("/readiness", tags=["System"])
    def readiness():
        from mlplatform.config import settings
        return {
            "status": "ok",
            "artifacts_dir": str(settings.artifacts_dir),
            "artifacts_exist": settings.artifacts_dir.exists(),
        }

    # Register routers
    from mlplatform.api.routers.data import router as data_router
    app.include_router(data_router, prefix="/api/v1")

    # Routers added progressively per commit
    try:
        from mlplatform.api.routers.architecture import router as arch_router
        app.include_router(arch_router, prefix="/api/v1")
    except ImportError:
        pass

    try:
        from mlplatform.api.routers.distillation import router as distill_router
        app.include_router(distill_router, prefix="/api/v1")
    except ImportError:
        pass

    try:
        from mlplatform.api.routers.deployment import router as deploy_router
        app.include_router(deploy_router, prefix="/api/v1")
    except ImportError:
        pass

    # Install observability (Prometheus /metrics, optional OTLP tracing).
    # The module lives under monitoring/ at the repo root; we add it to the
    # path so the FastAPI process can import it.
    try:
        import sys
        from pathlib import Path
        _repo_root = Path(__file__).resolve().parents[2]
        _monitoring = _repo_root / "monitoring"
        if str(_monitoring) not in sys.path:
            sys.path.insert(0, str(_monitoring))
        from observability import install_observability  # type: ignore
        install_observability(app, service_name="p21-model-training-platform")
    except Exception:
        # Observability is best-effort; never block the app on it.
        pass

    return app


app = create_app()
