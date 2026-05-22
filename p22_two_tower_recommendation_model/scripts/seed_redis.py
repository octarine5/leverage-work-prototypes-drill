"""
Seed the Redis feature store from raw CSV files.

Loads all user and item features into Redis so the serving layer can
resolve features by ID without the client needing to pass them.

Usage:
    python -m scripts.seed_redis
    python -m scripts.seed_redis --raw-dir data/raw --redis-url redis://localhost:6379/0

Keys written:
    feat:user:{user_id}  →  HASH { age_bucket, gender, country }
    feat:item:{item_id}  →  HASH { category, brand_id, price_bucket }
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import redis
from tqdm import tqdm


def seed(raw_dir: str, redis_url: str, batch_size: int = 1000) -> None:
    r = redis.Redis.from_url(redis_url, decode_responses=True)
    r.ping()
    print(f"Connected to Redis at {redis_url}")

    raw = Path(raw_dir)

    # ── Users ────────────────────────────────────────────────────────────────
    users_path = raw / "users.csv"
    if not users_path.exists():
        print(f"ERROR: {users_path} not found. Run `python -m data.generate_data` first.")
        sys.exit(1)

    users = pd.read_csv(users_path)
    print(f"\nSeeding {len(users):,} users...")
    pipe = r.pipeline(transaction=False)
    for i, row in tqdm(users.iterrows(), total=len(users), unit="user"):
        pipe.hset(
            f"feat:user:{int(row.user_id)}",
            mapping={
                "age_bucket": int(row.age_bucket),
                "gender":     int(row.gender),
                "country":    int(row.country),
            },
        )
        if (i + 1) % batch_size == 0:
            pipe.execute()
            pipe = r.pipeline(transaction=False)
    pipe.execute()
    print(f"  Done: {len(users):,} user records written")

    # ── Items ────────────────────────────────────────────────────────────────
    items_path = raw / "items.csv"
    if not items_path.exists():
        print(f"ERROR: {items_path} not found. Run `python -m data.generate_data` first.")
        sys.exit(1)

    items = pd.read_csv(items_path)
    print(f"\nSeeding {len(items):,} items...")
    pipe = r.pipeline(transaction=False)
    for i, row in tqdm(items.iterrows(), total=len(items), unit="item"):
        pipe.hset(
            f"feat:item:{int(row.item_id)}",
            mapping={
                "category":     int(row.category),
                "brand_id":     int(row.brand_id),
                "price_bucket": int(row.price_bucket),
            },
        )
        if (i + 1) % batch_size == 0:
            pipe.execute()
            pipe = r.pipeline(transaction=False)
    pipe.execute()
    print(f"  Done: {len(items):,} item records written")

    total = r.dbsize()
    print(f"\nRedis DB size: {total:,} keys total")
    print("Seed complete.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed Redis feature store")
    parser.add_argument("--raw-dir",    default="data/raw",              help="Directory with users.csv / items.csv")
    parser.add_argument("--redis-url",  default="redis://localhost:6379/0")
    parser.add_argument("--batch-size", type=int, default=1000,          help="Redis pipeline batch size")
    args = parser.parse_args()
    seed(args.raw_dir, args.redis_url, args.batch_size)
