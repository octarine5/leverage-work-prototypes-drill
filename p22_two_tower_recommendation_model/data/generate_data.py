"""
Synthetic MovieLens-like dataset generator.

Produces two CSVs:
  - users.csv   : user features
  - items.csv   : item features
  - interactions.csv : user-item interactions with binary labels
"""

import argparse
import numpy as np
import pandas as pd
from pathlib import Path

SEED = 42


def generate(
    n_users: int = 5_000,
    n_items: int = 10_000,
    n_interactions: int = 200_000,
    out_dir: str = "data/raw",
) -> None:
    rng = np.random.default_rng(SEED)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    # ── Users ────────────────────────────────────────────────────────────────
    users = pd.DataFrame(
        {
            "user_id": np.arange(n_users),
            # 0-7 → age buckets: <18, 18-24, 25-34, 35-44, 45-54, 55-64, 65+
            "age_bucket": rng.integers(0, 7, size=n_users),
            "gender": rng.integers(0, 2, size=n_users),  # 0=M, 1=F
            "country": rng.integers(0, 50, size=n_users),
        }
    )

    # ── Items ────────────────────────────────────────────────────────────────
    n_categories = 20
    n_brands = 100
    items = pd.DataFrame(
        {
            "item_id": np.arange(n_items),
            "category": rng.integers(0, n_categories, size=n_items),
            "brand_id": rng.integers(0, n_brands, size=n_items),
            # 0-4 → price bucket: <$10, $10-25, $25-50, $50-100, >$100
            "price_bucket": rng.integers(0, 5, size=n_items),
        }
    )

    # ── Interactions ─────────────────────────────────────────────────────────
    # Simulate affinity: users prefer items in certain categories
    user_pref_cat = rng.integers(0, n_categories, size=n_users)  # each user's fav cat
    item_cat = items["category"].values

    user_ids = rng.integers(0, n_users, size=n_interactions)
    # Bias item sampling toward user's preferred category (~60% of the time)
    item_ids = np.where(
        rng.random(n_interactions) < 0.6,
        # Pick items in user's preferred category
        np.array(
            [
                rng.choice(np.where(item_cat == user_pref_cat[u])[0])
                for u in user_ids
            ]
        ),
        rng.integers(0, n_items, size=n_interactions),
    )

    # Label: 1 if item matches user's preferred category, with noise
    labels = (item_cat[item_ids] == user_pref_cat[user_ids]).astype(int)
    # Flip ~15% to add noise
    flip_mask = rng.random(n_interactions) < 0.15
    labels[flip_mask] = 1 - labels[flip_mask]

    interactions = pd.DataFrame(
        {
            "user_id": user_ids,
            "item_id": item_ids,
            "label": labels,
            "timestamp": rng.integers(0, 10_000_000, size=n_interactions),
        }
    ).drop_duplicates(subset=["user_id", "item_id"])

    users.to_csv(out / "users.csv", index=False)
    items.to_csv(out / "items.csv", index=False)
    interactions.to_csv(out / "interactions.csv", index=False)

    print(f"Generated {len(users)} users, {len(items)} items, "
          f"{len(interactions)} interactions → {out}/")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--n_users", type=int, default=5_000)
    parser.add_argument("--n_items", type=int, default=10_000)
    parser.add_argument("--n_interactions", type=int, default=200_000)
    parser.add_argument("--out_dir", type=str, default="data/raw")
    args = parser.parse_args()
    generate(args.n_users, args.n_items, args.n_interactions, args.out_dir)
