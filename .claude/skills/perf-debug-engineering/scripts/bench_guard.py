#!/usr/bin/env python3
"""Deterministic micro-benchmark & A/B regression gate.

Enforces:
- Time-based warmup (>= 500 ms default) to avoid JIT Tier-0 bias
- Multi-run median, p95, IQR, and deterministic bootstrap 95% CI
- Output checksum parity (exact SHA-256 or bounded float tolerance)
- Container cgroup v2 CPU quota vs BLAS/OMP thread oversubscription check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import shlex
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def detect_cgroup_quota() -> dict[str, Any]:
    """Inspect Linux cgroup v2 cpu.max and BLAS/OMP thread env vars."""
    host_cpus = os.cpu_count() or 1
    info: dict[str, Any] = {
        "host_cpus": host_cpus,
        "cgroup_v2_quota_cpus": None,
        "env_threads": {
            k: os.environ.get(k)
            for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")
        },
        "warnings": [],
    }
    cpu_max = Path("/sys/fs/cgroup/cpu.max")
    if cpu_max.exists():
        try:
            parts = cpu_max.read_text(encoding="utf-8").strip().split()
            if len(parts) == 2 and parts[0] != "max":
                quota, period = int(parts[0]), int(parts[1])
                if period > 0:
                    eff = max(1, math.ceil(quota / period))
                    info["cgroup_v2_quota_cpus"] = eff
                    if host_cpus > eff:
                        for env_key, val in info["env_threads"].items():
                            if val is None:
                                info["warnings"].append(
                                    f"{env_key} unset in cgroup-limited container ({eff} vCPUs vs {host_cpus} host CPUs); risk of BLAS/OpenMP thread oversubscription."
                                )
                            else:
                                try:
                                    if int(val) > eff:
                                        info["warnings"].append(
                                            f"{env_key}={val} exceeds cgroup v2 quota ({eff} vCPUs)."
                                        )
                                except ValueError:
                                    info["warnings"].append(f"{env_key}={val!r} is not an integer.")
        except OSError:
            pass
    return info


def _parse_cmd_argv(cmd: str) -> list[str]:
    argv = shlex.split(cmd, posix=(os.name != "nt"))
    if os.name == "nt":
        argv = [
            tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'") else tok
            for tok in argv
        ]
    if argv and argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    return argv


def run_once(cmd: str, timeout_s: float) -> tuple[float, str]:
    argv = _parse_cmd_argv(cmd)
    if not argv:
        raise RuntimeError("Empty command string")
    t0 = time.perf_counter()
    proc = subprocess.run(
        argv,
        shell=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit={proc.returncode}): {cmd}\nstderr={proc.stderr.strip()[:400]}"
        )
    return elapsed_ms, proc.stdout.strip()


def bootstrap_median_ci(samples: list[float], n_boot: int = 1000, seed: int = 42) -> tuple[float, float]:
    if len(samples) < 2:
        val = samples[0] if samples else 0.0
        return val, val
    rng = random.Random(seed)
    n = len(samples)
    medians = sorted(statistics.median(rng.choices(samples, k=n)) for _ in range(n_boot))
    lo = medians[int(0.025 * n_boot)]
    hi = medians[min(n_boot - 1, int(0.975 * n_boot))]
    return lo, hi


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * pct
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def benchmark_command(cmd: str, warmup_ms: float, runs: int, timeout_s: float) -> tuple[dict[str, Any], str]:
    warm_start = time.perf_counter()
    warmup_iters = 0
    last_out = ""
    while True:
        _, last_out = run_once(cmd, timeout_s)
        warmup_iters += 1
        if (time.perf_counter() - warm_start) * 1000.0 >= warmup_ms:
            break

    samples: list[float] = []
    outputs: set[str] = set()
    timed_last_out = last_out
    for _ in range(max(1, runs)):
        ms, out = run_once(cmd, timeout_s)
        samples.append(ms)
        outputs.add(out)
        timed_last_out = out

    sorted_s = sorted(samples)
    med = statistics.median(sorted_s)
    p95 = percentile(sorted_s, 0.95)
    q1 = percentile(sorted_s, 0.25)
    q3 = percentile(sorted_s, 0.75)
    iqr = q3 - q1
    rel_iqr_pct = (iqr / med * 100.0) if med > 0 else 0.0
    ci_lo, ci_hi = bootstrap_median_ci(sorted_s)
    sha = hashlib.sha256(timed_last_out.encode("utf-8")).hexdigest()

    warnings: list[str] = []
    if med < 200.0:
        warnings.append(
            f"Median {med:.2f} ms < 200 ms: subprocess startup/import overhead may dominate; use in-process harness for sub-200ms kernels."
        )
    if rel_iqr_pct > 25.0:
        warnings.append(
            f"High timing spread (rel_iqr={rel_iqr_pct:.1f}% > 25%): consider pinning CPU/threads or increasing --runs."
        )

    stats = {
        "cmd": cmd,
        "warmup_iters": warmup_iters,
        "runs": len(samples),
        "median_ms": round(med, 4),
        "p95_ms": round(p95, 4),
        "iqr_ms": round(iqr, 4),
        "rel_iqr_pct": round(rel_iqr_pct, 2),
        "ci95_ms": [round(ci_lo, 4), round(ci_hi, 4)],
        "min_ms": round(sorted_s[0], 4),
        "max_ms": round(sorted_s[-1], 4),
        "deterministic_output": len(outputs) == 1,
        "output_sha256": sha,
        "output_sample": timed_last_out[:160],
        "warnings": warnings,
    }
    return stats, timed_last_out


def check_parity(out_a: str, out_b: str, float_tol: float | None) -> tuple[bool, str]:
    if out_a == out_b:
        return True, "exact_match"
    if float_tol is not None:
        try:
            fa, fb = float(out_a), float(out_b)
            diff = abs(fa - fb)
            if math.isfinite(diff) and diff <= float_tol:
                return True, f"float_within_tol(diff={diff:.3e} <= {float_tol:.3e})"
            return False, f"float_mismatch(diff={diff:.3e} > {float_tol:.3e})"
        except ValueError:
            return False, "non_numeric_mismatch"
    return False, "sha256_mismatch"


def main() -> int:
    parser = argparse.ArgumentParser(description="Warmup-guarded A/B benchmark and parity verifier.")
    parser.add_argument("--cmd-before", required=True, help="Baseline command to benchmark.")
    parser.add_argument("--cmd-after", help="Optimized command to compare against baseline.")
    parser.add_argument("--warmup-ms", type=float, default=500.0, help="Minimum warmup duration in ms (default: 500).")
    parser.add_argument("--runs", type=int, default=7, help="Number of timed runs (default: 7).")
    parser.add_argument("--timeout", type=float, default=60.0, help="Per-run timeout in seconds.")
    parser.add_argument("--float-tol", type=float, default=None, help="Optional numeric tolerance if stdout is a scalar float.")
    parser.add_argument("--min-speedup", type=float, default=1.0, help="Minimum required median speedup ratio (default: 1.0).")
    parser.add_argument("--max-rel-iqr", type=float, default=None, help="Optional maximum allowed relative IQR spread %% (e.g. 20.0).")
    parser.add_argument("--check-cgroup", action="store_true", help="Inspect container cgroup v2 CPU quota vs BLAS/OMP env.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args()

    result: dict[str, Any] = {"status": "PASS", "failures": [], "warnings": []}
    if args.check_cgroup:
        result["cgroup"] = detect_cgroup_quota()

    before, before_full_out = benchmark_command(args.cmd_before, args.warmup_ms, args.runs, args.timeout)
    result["before"] = before
    result["warnings"].extend(f"[before] {w}" for w in before.get("warnings", []))
    if not before["deterministic_output"]:
        result["failures"].append("Baseline command produced non-deterministic stdout across runs.")
    if args.max_rel_iqr is not None and before["rel_iqr_pct"] > args.max_rel_iqr:
        result["failures"].append(
            f"Baseline relative IQR {before['rel_iqr_pct']:.2f}% exceeds --max-rel-iqr {args.max_rel_iqr:.2f}%."
        )

    if args.cmd_after:
        after, after_full_out = benchmark_command(args.cmd_after, args.warmup_ms, args.runs, args.timeout)
        result["after"] = after
        result["warnings"].extend(f"[after] {w}" for w in after.get("warnings", []))
        if not after["deterministic_output"]:
            result["failures"].append("Optimized command produced non-deterministic stdout across runs.")
        if args.max_rel_iqr is not None and after["rel_iqr_pct"] > args.max_rel_iqr:
            result["failures"].append(
                f"Optimized relative IQR {after['rel_iqr_pct']:.2f}% exceeds --max-rel-iqr {args.max_rel_iqr:.2f}%."
            )

        # Verify parity against FULL untruncated stdout & SHA-256 (never truncated 160-char output_sample!)
        if before["output_sha256"] == after["output_sha256"]:
            parity_ok, parity_reason = True, "exact_sha256_match"
        else:
            parity_ok, parity_reason = check_parity(before_full_out, after_full_out, args.float_tol)
        result["parity"] = {"ok": parity_ok, "detail": parity_reason}
        if not parity_ok:
            result["failures"].append(f"Output parity failed: {parity_reason}")

        speedup = before["median_ms"] / max(after["median_ms"], 1e-9)
        reduction_pct = (1.0 - after["median_ms"] / max(before["median_ms"], 1e-9)) * 100.0
        result["comparison"] = {
            "speedup_x": round(speedup, 4),
            "latency_reduction_pct": round(reduction_pct, 2),
        }
        if speedup < args.min_speedup:
            result["failures"].append(
                f"Speedup {speedup:.2f}x below required minimum {args.min_speedup:.2f}x."
            )

    if result["failures"]:
        result["status"] = "FAIL"

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"[{result['status']}] bench_guard")
        print(
            f"  Before: median={before['median_ms']} ms (p95={before['p95_ms']}, IQR={before['iqr_ms']}, warmup={before['warmup_iters']}x)"
        )
        if "after" in result:
            a = result["after"]
            c = result["comparison"]
            print(
                f"  After : median={a['median_ms']} ms (p95={a['p95_ms']}, IQR={a['iqr_ms']}, warmup={a['warmup_iters']}x)"
            )
            print(
                f"  Delta : {c['speedup_x']:.2f}x ({c['latency_reduction_pct']:+.2f}%) | parity={result['parity']['detail']}"
            )
        if args.check_cgroup and result["cgroup"]["warnings"]:
            for w in result["cgroup"]["warnings"]:
                print(f"  [WARN] {w}")
        for f in result["failures"]:
            print(f"  [FAIL] {f}")

    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
