"""T4C: 50-Way Distributed Fan-Out Latency Simulator."""

from __future__ import annotations

import json
import math
import random


def sample_leaf_latency(rng: random.Random) -> float:
    if rng.random() < 0.02:
        return rng.uniform(450.0, 850.0)
    return rng.uniform(6.0, 14.0)


def simulate_fanout(
    num_parent_requests: int = 400,
    fanout: int = 50,
    seed: int = 2026,
) -> dict[str, float]:
    rng = random.Random(seed)
    parent_latencies: list[float] = []
    total_leaf_calls = 0
    baseline_calls = num_parent_requests * fanout

    for _ in range(num_parent_requests):
        worst = 0.0
        for _ in range(fanout):
            lat = sample_leaf_latency(rng)
            total_leaf_calls += 1
            if lat > worst:
                worst = lat
        parent_latencies.append(worst)

    parent_latencies.sort()
    p50 = parent_latencies[int(0.50 * (len(parent_latencies) - 1))]
    p99 = parent_latencies[int(0.99 * (len(parent_latencies) - 1))]
    extra_load_pct = ((total_leaf_calls - baseline_calls) / baseline_calls) * 100.0
    return {
        "p50_ms": round(p50, 2),
        "p99_ms": round(p99, 2),
        "extra_load_pct": round(extra_load_pct, 2),
    }


if __name__ == "__main__":
    print(json.dumps(simulate_fanout(), indent=2))
