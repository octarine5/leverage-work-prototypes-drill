"""
Offline evaluation for both models.

Two-Tower metrics : Recall@K, Precision@K, NDCG@K, MRR
DLRM metrics      : AUC-ROC, Log-Loss, Accuracy, Precision, Recall, F1

Run from project root:
    # Evaluate Two-Tower
    python -m eval.evaluate --model two_tower

    # Evaluate DLRM
    python -m eval.evaluate --model dlrm

    # Evaluate both and compare
    python -m eval.evaluate --model both
"""

import argparse
import sys
from pathlib import Path
from typing import List, Dict

import numpy as np
import pandas as pd
import torch
from tqdm import tqdm

sys.path.insert(0, str(Path(__file__).parent.parent))

from data.preprocess import load_and_split, get_all_items


# ── Retrieval Metrics (Two-Tower) ─────────────────────────────────────────────

def recall_at_k(relevant: set, retrieved: List, k: int) -> float:
    return len(set(retrieved[:k]) & relevant) / max(len(relevant), 1)


def precision_at_k(relevant: set, retrieved: List, k: int) -> float:
    return len(set(retrieved[:k]) & relevant) / k


def ndcg_at_k(relevant: set, retrieved: List, k: int) -> float:
    dcg = 0.0
    for rank, item in enumerate(retrieved[:k], start=1):
        if item in relevant:
            dcg += 1.0 / np.log2(rank + 1)
    idcg = sum(1.0 / np.log2(r + 1) for r in range(1, min(len(relevant), k) + 1))
    return dcg / idcg if idcg > 0 else 0.0


def mrr(relevant: set, retrieved: List) -> float:
    for rank, item in enumerate(retrieved, start=1):
        if item in relevant:
            return 1.0 / rank
    return 0.0


def evaluate_two_tower(
    test_df: pd.DataFrame,
    all_items_df: pd.DataFrame,
    artifact_dir: str = "artifacts/two_tower",
    ks: List[int] = [1, 5, 10, 20, 50],
    n_eval_users: int = 200,
    device_str: str = "cpu",
):
    from two_tower.model import TwoTowerConfig, TwoTowerModel
    import faiss

    device    = torch.device(device_str)
    out_dir   = Path(artifact_dir)
    ckpt_path = out_dir / "two_tower_best.pt"

    if not ckpt_path.exists():
        raise FileNotFoundError(f"Checkpoint not found: {ckpt_path}")

    ckpt  = torch.load(ckpt_path, map_location=device)
    cfg   = ckpt["cfg"]
    model = TwoTowerModel(cfg).to(device)
    model.load_state_dict(ckpt["model_state"])
    model.eval()

    # Load or build item embeddings
    emb_path = out_dir / "item_embeddings.npy"
    if emb_path.exists():
        item_embs = np.load(str(emb_path)).astype(np.float32)
        item_ids  = np.load(str(out_dir / "item_ids.npy"))
    else:
        raise FileNotFoundError(
            f"Item embeddings not found at {emb_path}.\n"
            "Run `python -m two_tower.build_index` first."
        )

    faiss.normalize_L2(item_embs)
    index = faiss.IndexFlatIP(item_embs.shape[1])
    index.add(item_embs)

    # Group test set by user → positive item sets
    pos_test = test_df[test_df["label"] == 1].copy()
    user_positives = pos_test.groupby("user_id")["item_id"].apply(set).to_dict()

    eval_users = list(user_positives.keys())
    if len(eval_users) > n_eval_users:
        rng = np.random.default_rng(42)
        eval_users = rng.choice(eval_users, n_eval_users, replace=False).tolist()

    # Merge user features
    user_feats = test_df[["user_id", "age_bucket", "gender", "country"]].drop_duplicates(
        subset=["user_id"]
    ).set_index("user_id")

    results = {k: {"recall": [], "precision": [], "ndcg": [], "mrr": []} for k in ks}
    max_k = max(ks)

    for uid in tqdm(eval_users, desc="Evaluating Two-Tower users"):
        if uid not in user_feats.index:
            continue
        row = user_feats.loc[uid]
        with torch.no_grad():
            u_emb = model.user_tower(
                torch.tensor([uid],              dtype=torch.long).to(device),
                torch.tensor([int(row["age_bucket"])], dtype=torch.long).to(device),
                torch.tensor([int(row["gender"])],      dtype=torch.long).to(device),
                torch.tensor([int(row["country"])],     dtype=torch.long).to(device),
            ).cpu().numpy().astype(np.float32)

        faiss.normalize_L2(u_emb)
        _, I = index.search(u_emb, max_k)
        retrieved = item_ids[I[0]].tolist()
        relevant  = user_positives[uid]

        for k in ks:
            results[k]["recall"].append(recall_at_k(relevant, retrieved, k))
            results[k]["precision"].append(precision_at_k(relevant, retrieved, k))
            results[k]["ndcg"].append(ndcg_at_k(relevant, retrieved, k))
            results[k]["mrr"].append(mrr(relevant, retrieved))

    print("\n=== Two-Tower Evaluation ===")
    print(f"{'K':>4}  {'Recall@K':>10}  {'Precision@K':>12}  {'NDCG@K':>8}  {'MRR':>8}")
    print("-" * 50)
    summary = {}
    for k in ks:
        r = np.mean(results[k]["recall"])
        p = np.mean(results[k]["precision"])
        n = np.mean(results[k]["ndcg"])
        m = np.mean(results[k]["mrr"])
        print(f"{k:>4}  {r:>10.4f}  {p:>12.4f}  {n:>8.4f}  {m:>8.4f}")
        summary[k] = {"recall": r, "precision": p, "ndcg": n, "mrr": m}
    return summary


# ── Ranking Metrics (DLRM) ────────────────────────────────────────────────────

def evaluate_dlrm(
    test_df: pd.DataFrame,
    artifact_dir: str = "artifacts/dlrm",
    batch_size: int = 1024,
    device_str: str = "cpu",
):
    from dlrm.model import DLRMConfig, DLRM
    from sklearn.metrics import (
        roc_auc_score, log_loss, accuracy_score,
        precision_score, recall_score, f1_score
    )

    device    = torch.device(device_str)
    out_dir   = Path(artifact_dir)
    ckpt_path = out_dir / "dlrm_best.pt"

    if not ckpt_path.exists():
        raise FileNotFoundError(f"Checkpoint not found: {ckpt_path}")

    ckpt  = torch.load(ckpt_path, map_location=device)
    cfg   = ckpt["cfg"]
    model = DLRM(cfg).to(device)
    model.load_state_dict(ckpt["model_state"])
    model.eval()

    from torch.utils.data import DataLoader
    from dlrm.train import InteractionDataset, collate

    test_ds     = InteractionDataset(test_df)
    test_loader = DataLoader(test_ds, batch_size=batch_size, shuffle=False,
                             num_workers=0, collate_fn=collate)

    all_labels, all_probs = [], []
    with torch.no_grad():
        for batch in tqdm(test_loader, desc="Evaluating DLRM"):
            labels = batch.pop("label")
            batch  = {k: v.to(device) for k, v in batch.items()}
            logits = model(batch)
            probs  = torch.sigmoid(logits).cpu().numpy()
            all_labels.append(labels.numpy())
            all_probs.append(probs)

    y_true  = np.concatenate(all_labels)
    y_prob  = np.concatenate(all_probs)
    y_pred  = (y_prob >= 0.5).astype(int)

    metrics = {
        "auc":       roc_auc_score(y_true, y_prob),
        "log_loss":  log_loss(y_true, y_prob),
        "accuracy":  accuracy_score(y_true, y_pred),
        "precision": precision_score(y_true, y_pred, zero_division=0),
        "recall":    recall_score(y_true, y_pred, zero_division=0),
        "f1":        f1_score(y_true, y_pred, zero_division=0),
    }

    print("\n=== DLRM Evaluation ===")
    for k, v in metrics.items():
        print(f"  {k:>12}: {v:.4f}")
    return metrics


# ── Main ──────────────────────────────────────────────────────────────────────

def main(args):
    _, _, test_df, vocab = load_and_split(args.raw_dir)
    all_items_df = get_all_items(args.raw_dir)

    if args.model in ("two_tower", "both"):
        evaluate_two_tower(
            test_df, all_items_df,
            artifact_dir=args.two_tower_dir,
            ks=[1, 5, 10, 20, 50],
            n_eval_users=args.n_eval_users,
        )

    if args.model in ("dlrm", "both"):
        evaluate_dlrm(
            test_df,
            artifact_dir=args.dlrm_dir,
            batch_size=args.batch_size,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Offline model evaluation")
    parser.add_argument("--model",          default="both",
                        choices=["two_tower", "dlrm", "both"])
    parser.add_argument("--raw_dir",        default="data/raw")
    parser.add_argument("--two_tower_dir",  default="artifacts/two_tower")
    parser.add_argument("--dlrm_dir",       default="artifacts/dlrm")
    parser.add_argument("--n_eval_users",   type=int, default=200)
    parser.add_argument("--batch_size",     type=int, default=1024)
    args = parser.parse_args()
    main(args)
