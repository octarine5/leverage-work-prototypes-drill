# Offline ANN vs Online ANN Prototype (Pinterest Ads-inspired)

This one-file prototype mirrors the architecture from the blog post “Unlocking Efficient Ad Retrieval: Offline Approximate Nearest Neighbors in Pinterest Ads” (Jun 12, 2025).

What it shows
- Online ANN baseline: run ANN per request.
- Offline ANN path: batch ANN → store `<key, neighbors>` → online KV lookup + ID-based exact match.
- Benchmark prints p50/p95 latency, candidate counts, and a cost proxy (ANN searches vs KV hits/misses).

Run
```bash
python offline_ann_pinterest_ads_prototype.py
```

Notes and assumptions (not in the post)
- Uses Python + NumPy, exact cosine top-K (no ANN library dependency).
- Synthetic sizes chosen to run on a laptop; head/tail query mix to show offline KV hits vs misses.
- Stores surplus neighbors offline and slices at request time to mirror the “fixed-K mitigation” called out in the post.
