"""
Two-Tower training script.

Run from project root:
    python -m two_tower.train [--epochs 10] [--batch_size 512] ...
"""

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader

# Allow running from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

from data.preprocess import load_and_split
from two_tower.model import TwoTowerConfig, TwoTowerModel


# ── Dataset ───────────────────────────────────────────────────────────────────

class InteractionDataset(Dataset):
    """Only uses positive (label=1) interactions for in-batch contrastive training."""

    def __init__(self, df: pd.DataFrame, positives_only: bool = True):
        if positives_only:
            df = df[df["label"] == 1].reset_index(drop=True)
        self.data = df.reset_index(drop=True)

    def __len__(self):
        return len(self.data)

    def __getitem__(self, idx):
        row = self.data.iloc[idx]
        return {
            "user_id":      int(row["user_id"]),
            "age_bucket":   int(row["age_bucket"]),
            "gender":       int(row["gender"]),
            "country":      int(row["country"]),
            "item_id":      int(row["item_id"]),
            "category":     int(row["category"]),
            "brand_id":     int(row["brand_id"]),
            "price_bucket": int(row["price_bucket"]),
            "label":        float(row["label"]),
        }


def collate(batch):
    out = {}
    for k in batch[0]:
        vals = [b[k] for b in batch]
        out[k] = torch.tensor(vals, dtype=torch.long if k != "label" else torch.float32)
    return out


# ── Training Loop ─────────────────────────────────────────────────────────────

def train_epoch(model, loader, optimizer, device):
    model.train()
    total_loss = 0.0
    for batch in loader:
        batch = {k: v.to(device) for k, v in batch.items()}
        out = model(batch)
        loss = model.in_batch_loss(out["user_emb"], out["item_emb"])
        optimizer.zero_grad()
        loss.backward()
        nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        total_loss += loss.item()
    return total_loss / len(loader)


@torch.no_grad()
def eval_recall_at_k(model, val_df, all_items_df, device, k=10, n_eval=500):
    """
    Quick Recall@K on a random subset of val users.
    For each user, score all items and check if the true positive item
    appears in top-K.
    """
    model.eval()

    val_pos = val_df[val_df["label"] == 1].sample(
        min(n_eval, len(val_df[val_df["label"] == 1])), random_state=0
    )

    # Build item matrix once
    item_ids      = torch.tensor(all_items_df["item_id"].values, dtype=torch.long).to(device)
    categories    = torch.tensor(all_items_df["category"].values, dtype=torch.long).to(device)
    brand_ids     = torch.tensor(all_items_df["brand_id"].values, dtype=torch.long).to(device)
    price_buckets = torch.tensor(all_items_df["price_bucket"].values, dtype=torch.long).to(device)
    item_embs = model.item_tower(item_ids, categories, brand_ids, price_buckets)  # (N_items, D)

    hits = 0
    for _, row in val_pos.iterrows():
        u_emb = model.user_tower(
            torch.tensor([int(row["user_id"])], dtype=torch.long).to(device),
            torch.tensor([int(row["age_bucket"])], dtype=torch.long).to(device),
            torch.tensor([int(row["gender"])], dtype=torch.long).to(device),
            torch.tensor([int(row["country"])], dtype=torch.long).to(device),
        )  # (1, D)
        scores = (u_emb @ item_embs.T).squeeze(0)   # (N_items,)
        topk = scores.topk(k).indices.cpu().numpy()
        if int(row["item_id"]) in topk:
            hits += 1

    return hits / len(val_pos)


# ── Main ──────────────────────────────────────────────────────────────────────

def main(args):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"Device: {device}")

    # Data
    train_df, val_df, test_df, vocab = load_and_split(args.raw_dir)
    all_items_df = pd.read_csv(Path(args.raw_dir) / "items.csv")

    train_ds = InteractionDataset(train_df, positives_only=True)
    train_loader = DataLoader(
        train_ds, batch_size=args.batch_size, shuffle=True,
        num_workers=0, collate_fn=collate, drop_last=True
    )

    # Model
    cfg = TwoTowerConfig(
        n_users=vocab.n_users,
        n_items=vocab.n_items,
        n_age_buckets=vocab.n_age_buckets,
        n_genders=vocab.n_genders,
        n_countries=vocab.n_countries,
        n_categories=vocab.n_categories,
        n_brands=vocab.n_brands,
        n_price_buckets=vocab.n_price_buckets,
        output_dim=args.output_dim,
        temperature=args.temperature,
    )
    model = TwoTowerModel(cfg).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=args.lr, weight_decay=1e-5)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        optimizer, T_max=args.epochs, eta_min=1e-5
    )

    out_dir = Path(args.artifact_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    best_recall = 0.0

    for epoch in range(1, args.epochs + 1):
        t0 = time.time()
        train_loss = train_epoch(model, train_loader, optimizer, device)
        scheduler.step()

        recall = eval_recall_at_k(model, val_df, all_items_df, device, k=args.topk)
        elapsed = time.time() - t0
        print(
            f"Epoch {epoch:02d}/{args.epochs}  "
            f"loss={train_loss:.4f}  Recall@{args.topk}={recall:.4f}  "
            f"({elapsed:.1f}s)"
        )

        if recall > best_recall:
            best_recall = recall
            torch.save(
                {"model_state": model.state_dict(), "cfg": cfg},
                out_dir / "two_tower_best.pt",
            )
            print(f"  ✓ Saved best model (Recall@{args.topk}={best_recall:.4f})")

    # Export user tower to ONNX
    _export_user_tower_onnx(model, out_dir, device)
    print(f"\nTraining complete. Best Recall@{args.topk} = {best_recall:.4f}")
    print(f"Artifacts saved to {out_dir}/")


def _export_user_tower_onnx(model, out_dir, device):
    import torch.onnx
    model.eval()
    dummy = {
        "user_id":    torch.zeros(1, dtype=torch.long).to(device),
        "age_bucket": torch.zeros(1, dtype=torch.long).to(device),
        "gender":     torch.zeros(1, dtype=torch.long).to(device),
        "country":    torch.zeros(1, dtype=torch.long).to(device),
    }
    torch.onnx.export(
        model.user_tower,
        (dummy["user_id"], dummy["age_bucket"], dummy["gender"], dummy["country"]),
        str(out_dir / "user_tower.onnx"),
        input_names=["user_id", "age_bucket", "gender", "country"],
        output_names=["user_emb"],
        dynamic_axes={n: {0: "batch"} for n in ["user_id", "age_bucket", "gender", "country", "user_emb"]},
        opset_version=17,
    )
    print(f"Exported user tower → {out_dir}/user_tower.onnx")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train Two-Tower model")
    parser.add_argument("--raw_dir",      default="data/raw")
    parser.add_argument("--artifact_dir", default="artifacts/two_tower")
    parser.add_argument("--epochs",       type=int,   default=10)
    parser.add_argument("--batch_size",   type=int,   default=512)
    parser.add_argument("--lr",           type=float, default=1e-3)
    parser.add_argument("--output_dim",   type=int,   default=64)
    parser.add_argument("--temperature",  type=float, default=0.05)
    parser.add_argument("--topk",         type=int,   default=10)
    args = parser.parse_args()
    main(args)
