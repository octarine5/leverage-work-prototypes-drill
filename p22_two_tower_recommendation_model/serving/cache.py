"""
Redis-backed embedding cache for user tower outputs.
Cache hit avoids a Triton RPC on every request.

Keys   : emb:user:{user_id}  →  JSON-encoded float list
TTL    : 5 minutes (configurable via EMB_CACHE_TTL_S)
"""
from __future__ import annotations

import json
import os
from typing import Optional

import numpy as np
import redis

REDIS_URL  = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
CACHE_TTL  = int(os.environ.get("EMB_CACHE_TTL_S", "300"))
_KEY_PFX   = "emb:user:"


class EmbeddingCache:
    def __init__(self, url: str = REDIS_URL, ttl: int = CACHE_TTL):
        self._r   = redis.Redis.from_url(url, decode_responses=True)
        self._ttl = ttl

    def get(self, user_id: int) -> Optional[np.ndarray]:
        raw = self._r.get(f"{_KEY_PFX}{user_id}")
        if raw is None:
            return None
        return np.array(json.loads(raw), dtype=np.float32)

    def set(self, user_id: int, emb: np.ndarray) -> None:
        self._r.setex(
            f"{_KEY_PFX}{user_id}",
            self._ttl,
            json.dumps(emb.tolist()),
        )

    def delete(self, user_id: int) -> None:
        self._r.delete(f"{_KEY_PFX}{user_id}")

    def flush_all(self) -> int:
        keys = self._r.keys(f"{_KEY_PFX}*")
        return self._r.delete(*keys) if keys else 0

    def ping(self) -> bool:
        try:
            return bool(self._r.ping())
        except Exception:
            return False
