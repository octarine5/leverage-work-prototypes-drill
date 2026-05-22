"""FastAPI app factory for p19-llm-serving.

Entry-point referenced by Dockerfile and Makefile:
    uvicorn llm_serving.app:app --host 0.0.0.0 --port 8000

Wires together:
  - OpenAI-compatible routes (/v1/chat/completions, /v1/completions, /v1/embeddings, /v1/models)
  - /admin/models/* lifecycle
  - Observability (Prometheus + OTel) from monitoring/observability.py

This is a thin shell: the heavy lifting (scheduler, kv_cache, speculative,
engine) lives in sibling modules per docs/DESIGN.md §3.
"""
from __future__ import annotations

import os
import time
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException

try:
    # When run from the repo root the package layout is src/llm_serving/...
    # and the observability module is a sibling top-level file.
    from observability import install_observability  # type: ignore
except ImportError:  # pragma: no cover — local dev fallback
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "monitoring"))
    from observability import install_observability  # type: ignore


SERVICE_NAME = "p19-llm-serving"
DEFAULT_MODEL = os.environ.get("LLM_DEFAULT_MODEL", "stub-7b")


def create_app() -> FastAPI:
    app = FastAPI(
        title=SERVICE_NAME,
        version="0.1.0",
        description="OpenAI-compatible LLM serving with continuous batching, paged KV, speculative decoding.",
    )
    install_observability(app, service_name=SERVICE_NAME)
    _register_routes(app)
    return app


def _register_routes(app: FastAPI) -> None:

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        return {
            "object": "list",
            "data": [
                {"id": DEFAULT_MODEL, "object": "model", "ready": True, "owned_by": SERVICE_NAME},
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(body: dict[str, Any]) -> dict[str, Any]:
        # Stub: replace with scheduler.submit(...) wiring in production.
        if "messages" not in body:
            raise HTTPException(status_code=400, detail="messages required")
        # Echo a token-shaped response for SLO testing.
        prompt = body["messages"][-1].get("content", "") if body["messages"] else ""
        completion = f"[stub completion for prompt len={len(prompt)}]"
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", DEFAULT_MODEL),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": completion},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": max(1, len(prompt) // 4),
                "completion_tokens": max(1, len(completion) // 4),
                "total_tokens": max(2, (len(prompt) + len(completion)) // 4),
            },
        }

    @app.post("/v1/completions")
    async def completions(body: dict[str, Any]) -> dict[str, Any]:
        if "prompt" not in body:
            raise HTTPException(status_code=400, detail="prompt required")
        prompt = body["prompt"] if isinstance(body["prompt"], str) else str(body["prompt"])
        text = f"[stub completion for prompt len={len(prompt)}]"
        return {
            "id": f"cmpl-{uuid.uuid4().hex[:24]}",
            "object": "text_completion",
            "created": int(time.time()),
            "model": body.get("model", DEFAULT_MODEL),
            "choices": [{"text": text, "index": 0, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": max(1, len(prompt) // 4),
                "completion_tokens": max(1, len(text) // 4),
                "total_tokens": max(2, (len(prompt) + len(text)) // 4),
            },
        }

    @app.post("/v1/embeddings")
    async def embeddings(body: dict[str, Any]) -> dict[str, Any]:
        inputs = body.get("input")
        if inputs is None:
            raise HTTPException(status_code=400, detail="input required")
        if isinstance(inputs, str):
            inputs = [inputs]
        # Stub: deterministic 8-dim vector based on input length.
        data = [
            {
                "object": "embedding",
                "index": i,
                "embedding": [float(len(s) % (j + 7)) / 10.0 for j in range(8)],
            }
            for i, s in enumerate(inputs)
        ]
        return {
            "object": "list",
            "data": data,
            "model": body.get("model", DEFAULT_MODEL),
            "usage": {
                "prompt_tokens": sum(max(1, len(s) // 4) for s in inputs),
                "total_tokens": sum(max(1, len(s) // 4) for s in inputs),
            },
        }

    @app.post("/admin/models/{model_id}/load")
    async def admin_load(model_id: str, body: dict[str, Any]) -> dict[str, Any]:
        # Stub for hot-load lifecycle. See DESIGN.md ADR-004.
        return {"status": "loading", "model_id": model_id, "etag": uuid.uuid4().hex[:16]}

    @app.post("/admin/models/{model_id}/swap")
    async def admin_swap(model_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return {"swapped": True, "model_id": model_id, "drain_ms": 0}


app = create_app()
