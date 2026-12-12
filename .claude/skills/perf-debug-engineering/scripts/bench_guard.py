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
quotes, whose double quotes (if any) all sit inside single-quoted spans (`python -c 'print("x")'`), is split with
shlex POSIX quoting, backslashes kept as written, and rebuilt with Windows quoting, so it runs as in a POSIX shell; if
its single quotes do not balance, or a double quote stands outside them, it is passed unchanged.
A leading `python`/`python3` token is replaced by the running interpreter on every platform. On Windows a timeout
kills the whole process tree (`taskkill /T /F`), so `--timeout` also bounds shims whose children hold the output pipes.
On Linux/macOS each command starts in a new session (`start_new_session=True`), so it leads its own process group; a
timeout, or an exception while waiting, sends SIGKILL to that whole group (`os.killpg`) before the leader is reaped,
so a shell's background child cannot outlive the run. Because the command is in its own session, a terminal Ctrl-C or
a supervisor that signals bench_guard's process group (GNU `timeout`, a CI cancel) reaches only bench_guard; so while
a command runs, bench_guard catches SIGINT, SIGTERM and SIGHUP (signals not set to be ignored, main thread only). The
handler kills the command's group at once, before anything can reap the leader (Popen.communicate() would otherwise
reap an exited leader on Ctrl-C, and the group kill would be skipped), then bench_guard reaps, closes the pipes,
restores the previous handlers and ends as that signal would have ended it: SIGINT raises KeyboardInterrupt, SIGTERM
and SIGHUP are sent again with their previous disposition (normally ending the process with the signal's status).
Limits: SIGKILL to bench_guard cannot be caught, so the command's group then survives it. A descendant that starts
its own session or group (`setsid`, `setpgid`) leaves the group and survives; when it holds an output pipe, the wait
for the pipes is cut after 5 s and the error says so. Processes that a successful run leaves behind are not killed (the
group ID may already be reused). A command that needs a controlling terminal (reads /dev/tty) fails, because the new
session has none. On Windows the signal handling is unchanged (no handler; Ctrl-C does not run taskkill).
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
import signal
import statistics
import subprocess
import sys
import threading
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


def _double_quote_outside_single_quotes(cmd: str) -> bool:
    """True when a `"` stands outside every single-quoted span (or a single quote is left open)."""
    in_single = False
    for ch in cmd:
        if ch == "'":
            in_single = not in_single
        elif ch == '"' and not in_single:
            return True
    return in_single


def _split_single_quoted(cmd: str) -> list[str] | None:
    """POSIX-quote split of a Windows command written with single quotes; None when that rule does not apply.

    Double quotes are allowed only inside single-quoted spans (`python -c 'print("x")'`), where POSIX keeps them as
    text; a double quote outside them is Windows quoting, and such a line is passed unchanged.
    """
    if "'" not in cmd or _double_quote_outside_single_quotes(cmd):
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


def _popen_kwargs() -> dict[str, Any]:
    """On POSIX the child calls setsid() before exec, so it leads a new process group that _kill_tree can kill."""
    return {} if os.name == "nt" else {"start_new_session": True}


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """Kill proc and every process it started that stayed in its tree (Windows) or process group (POSIX).

    On POSIX the group is killed only while the leader is not yet reaped (returncode None): a live or zombie leader
    keeps the group ID taken, so the signal cannot reach an unrelated group that reused the number.
    """
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                           check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    proc.kill()


STOP_SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP")


class _StopSignal(BaseException):
    """Raised by the POSIX signal handler after it killed the command's group; carries the signal and old handler."""

    def __init__(self, signum: int, previous: Any) -> None:
        super().__init__(signum)
        self.signum = signum
        self.previous = previous


class _KillGroupOnStopSignals:
    """While a POSIX command runs, SIGINT/SIGTERM/SIGHUP to bench_guard first kill the command's process group.

    The handler sends SIGKILL to the group itself, at once, so no code can reap the leader before the group is
    signalled (Popen.communicate() reaps an exited leader on KeyboardInterrupt, after which _kill_tree skips killpg).
    It then raises _StopSignal, which communicate() does not catch. Signals set to be ignored, handlers installed
    outside Python, other threads and Windows are left alone. restore() puts the previous handlers back; it is safe
    to call more than once.
    """

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        self.saved: dict[int, Any] = {}
        self.installed: list[int] = []

    def _handler(self, signum: int, frame: Any) -> None:
        if self.proc.returncode is None:  # the leader is not reaped, so the group ID is still this group's
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        raise _StopSignal(signum, self.saved.get(signum))

    def __enter__(self) -> "_KillGroupOnStopSignals":
        if os.name == "nt" or threading.current_thread() is not threading.main_thread():
            return self
        try:
            for name in STOP_SIGNALS:
                signum = getattr(signal, name, None)
                if signum is None:
                    continue
                previous = signal.getsignal(signum)
                if previous is None or previous == signal.SIG_IGN:
                    continue  # ignored (nohup, background job) or set outside Python: keep it as it is
                self.saved[signum] = previous
                signal.signal(signum, self._handler)
                self.installed.append(signum)
        except BaseException:
            self.restore()
            raise
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.restore()

    def restore(self) -> None:
        while self.installed:
            signum = self.installed[-1]
            signal.signal(signum, self.saved[signum])
            self.installed.pop()


def _end_as_signal(stop: _StopSignal) -> None:
    """After cleanup, end the way the signal would have ended bench_guard without the temporary handler."""
    previous = stop.previous
    if previous is signal.default_int_handler:
        raise KeyboardInterrupt from None
    if previous == signal.SIG_DFL:
        os.kill(os.getpid(), stop.signum)  # default action: the process ends with this signal's status
    elif callable(previous):
        previous(stop.signum, None)
    raise RuntimeError(f"Command stopped: bench_guard received signal {stop.signum}")


def _drain_after_kill(proc: subprocess.Popen[str]) -> bool:
    """Wait up to 5 s for the output pipes to close; False when a process outside the tree/group still holds one."""
    try:
        proc.communicate(timeout=5)
        return True
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        return False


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
            **_popen_kwargs(),
        )
    except OSError as exc:
        raise RuntimeError(f"Command could not be started ({exc}): {cmd}") from exc
    stop_guard = _KillGroupOnStopSignals(proc)
    try:
        with stop_guard:
            stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        _kill_tree(proc)
        drained = _drain_after_kill(proc)
        msg = f"Command timed out after {timeout_s:g} s: {cmd}"
        if not drained and os.name != "nt":
            msg += ("\nA process outside the command's process group (one that started its own session or group) "
                    "still held an output pipe 5 s after the group was killed; it was not killed and may still run.")
        raise RuntimeError(msg) from exc
    except BaseException as exc:
        # A stop signal, Ctrl-C (KeyboardInterrupt) or any other error while waiting: do not leave the benchmark
        # running. A stop signal's handler has already killed the group before the leader could be reaped.
        if os.name != "nt":
            _kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        if isinstance(exc, _StopSignal):
            stop_guard.restore()  # the signal is sent again below: it must reach the previous handler
            _end_as_signal(exc)
        raise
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
