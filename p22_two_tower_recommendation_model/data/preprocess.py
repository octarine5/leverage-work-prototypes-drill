"""
Shared preprocessing: loads raw CSVs, encodes features,
and returns train/val/test splits as DataFrames + vocabulary sizes.

Usage (from project root):
    from data.preprocess import load_and_split
    train_df, val_df, test_df, vocab = load_and_split()
"""

from __future__ import annotations
from pathlib import Path
from dataclasses import dataclass, field
from typing import Tuple

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split


@dataclass
class Vocabulary:
    n_users: int
    n_items: int
    n_age_buckets: int
    n_genders: int
    n_countries: int
    n_categories: int
    n_brands: int
    n_price_buckets: int
    # Dense feature dims for DLRM
    user_dense_dim: int = field(init=False)
    item_dense_dim: int = field(init=False)

    def __post_init__(self):
        # age_bucket + gender + country = 3 fields (each mapped to 1-hot in DLRM)
        self.user_dense_dim = 0   # we treat all as sparse embeddings
        self.item_dense_dim = 0


def load_and_split(
    raw_dir: str = "data/raw",
    val_ratio: float = 0.1,
    test_ratio: float = 0.1,
    seed: int = 42,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, Vocabulary]:
    raw = Path(raw_dir)
    users = pd.read_csv(raw / "users.csv")
    items = pd.read_csv(raw / "items.csv")
    interactions = pd.read_csv(raw / "interactions.csv")

    # Merge features onto interactions
    df = (
        interactions
        .merge(users, on="user_id", how="left")
        .merge(items, on="item_id", how="left")
    )

    vocab = Vocabulary(
        n_users=int(users["user_id"].max()) + 1,
        n_items=int(items["item_id"].max()) + 1,
        n_age_buckets=int(users["age_bucket"].max()) + 1,
        n_genders=int(users["gender"].max()) + 1,
        n_countries=int(users["country"].max()) + 1,
        n_categories=int(items["category"].max()) + 1,
        n_brands=int(items["brand_id"].max()) + 1,
        n_price_buckets=int(items["price_bucket"].max()) + 1,
    )

    # Temporal split: use timestamp to avoid leakage
    df = df.sort_values("timestamp").reset_index(drop=True)
    n = len(df)
    val_start = int(n * (1 - val_ratio - test_ratio))
    test_start = int(n * (1 - test_ratio))

    train_df = df.iloc[:val_start].copy()
    val_df = df.iloc[val_start:test_start].copy()
    test_df = df.iloc[test_start:].copy()

    print(
        f"Split sizes — train: {len(train_df):,}  val: {len(val_df):,}  "
        f"test: {len(test_df):,}"
    )
    print(
        f"Vocabulary — users: {vocab.n_users}, items: {vocab.n_items}, "
        f"categories: {vocab.n_categories}"
    )
    return train_df, val_df, test_df, vocab


def get_all_items(raw_dir: str = "data/raw") -> pd.DataFrame:
    """Return the full items dataframe (used for index building)."""
    return pd.read_csv(Path(raw_dir) / "items.csv")
