#!/usr/bin/env python3
"""Deterministic micro-benchmark & A/B regression gate.

Enforces:
- Time-based warmup (>= 500 ms default) to avoid JIT Tier-0 bias
- Multi-run median, p95, IQR, and deterministic bootstrap 95% CI
- Output checksum parity (exact SHA-256 or bounded float tolerance)
- Optional interleaved runs (A,B / B,A) so machine drift hits both sides, and a gate on the lower bound of the
  paired bootstrap 95% CI of the speedup (`--interleave`, `--min-speedup-ci`)
- Container cgroup v2 CPU quota vs BLAS/OMP thread oversubscription check
- A failing, hanging or unstartable command is reported as status FAIL (JSON still emitted), never a traceback

Commands run without a shell. On POSIX the string is split with shlex (POSIX rules). On Windows the command line is
passed to CreateProcess unchanged, so the child parses the same argv it would get from a shell; only the first token is
resolved through PATH/PATHEXT, which lets `.cmd`/`.bat` shims such as npm and npx run (Windows starts those through
cmd.exe, which interprets `%VAR%`, `&` and `^` in their arguments). Exception: a Windows command that contains single
quotes and no double quotes (`python -c 'print(1)'`) is split with shlex POSIX quoting, backslashes kept as written,
and rebuilt with Windows quoting, so it runs as in a POSIX shell; if its quotes do not balance it is passed unchanged.
A leading `python`/`python3` token is replaced by the running interpreter on every platform. On Windows a timeout
kills the whole process tree (`taskkill /T /F`), so `--timeout` also bounds shims whose children hold the output pipes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import shlex
import shutil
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


PYTHON_ALIASES = {"python", "python3"}


def _split_first_token(cmd: str) -> tuple[str, str]:
    """Split a Windows command line into its program token (quotes removed) and the untouched remainder."""
    s = cmd.lstrip()
    if s.startswith('"'):
        end = s.find('"', 1)
        if end < 0:
            return s[1:], ""
        return s[1:end], s[end + 1 :]
    first = s.split(None, 1)[0] if s.strip() else ""
    return first, s[len(first) :]


def _split_single_quoted(cmd: str) -> list[str] | None:
    """POSIX-quote split of a Windows command written with single quotes only; None when that rule does not apply."""
    if "'" not in cmd or '"' in cmd:
        return None
    lex = shlex.shlex(cmd, posix=True)
    lex.whitespace_split = True
    lex.commenters = ""
    lex.escape = ""  # keep backslashes: they are path separators on Windows
    try:
        return list(lex)
    except ValueError:  # unbalanced quote, e.g. an apostrophe: pass the line unchanged
        return None


def _resolve_program(first: str) -> str:
    return sys.executable if first in PYTHON_ALIASES else (shutil.which(first) or first)


def build_command(cmd: str) -> str | list[str]:
    """Return what subprocess should start: a command-line string on Windows, an argv list elsewhere."""
    if os.name == "nt":
        argv = _split_single_quoted(cmd)
        if argv:
            return subprocess.list2cmdline([_resolve_program(argv[0]), *argv[1:]])
        first, rest = _split_first_token(cmd)
        if not first:
            raise RuntimeError("Empty command string")
        return subprocess.list2cmdline([_resolve_program(first)]) + rest
    argv = shlex.split(cmd, posix=True)
    if not argv:
        raise RuntimeError("Empty command string")
    if argv[0] in PYTHON_ALIASES:
        argv[0] = sys.executable
    return argv


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """Kill proc and, on Windows, every process it started (a .cmd shim's child keeps the output pipes open)."""
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                           check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    proc.kill()


def run_once(cmd: str, timeout_s: float) -> tuple[float, str]:
    """Run cmd once; raise RuntimeError (never a raw subprocess error) on failure, timeout or start failure."""
    command = build_command(cmd)
    t0 = time.perf_counter()
    try:
        proc = subprocess.Popen(
            command,
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise RuntimeError(f"Command could not be started ({exc}): {cmd}") from exc
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass  # a process outside the tree still holds a pipe; give up on its output
        raise RuntimeError(f"Command timed out after {timeout_s:g} s: {cmd}") from exc
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit={proc.returncode}): {cmd}\nstderr={stderr.strip()[:400]}"
        )
    return elapsed_ms, stdout.strip()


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


def warmup(cmd: str, warmup_ms: float, timeout_s: float) -> tuple[int, str]:
    warm_start = time.perf_counter()
    warmup_iters = 0
    last_out = ""
    while True:
        _, last_out = run_once(cmd, timeout_s)
        warmup_iters += 1
        if (time.perf_counter() - warm_start) * 1000.0 >= warmup_ms:
            break
    return warmup_iters, last_out


def benchmark_command(cmd: str, warmup_ms: float, runs: int, timeout_s: float) -> tuple[dict[str, Any], str]:
    warmup_iters, last_out = warmup(cmd, warmup_ms, timeout_s)
    samples: list[float] = []
    outputs: list[str] = []
    for _ in range(max(1, runs)):
        ms, out = run_once(cmd, timeout_s)
        samples.append(ms)
        outputs.append(out)
    return summarize(cmd, warmup_iters, samples, outputs)


def benchmark_interleaved(
    cmd_a: str, cmd_b: str, warmup_ms: float, runs: int, timeout_s: float
) -> tuple[tuple[dict[str, Any], str], tuple[dict[str, Any], str]]:
    """Run A,B on even rounds and B,A on odd rounds, so slow drift in machine load affects both sides."""
    wa, _ = warmup(cmd_a, warmup_ms, timeout_s)
    wb, _ = warmup(cmd_b, warmup_ms, timeout_s)
    sa: list[float] = []
    sb: list[float] = []
    oa: list[str] = []
    ob: list[str] = []
    for i in range(max(1, runs)):
        for label in ("AB" if i % 2 == 0 else "BA"):
            ms, out = run_once(cmd_a if label == "A" else cmd_b, timeout_s)
            (sa if label == "A" else sb).append(ms)
            (oa if label == "A" else ob).append(out)
    return summarize(cmd_a, wa, sa, oa), summarize(cmd_b, wb, sb, ob)


def paired_speedup_ci(before: list[float], after: list[float], n_boot: int = 2000, seed: int = 42) -> tuple[float, float]:
    """Bootstrap 95% CI of median(before)/median(after), resampling run indices (pairs stay together)."""
    n = min(len(before), len(after))
    if n < 2:
        r = statistics.median(before) / max(statistics.median(after), 1e-9)
        return r, r
    rng = random.Random(seed)
    ratios = []
    for _ in range(n_boot):
        idx = [rng.randrange(n) for _ in range(n)]
        ratios.append(statistics.median(before[i] for i in idx) / max(statistics.median(after[i] for i in idx), 1e-9))
    ratios.sort()
    return ratios[int(0.025 * n_boot)], ratios[min(n_boot - 1, int(0.975 * n_boot))]


def summarize(cmd: str, warmup_iters: int, samples: list[float], outputs_seq: list[str]) -> tuple[dict[str, Any], str]:
    outputs = set(outputs_seq)
    timed_last_out = outputs_seq[-1]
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
        "samples_ms": [round(x, 4) for x in samples],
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
    parser.add_argument("--interleave", action="store_true", help="Alternate before/after runs (A,B then B,A) instead of all-before-then-all-after.")
    parser.add_argument("--min-speedup-ci", type=float, default=None, help="Require the lower bound of the paired bootstrap 95%% CI of the speedup to reach this (e.g. 2.0 for 'at least 2x').")
    parser.add_argument("--max-rel-iqr", type=float, default=None, help="Optional maximum allowed relative IQR spread %% (e.g. 20.0).")
    parser.add_argument("--check-cgroup", action="store_true", help="Inspect container cgroup v2 CPU quota vs BLAS/OMP env.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args()

    result: dict[str, Any] = {"status": "PASS", "failures": [], "warnings": []}
    if args.check_cgroup:
        result["cgroup"] = detect_cgroup_quota()

    result["interleaved"] = bool(args.cmd_after and args.interleave)
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    before_full_out = after_full_out = ""
    if args.cmd_after and args.interleave:
        try:
            (before, before_full_out), (after, after_full_out) = benchmark_interleaved(
                args.cmd_before, args.cmd_after, args.warmup_ms, args.runs, args.timeout)
        except RuntimeError as exc:
            result["failures"].append(f"interleaved before/after run failed: {exc}")
    else:
        try:
            before, before_full_out = benchmark_command(args.cmd_before, args.warmup_ms, args.runs, args.timeout)
        except RuntimeError as exc:
            result["failures"].append(f"before command failed: {exc}")
        if args.cmd_after:
            try:
                after, after_full_out = benchmark_command(args.cmd_after, args.warmup_ms, args.runs, args.timeout)
            except RuntimeError as exc:
                result["failures"].append(f"after command failed: {exc}")

    if before is not None:
        result["before"] = before
        result["warnings"].extend(f"[before] {w}" for w in before.get("warnings", []))
        if not before["deterministic_output"]:
            result["failures"].append("Baseline command produced non-deterministic stdout across runs.")
        if args.max_rel_iqr is not None and before["rel_iqr_pct"] > args.max_rel_iqr:
            result["failures"].append(
                f"Baseline relative IQR {before['rel_iqr_pct']:.2f}% exceeds --max-rel-iqr {args.max_rel_iqr:.2f}%."
            )

    if after is not None:
        result["after"] = after
        result["warnings"].extend(f"[after] {w}" for w in after.get("warnings", []))
        if not after["deterministic_output"]:
            result["failures"].append("Optimized command produced non-deterministic stdout across runs.")
        if args.max_rel_iqr is not None and after["rel_iqr_pct"] > args.max_rel_iqr:
            result["failures"].append(
                f"Optimized relative IQR {after['rel_iqr_pct']:.2f}% exceeds --max-rel-iqr {args.max_rel_iqr:.2f}%."
            )

    if before is not None and after is not None:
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
        ci_lo, ci_hi = paired_speedup_ci(before["samples_ms"], after["samples_ms"])
        result["comparison"] = {
            "speedup_x": round(speedup, 4),
            "speedup_ci95": [round(ci_lo, 4), round(ci_hi, 4)],
            "latency_reduction_pct": round(reduction_pct, 2),
        }
        if args.min_speedup_ci is not None and ci_lo < args.min_speedup_ci:
            result["failures"].append(
                f"Speedup CI95 lower bound {ci_lo:.2f}x below required {args.min_speedup_ci:.2f}x."
            )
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
        if before is not None:
            print(
                f"  Before: median={before['median_ms']} ms (p95={before['p95_ms']}, IQR={before['iqr_ms']}, warmup={before['warmup_iters']}x)"
            )
        if after is not None:
            a = after
            print(
                f"  After : median={a['median_ms']} ms (p95={a['p95_ms']}, IQR={a['iqr_ms']}, warmup={a['warmup_iters']}x)"
            )
        if "comparison" in result:
            c = result["comparison"]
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
