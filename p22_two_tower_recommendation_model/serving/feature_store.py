"""
Redis-backed online feature store.

Keys:
  feat:user:{user_id}  →  HASH { age_bucket, gender, country }
  feat:item:{item_id}  →  HASH { category, brand_id, price_bucket }

Seeded offline by scripts/seed_redis.py.
At serving time, features are fetched by ID so clients only need to pass user_id.
"""
from __future__ import annotations

import os
from typing import Optional

import redis

REDIS_URL  = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
_USER_PFX  = "feat:user:"
_ITEM_PFX  = "feat:item:"


class FeatureStore:
    def __init__(self, url: str = REDIS_URL):
        self._r = redis.Redis.from_url(url, decode_responses=True)

    # ── Read ────────────────────────────────────────────────────────────────

    def get_user(self, user_id: int) -> Optional[dict]:
        raw = self._r.hgetall(f"{_USER_PFX}{user_id}")
        return {k: int(v) for k, v in raw.items()} if raw else None

    def get_item(self, item_id: int) -> Optional[dict]:
        raw = self._r.hgetall(f"{_ITEM_PFX}{item_id}")
        return {k: int(v) for k, v in raw.items()} if raw else None

    # ── Write (used by seed_redis.py) ───────────────────────────────────────

    def set_user(self, user_id: int, features: dict) -> None:
        self._r.hset(
            f"{_USER_PFX}{user_id}",
            mapping={k: str(v) for k, v in features.items()},
        )

    def set_item(self, item_id: int, features: dict) -> None:
        self._r.hset(
            f"{_ITEM_PFX}{item_id}",
            mapping={k: str(v) for k, v in features.items()},
        )

    def ping(self) -> bool:
        try:
            return bool(self._r.ping())
        except Exception:
            return False
