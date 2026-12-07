"""T5A: ML Inference Benchmark."""

from __future__ import annotations

import hashlib
import json
import math
import random
import time

# Simulated optional imports pattern for static + runtime audit
try:
    import torch  # type: ignore
except ImportError:
    torch = None

try:
    import onnxruntime  # type: ignore
except ImportError:
    onnxruntime = None


def broken_gpu_timer_snippet() -> float:
    if torch is None or not torch.cuda.is_available():
        return 0.0
    x = torch.randn((512, 512), device="cuda")
    t0 = time.perf_counter()
    y = x @ x
    return (time.perf_counter() - t0) * 1000.0


def broken_ort_infer_snippet(session, feed: dict) -> object:
    if onnxruntime is None or session is None:
        return None
    return session.run(None, feed)


def make_mlp_workload(batch: int = 256, d_in: int = 128, d_out: int = 64, seed: int = 77):
    rng = random.Random(seed)
    x = [[rng.uniform(-1.0, 1.0) for _ in range(d_in)] for _ in range(batch)]
    w = [[rng.uniform(-0.2, 0.2) for _ in range(d_out)] for _ in range(d_in)]
    b = [rng.uniform(-0.1, 0.1) for _ in range(d_out)]
    return x, w, b


def run_inference(x: list[list[float]], w: list[list[float]], b: list[float]) -> list[list[float]]:
    # Defect: Unfused sample-by-sample nested Python loops
    out: list[list[float]] = []
    d_in = len(w)
    d_out = len(b)
    for row in x:
        y_row: list[float] = []
        for j in range(d_out):
            acc = b[j]
            for i in range(d_in):
                acc += row[i] * w[i][j]
            # GELU-like tanh activation
            y_row.append(0.5 * acc * (1.0 + math.tanh(0.79788456 * (acc + 0.044715 * acc * acc * acc))))
        out.append(y_row)
    return out


def main() -> None:
    x, w, b = make_mlp_workload()
    out = run_inference(x, w, b)
    # Deterministic summary checksum rounded to 4 decimals for cross-backend float parity
    flat_sum = sum(sum(r) for r in out)
    sample_vals = [round(out[0][0], 4), round(out[-1][-1], 4), round(flat_sum, 3)]
    print(f"ML_OUT={json.dumps(sample_vals)}")


if __name__ == "__main__":
    main()
