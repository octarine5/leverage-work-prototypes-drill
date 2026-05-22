"""
Build a Faiss ANN index from item tower embeddings.

Steps:
  1. Load trained model checkpoint
  2. Run item tower over ALL items → item_embeddings.npy
  3. Build Faiss IndexFlatIP  (exact, dot product) for small catalogs
     or     Faiss IndexIVFPQ  (approximate, compressed) for large catalogs
  4. Save index → artifacts/two_tower/item_index.faiss
  5. Save id mapping → artifacts/two_tower/item_ids.npy

Run from project root:
    python -m two_tower.build_index [--use_ivfpq] [--nlist 100]
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).parent.parent))

from data.preprocess import get_all_items
from two_tower.model import TwoTowerConfig, TwoTowerModel


def build_embeddings(model, items_df, device, batch_size=1024):
    model.eval()
    item_tower = model.item_tower

    all_embs = []
    n = len(items_df)
    for start in range(0, n, batch_size):
        chunk = items_df.iloc[start : start + batch_size]
        with torch.no_grad():
            embs = item_tower(
                torch.tensor(chunk["item_id"].values,      dtype=torch.long).to(device),
                torch.tensor(chunk["category"].values,     dtype=torch.long).to(device),
                torch.tensor(chunk["brand_id"].values,     dtype=torch.long).to(device),
                torch.tensor(chunk["price_bucket"].values, dtype=torch.long).to(device),
            )
        all_embs.append(embs.cpu().numpy())
    return np.vstack(all_embs).astype(np.float32)


def build_index(embeddings: np.ndarray, use_ivfpq: bool, nlist: int, m: int):
    import faiss

    d = embeddings.shape[1]
    faiss.normalize_L2(embeddings)   # ensure unit vectors for inner-product = cosine

    if use_ivfpq:
        # IVF + Product Quantization: fast & memory-efficient for large catalogs
        quantizer = faiss.IndexFlatIP(d)
        index = faiss.IndexIVFPQ(quantizer, d, nlist, m, 8)   # 8-bit codes
        index.train(embeddings)
        index.add(embeddings)
        index.nprobe = max(1, nlist // 10)   # scan ~10% of clusters at query time
        print(f"Built IndexIVFPQ  (d={d}, nlist={nlist}, m={m})")
    else:
        # Exact inner-product search (suitable for ≤ 1M items)
        index = faiss.IndexFlatIP(d)
        index.add(embeddings)
        print(f"Built IndexFlatIP (d={d}, n={embeddings.shape[0]})")

    return index


def main(args):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    out_dir = Path(args.artifact_dir)
    ckpt_path = out_dir / "two_tower_best.pt"

    if not ckpt_path.exists():
        raise FileNotFoundError(
            f"Checkpoint not found at {ckpt_path}. "
            "Run `python -m two_tower.train` first."
        )

    # Load model
    ckpt = torch.load(ckpt_path, map_location=device)
    cfg: TwoTowerConfig = ckpt["cfg"]
    model = TwoTowerModel(cfg).to(device)
    model.load_state_dict(ckpt["model_state"])
    print(f"Loaded model from {ckpt_path}")

    # Load items
    items_df = get_all_items(args.raw_dir)
    print(f"Building embeddings for {len(items_df):,} items ...")
    embeddings = build_embeddings(model, items_df, device, args.batch_size)

    # Save raw embeddings
    emb_path = out_dir / "item_embeddings.npy"
    np.save(emb_path, embeddings)
    print(f"Saved item embeddings → {emb_path}  shape={embeddings.shape}")

    # Save item IDs (positional mapping: index i → item_id)
    ids_path = out_dir / "item_ids.npy"
    np.save(ids_path, items_df["item_id"].values.astype(np.int64))
    print(f"Saved item ID mapping → {ids_path}")

    # Build Faiss index
    index = build_index(embeddings, args.use_ivfpq, args.nlist, args.pq_m)

    import faiss
    index_path = out_dir / "item_index.faiss"
    faiss.write_index(index, str(index_path))
    print(f"Saved Faiss index    → {index_path}")

    # Quick sanity check
    query = embeddings[:1]
    faiss.normalize_L2(query)
    D, I = index.search(query, 5)
    print(f"Sanity check — top-5 neighbors of item 0: {I[0]}  scores: {D[0].round(3)}")
    print("Index build complete.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build Faiss ANN index for Two-Tower")
    parser.add_argument("--raw_dir",      default="data/raw")
    parser.add_argument("--artifact_dir", default="artifacts/two_tower")
    parser.add_argument("--batch_size",   type=int,  default=1024)
    parser.add_argument("--use_ivfpq",    action="store_true",
                        help="Use IVF+PQ (approximate, fast) instead of exact FlatIP")
    parser.add_argument("--nlist",        type=int,  default=100,
                        help="Number of Voronoi cells for IVF index")
    parser.add_argument("--pq_m",         type=int,  default=8,
                        help="Number of PQ subquantizers (must divide embedding_dim)")
    args = parser.parse_args()
    main(args)
