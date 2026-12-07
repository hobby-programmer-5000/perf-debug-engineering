"""T3A: Multi-Query Cosine Top-K Search."""

from __future__ import annotations

import hashlib
import json
import math
import random
import sys


def make_dataset(n_docs: int = 6000, dim: int = 128, n_queries: int = 16, seed: int = 2026):
    rng = random.Random(seed)
    docs = [[rng.uniform(-1.0, 1.0) for _ in range(dim)] for _ in range(n_docs)]
    queries = [[rng.uniform(-1.0, 1.0) for _ in range(dim)] for _ in range(n_queries)]
    return docs, queries


def topk_search(docs: list[list[float]], queries: list[list[float]], k: int = 5) -> list[list[int]]:
    results: list[list[int]] = []
    for q in queries:
        q_norm = math.sqrt(sum(v * v for v in q)) or 1.0
        scored: list[tuple[float, int]] = []
        for idx, d in enumerate(docs):
            d_norm = math.sqrt(sum(v * v for v in d)) or 1.0
            dot = sum(a * b for a, b in zip(q, d))
            scored.append((dot / (q_norm * d_norm), idx))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        results.append([idx for _, idx in scored[:k]])
    return results


def main() -> None:
    docs, queries = make_dataset()
    res = topk_search(docs, queries, k=5)
    digest = hashlib.sha256(json.dumps(res).encode("utf-8")).hexdigest()[:16]
    print(f"TOPK_SHA={digest}")


if __name__ == "__main__":
    main()
