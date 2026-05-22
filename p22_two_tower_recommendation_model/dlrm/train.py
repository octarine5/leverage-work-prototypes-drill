"""
DLRM training script.

Run from project root:
    python -m dlrm.train [--epochs 10] [--batch_size 1024] ...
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
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).parent.parent))

from data.preprocess import load_and_split
from dlrm.model import DLRMConfig, DLRM


# ── Dataset ───────────────────────────────────────────────────────────────────

class InteractionDataset(Dataset):
    """Uses ALL interactions (positive + negative labels)."""

    def __init__(self, df: pd.DataFrame):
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


# ── Train / Eval ──────────────────────────────────────────────────────────────

def train_epoch(model, loader, optimizer, criterion, device):
    model.train()
    total_loss = 0.0
    for batch in loader:
        labels = batch.pop("label").to(device)
        batch  = {k: v.to(device) for k, v in batch.items()}
        logits = model(batch)
        loss   = criterion(logits, labels)
        optimizer.zero_grad()
        loss.backward()
        nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        total_loss += loss.item()
    return total_loss / len(loader)


@torch.no_grad()
def evaluate(model, loader, device):
    model.eval()
    all_labels, all_probs = [], []
    total_loss = 0.0
    criterion  = nn.BCEWithLogitsLoss()
    for batch in loader:
        labels = batch.pop("label").to(device)
        batch  = {k: v.to(device) for k, v in batch.items()}
        logits = model(batch)
        loss   = criterion(logits, labels)
        total_loss += loss.item()
        all_labels.append(labels.cpu().numpy())
        all_probs.append(torch.sigmoid(logits).cpu().numpy())

    all_labels = np.concatenate(all_labels)
    all_probs  = np.concatenate(all_probs)
    auc = roc_auc_score(all_labels, all_probs)
    log_loss = total_loss / len(loader)

    # Binary accuracy at 0.5 threshold
    preds  = (all_probs >= 0.5).astype(int)
    acc    = (preds == all_labels).mean()
    return {"auc": auc, "log_loss": log_loss, "accuracy": acc}


# ── Main ──────────────────────────────────────────────────────────────────────

def main(args):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"Device: {device}")

    train_df, val_df, test_df, vocab = load_and_split(args.raw_dir)

    train_ds  = InteractionDataset(train_df)
    val_ds    = InteractionDataset(val_df)
    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True,
                              num_workers=0, collate_fn=collate)
    val_loader   = DataLoader(val_ds,   batch_size=args.batch_size, shuffle=False,
                              num_workers=0, collate_fn=collate)

    cfg = DLRMConfig(
        n_users=vocab.n_users,
        n_items=vocab.n_items,
        n_categories=vocab.n_categories,
        n_brands=vocab.n_brands,
        n_age_buckets=vocab.n_age_buckets,
        n_genders=vocab.n_genders,
        n_countries=vocab.n_countries,
        n_price_buckets=vocab.n_price_buckets,
        emb_dim=args.emb_dim,
    )
    model    = DLRM(cfg).to(device)
    criterion = nn.BCEWithLogitsLoss()
    optimizer = torch.optim.Adam(model.parameters(), lr=args.lr, weight_decay=1e-5)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, mode="max", factor=0.5, patience=2, verbose=True
    )

    out_dir = Path(args.artifact_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    best_auc = 0.0

    for epoch in range(1, args.epochs + 1):
        t0         = time.time()
        train_loss = train_epoch(model, train_loader, optimizer, criterion, device)
        val_metrics = evaluate(model, val_loader, device)
        scheduler.step(val_metrics["auc"])
        elapsed = time.time() - t0

        print(
            f"Epoch {epoch:02d}/{args.epochs}  "
            f"train_loss={train_loss:.4f}  "
            f"val_auc={val_metrics['auc']:.4f}  "
            f"val_logloss={val_metrics['log_loss']:.4f}  "
            f"val_acc={val_metrics['accuracy']:.4f}  "
            f"({elapsed:.1f}s)"
        )

        if val_metrics["auc"] > best_auc:
            best_auc = val_metrics["auc"]
            torch.save(
                {"model_state": model.state_dict(), "cfg": cfg},
                out_dir / "dlrm_best.pt",
            )
            print(f"  ✓ Saved best model (AUC={best_auc:.4f})")

    # Export to ONNX
    _export_onnx(model, cfg, out_dir, device)

    # Final test evaluation
    test_ds     = InteractionDataset(test_df)
    test_loader = DataLoader(test_ds, batch_size=args.batch_size, shuffle=False,
                             num_workers=0, collate_fn=collate)
    # Load best checkpoint for final test eval
    ckpt = torch.load(out_dir / "dlrm_best.pt", map_location=device)
    model.load_state_dict(ckpt["model_state"])
    test_metrics = evaluate(model, test_loader, device)
    print(
        f"\nTest  auc={test_metrics['auc']:.4f}  "
        f"logloss={test_metrics['log_loss']:.4f}  "
        f"accuracy={test_metrics['accuracy']:.4f}"
    )
    print(f"Training complete. Best val AUC = {best_auc:.4f}")
    print(f"Artifacts saved to {out_dir}/")


def _export_onnx(model, cfg, out_dir, device):
    import torch.onnx
    model.eval()

    # Build a dummy batch
    dummy = {
        "user_id":      torch.zeros(1, dtype=torch.long).to(device),
        "item_id":      torch.zeros(1, dtype=torch.long).to(device),
        "category":     torch.zeros(1, dtype=torch.long).to(device),
        "brand_id":     torch.zeros(1, dtype=torch.long).to(device),
        "age_bucket":   torch.zeros(1, dtype=torch.long).to(device),
        "gender":       torch.zeros(1, dtype=torch.long).to(device),
        "country":      torch.zeros(1, dtype=torch.long).to(device),
        "price_bucket": torch.zeros(1, dtype=torch.long).to(device),
    }

    # Wrap forward to accept positional args for ONNX export
    class _Wrapper(torch.nn.Module):
        def __init__(self, m):
            super().__init__()
            self.m = m

        def forward(self, user_id, item_id, category, brand_id,
                    age_bucket, gender, country, price_bucket):
            return self.m({
                "user_id": user_id, "item_id": item_id,
                "category": category, "brand_id": brand_id,
                "age_bucket": age_bucket, "gender": gender,
                "country": country, "price_bucket": price_bucket,
            })

    wrapper = _Wrapper(model)
    input_names = list(dummy.keys())
    inputs_tuple = tuple(dummy.values())

    torch.onnx.export(
        wrapper,
        inputs_tuple,
        str(out_dir / "dlrm.onnx"),
        input_names=input_names,
        output_names=["logit"],
        dynamic_axes={n: {0: "batch"} for n in input_names + ["logit"]},
        opset_version=17,
    )
    print(f"Exported DLRM → {out_dir}/dlrm.onnx")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train DLRM model")
    parser.add_argument("--raw_dir",      default="data/raw")
    parser.add_argument("--artifact_dir", default="artifacts/dlrm")
    parser.add_argument("--epochs",       type=int,   default=10)
    parser.add_argument("--batch_size",   type=int,   default=1024)
    parser.add_argument("--lr",           type=float, default=1e-3)
    parser.add_argument("--emb_dim",      type=int,   default=16)
    args = parser.parse_args()
    main(args)
