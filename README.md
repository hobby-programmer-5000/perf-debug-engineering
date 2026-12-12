# `perf-debug-engineering`

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Agent Skill](https://img.shields.io/badge/Agent_Skill-Standalone_%26_Model--Agnostic-10b981)](./skills/perf-debug-engineering/SKILL.md)
[![Co-authored with Antigravity](https://img.shields.io/badge/Co--authored_with-Google_Antigravity_%2F_Gemini-4285F4?logo=googlegemini&logoColor=white)](#contributors--role-division)
[![Benchmark](https://img.shields.io/badge/perf--debug--bench-6_Domains_%7C_28_Checks-6366f1)](./perf-debug-bench/README.md)

A standalone, model-agnostic **Agent Skill** for systematic root-cause debugging and high-performance, high-fidelity engineering across 6 technical domains—bundled with zero-dependency Python diagnostic probes and a reproducible 6-domain A/B evaluation benchmark (`perf-debug-bench`).

## Why This Exists

AI coding agents frequently guess at bottlenecks before profiling, report cold-JIT or subprocess-import noise as algorithmic speedups, approve visual or audio regressions from static reading alone, or oscillate in bloated contexts. `perf-debug-engineering` enforces a strict **5-stage measure-first execution protocol**, loads only the relevant domain pack on demand, and pairs every optimization with executable probes and clean-room verification.

---

## Repository Structure

```text
perf-debug-engineering/
├── skills/
│   └── perf-debug-engineering/          # Standalone Agent Skill (open Agent Skills format)
│       ├── SKILL.md                     # Core router, 5-stage protocol & 11 hard guardrails
│       ├── references/                  # Progressive-disclosure domain packs (6 domains + literature frontiers)
│       │   ├── 01-systematic-debugging.md
│       │   ├── 02-graphics-3d-gpu.md
│       │   ├── 03-systems-cpu-native.md
│       │   ├── 04-web-db-distributed.md
│       │   ├── 05-ai-ml-agentic.md
│       │   ├── 06-video-audio-dsp.md
│       │   └── literature_frontiers_2026.md
│       └── scripts/                     # Zero-dependency Python 3.10+ diagnostic probes
│           ├── bench_guard.py           # Shell-free warmup-guarded A/B runner (Windows .cmd/.bat shims via cmd.exe) + full SHA-256 parity & rel-IQR gate
│           ├── leak_pattern_scan.py     # AST-based Python leak/TF32-precision/N+1 + WebGL/FSL/RT-audio scanner
│           ├── visual_quality_probe.py  # Vectorized 1:1 native crop, Laplacian sharpness & temporal sizzle
│           ├── test_probes.py           # Unit & regression tests for bundled probes
│           └── test_audit_regressions.py # Regression tests for the 2026-12 audit fixes
├── perf-debug-bench/                    # Reproducible 6-domain A/B benchmark suite (clean baseline)
│   ├── README.md                        # Setup & evaluation protocol
│   ├── PROMPTS.md                       # Isolated zero-hint Arm A / Arm B / Clean-Room prompts
│   ├── grade_suite.py                   # Deterministic RLVR grader (T1–T6)
│   ├── reset_suite.py                   # Golden baseline snapshot & reset utility
│   ├── t1_debug_race/ ... t6_video_audio_dsp/
│   └── _golden_baseline/                # Sealed fixtures + oracles the grader runs (see perf-debug-bench/README.md)
├── tests/
│   └── test_perf_debug_bench.py         # Grader & reset regression tests (run on temporary copies)
├── LICENSE                              # MIT License
└── README.md
```

---

## Installation

### Option 1: Install via Agent Skills CLI
```bash
npx skills add hobby-programmer-5000/perf-debug-engineering
```

### Option 2: Manual Installation (Antigravity / Claude Code / Codex / Cursor)
Clone the repository and copy `skills/perf-debug-engineering` into your agent's global or project skills directory:

```bash
git clone https://github.com/hobby-programmer-5000/perf-debug-engineering.git

# Example global skill locations (pick the one your agent uses):
#   ~/.gemini/config/skills/perf-debug-engineering
#   ~/.agents/skills/perf-debug-engineering
#   ~/.claude/skills/perf-debug-engineering
```

The skill is **100% standalone** (zero external plugin requirements) and **model-agnostic** (routed by capability tier—`Fast`, `Balanced`, `Frontier`—rather than hardcoded vendor model IDs).

---

## Core Architecture

### 5-Stage Measure-First Execution Protocol
1. **Baseline Lock & Profile First** — Lock a deterministic correctness oracle (tests, numerical tolerance, or SHA-256 parity) and profile real hotspots before editing code.
2. **Isolate Minimal Reproducible Example (MRE)** — Fix seeds/threads, shrink via delta debugging (`ddmin`) or `git bisect`, and instrument with sanitizers or `leak_pattern_scan.py`.
3. **Classify the Bottleneck Regime** — Map findings to physical limits: CPU Roofline (`FLOP/Byte`), GPU Speed-of-Light (`SOL%`), Browser LoAF (`> 50 ms`) / SQL `EXPLAIN (ANALYZE, BUFFERS)` / fan-out tail latency, or HBM/context-rot bounds.
4. **Surgical Optimization (One Axis at a Time)** — Prioritize work elimination and data movement before micro-optimizations; externalize `90s+` builds/renders outside active LLM turns.
5. **Deterministic Verification & Anti-Regression Gate** — Require warmed-up A/B benchmarks (separating in-process kernel time from cold-import startup), executable adversarial probes, 1:1 visual crops + temporal sizzle checks, direct audio listening, and optional fresh-context read-only clean-room verification.

### 6 Progressive-Disclosure Domain Packs
| # | Domain | Key Coverage |
| :-: | :--- | :--- |
| 01 | **Systematic Debugging & Sanitizers** | ASan/TSan/UBSan/MSan, `rr`, `ddmin`, `git bisect`, `Decimal` rounding, constant-time auth checks |
| 02 | **3D Graphics, WebGL2/WebGPU & Path Tracing** | Nsight SOL, `InstancedMesh`, GPU vertex offload, VRAM `.dispose()` + `webglcontextlost`, 1:1 crops & 15-frame temporal sizzle |
| 03 | **Systems, CPU/Memory & Native** | Roofline, 64B false sharing, L2 cache blocking, cgroup v2 thread oversubscription, JIT warmup, cold-import isolation, PGO/BOLT |
| 04 | **Web, Database & Distributed Systems** | Core Web Vitals, LoAF (`> 50 ms`) API-safe yielding, FSL/DOM-Spy, PostgreSQL/SQLite covering indexes & MVCC, hedged fan-out p99 |
| 05 | **AI/ML Kernels & Agentic Systems** | `cuda.Event` + `>= 256 MB` L2 cache flush, ORT `IoBinding`, KV-cache serving, prefix-cache invariance, `>= 90s` compute externalization, `150K` context reset |
| 06 | **Video Encoding & Real-Time Audio DSP** | Allocation/lock-free RT audio callbacks, x86 SSE & ARM64 FPCR FTZ/DAZ denormals, Foley collision/tail budgets, BT.709 + `faststart` + 2-pass linear EBU R128 + direct listening |

---

## Bundled Diagnostic Probes (`scripts/`)

All scripts use Python 3.10+ standard library only (optional `numpy` / `pillow` for image crops and numerical benchmarks):

```bash
# 1. Warmup-guarded A/B benchmark & cgroup/checksum verifier
python -B skills/perf-debug-engineering/scripts/bench_guard.py \
  --cmd-before "<baseline_cmd>" --cmd-after "<optimized_cmd>" \
  --warmup-ms 500 --runs 9 --check-cgroup

# 2. Static resource-leak, RT-audio, GPU-bench, Web FSL & SQL N+1 scanner
python -B skills/perf-debug-engineering/scripts/leak_pattern_scan.py <target_path> --json

# 3. 1:1 native pixel crop, Laplacian sharpness & multi-frame temporal sizzle probe
python -B skills/perf-debug-engineering/scripts/visual_quality_probe.py \
  --frames-dir <frames_dir> --crop-size 420 --out-dir <qa_out>

# 4. Run probe unit & regression tests
python -B skills/perf-debug-engineering/scripts/test_probes.py
python -B skills/perf-debug-engineering/scripts/test_audit_regressions.py
python -B tests/test_perf_debug_bench.py
python -B skills/perf-debug-engineering/scripts/test_limits_2026_12.py -v
python -B tests/test_limits_2026_12_bench.py
python -B skills/perf-debug-engineering/scripts/test_cleanroom_limits_r1.py -v
python -B tests/test_cleanroom_limits_r1_bench.py -v
```

`bench_guard.py` runs each command without a shell. On Linux/macOS the string is split with POSIX `shlex` rules. On Windows the command line goes to the program unchanged (only the first token is resolved through PATH, so `npm`/`npx` `.cmd` shims run; cmd.exe then interprets `%VAR%`, `&` and `^` in their arguments), except that a command with single quotes whose double quotes (if any) all sit inside the single-quoted spans, such as `python -c 'print(1)'` or `python -c 'print("x")'`, is split with POSIX quoting (backslashes kept as written) so it runs as in a POSIX shell; a double quote outside single quotes keeps the line unchanged. A leading `python`/`python3` is the running interpreter. On Windows `--timeout` kills the whole process tree, so it also bounds shims that start child processes. On Linux/macOS each command starts in its own session and process group, and a timeout (or an exception while waiting) sends SIGKILL to the whole process group before the leader is reaped, so a shell's background child does not keep running. Because the command has its own session, a terminal Ctrl-C or a supervisor that signals bench_guard's group (GNU `timeout`, a CI cancel) reaches only bench_guard; so while a command runs, bench_guard catches SIGINT, SIGTERM and SIGHUP (unless they are ignored, and only in the main thread): the handler sends SIGKILL to the command's group at once, before anything can reap the leader (`Popen.communicate()` would reap an exited leader on Ctrl-C, and the group kill would then be skipped), then bench_guard reaps, closes the pipes, restores the previous handlers and ends as the signal would have ended it (KeyboardInterrupt for SIGINT, the signal's own exit status for SIGTERM/SIGHUP). Limits: SIGKILL to bench_guard cannot be caught, so the command's group survives it; a descendant that calls `setsid`/`setpgid` leaves the group and survives (when it holds an output pipe, the wait is cut after 5 s and the failure says so); processes that a successful run leaves behind are not killed; a command that needs a controlling terminal fails; on Windows Ctrl-C does not run `taskkill`.

`leak_pattern_scan.py` GPU-BENCH-01 (CPU timer around CUDA work without a sync): a `.synchronize()` call counts as a CUDA sync unless the same file proves its receiver is not CUDA: `torch.mps`/`torch.xpu` (they wait for another device), an instance of a class defined in the file (one with a decorator, a metaclass, `__getattr__`/`__getattribute__` or a class-body `synchronize = ...` counts as unknown, since it can forward to a CUDA stream), an object made by `threading`, `asyncio`, `multiprocessing`, `queue` or `concurrent.futures`, or a `.synchronize` replaced by a lambda or local function in the same function (or, for `self`, the same class). A receiver whose type the file does not show (a parameter, a `self` attribute, the result of an unknown call) still counts as a sync, so such a timing can be missed. The JS/TS comment blanking reads a `/` after `)` as division, but keeps a regex such as `if (x) /[/*]/.test(s)` as text when its `/*` would otherwise open a comment running past the line; SQL-NPLUS1-01 also counts `fetchone`/`fetchmany`/`fetchall` handed a module-level SQL constant.

Known limits of these static scans and of the process control (open after the limits-2026-12 clean-room round 1):

- `bench_guard.py`: SIGKILL to bench_guard itself orphans the command's group (it cannot be caught); a descendant that calls `setsid`/`setpgid` survives; processes left by a successful run are not killed; on Windows Ctrl-C or an exception while waiting does not run `taskkill`; a stop signal that lands after `waitpid()` reaped the leader but before `Popen` stored its exit status could, in theory, send `killpg` to a reused group ID when no member of the group is left.
- `leak_pattern_scan.py`: the type of an unknown `.synchronize()` receiver cannot be known statically, so it still clears GPU-BENCH-01 (possible false negative); the stdlib cases of the non-CUDA rule are defensive (no stdlib object has `.synchronize()`, so working code never hits them). The JS tokenizer is a heuristic: a `/` after `)` is still read as division unless a following `/*` on the same line would otherwise open a comment that runs past the line.
- `perf-debug-bench/grade_suite.py`: see `perf-debug-bench/README.md` section 4 (routes the oracle-tamper scan does not see; the grader kills only the direct child on POSIX). The grader is not a sandbox.

---

## Reproducing the 6-Domain A/B Benchmark (`perf-debug-bench`)

All 6 fixtures in `perf-debug-bench/` ship in their **clean broken baseline** state so anyone can reproduce A/B trials immediately after cloning:

```bash
# 1. Confirm clean baseline fails cleanly across all 6 domains (0/6 tasks, 3/28 checks)
python -B perf-debug-bench/grade_suite.py --all

# 2. Run Arm A (Without Skill) in a fresh isolated session using perf-debug-bench/PROMPTS.md
python -B perf-debug-bench/grade_suite.py --task t4

# 3. Reset the fixture to its exact golden baseline
python -B perf-debug-bench/reset_suite.py --task t4

# 4. Run Arm B (With perf-debug-engineering) in another fresh isolated session
python -B perf-debug-bench/grade_suite.py --task t4

# 5. Restore all 6 fixtures back to clean baseline when done
python -B perf-debug-bench/reset_suite.py --all
```

### Empirical Validation Summary
- **Blind Routing Accuracy:** `24/24 (100%)` across Balanced and Frontier capability tiers with zero collision against existing skills.
- **Full 6-Domain Skill Validation (`Arm B`):** **`6/6 tasks (28/28 checks) PASS`** across `T1`–`T6` (including `T3` 64.9× Top-K / 23.4× log-parser in-process speedups, `T4` 2 batched layout passes / 5 bounded listeners across 10× re-renders / 548× SQL speedup / p99 `845.8 ms → 40.1 ms` at `+2.05%` extra load, and `T6` lock-free `alignas(64)` atomic + x86/ARM64 FTZ/DAZ).
- **Stage 5 Clean-Room Audit Verification:** An independent read-only Frontier audit on `T4` autonomously executed bundled probes plus custom adversarial probes (Node DOM-Spy, 50× re-render leak test, SQL 0-order/refunded edge oracle, multi-seed fan-out causality check) and exposed an overly rigid static grader check—leading directly to replacing it with a real runtime Node DOM-Spy gate.
- **Honest Benchmark Note:** On small (~30–90 line per file) synthetic fixtures (`T1`, `T2`, `T5`, `T6`), modern models can also pass raw checklists without the skill. The clearest skill lift appears in **quantitative engineering guardrails beyond the checklist** (`>= 256 MB` GPU L2 flush, `>= 90s` compute externalization, hardware FTZ/DAZ, API-safe yielding thresholds, cold-import isolation) and **Stage 5 adversarial runtime verification**.

---

## Contributors & Role Division

This project was built through structured human–AI collaboration with explicit separation of ownership:

| Contributor | Role & Responsibilities |
| :--- | :--- |
| <img src="https://avatars.githubusercontent.com/u/350819703?v=4&s=24" width="20" height="20" valign="middle" /> **[@hobby-programmer-5000](https://github.com/hobby-programmer-5000)** | Project architect & maintainer — defined domain scope, standalone/model-agnostic architecture, zero-PII standards, and A/B stress-test protocol; executed all cross-session isolated Arm A / Arm B / Clean-Room evaluations; reviewed empirical defects, approved probe/grader fixes, and owns final sign-off and publication. |
| <img src="https://avatars.githubusercontent.com/in/956858?v=4&s=24" width="20" height="20" valign="middle" /> **Antigravity (Google Gemini)** | Research & implementation partner — synthesized primary engineering literature across all 6 domains; authored `SKILL.md` with its 5-stage measure-first protocol, the 6 domain reference packs (systematic debugging, graphics/3D/GPU, systems/CPU/native, web/DB/distributed, AI/ML/agentic, video/audio/DSP), zero-dependency Python probes (`bench_guard.py`: warmup, median/p95/IQR, bootstrap 95% CI and output checksum parity; `leak_pattern_scan.py`: static resource-leak and performance anti-pattern scan; `visual_quality_probe.py`: pixel crops, edge sharpness and temporal shimmer) with `test_probes.py`, and `perf-debug-bench` (six seeded tasks `t1`–`t6` with `_golden_baseline` copies, `grade_suite.py`, `reset_suite.py` and `PROMPTS.md`); v1.1: `references/literature_frontiers_2026.md` (59 full-text `cs.SE`/`cs.LG`/`cs.DC` arXiv papers) and guardrail 11 (lock baseline precision such as TF32 vs FP32, require strict functional equivalence, no edits to already-optimal code), shell-free `bench_guard.py` with full SHA-256 parity and a relative-IQR gate, AST-based `leak_pattern_scan.py` (Python leaks, TF32 precision, N+1, WebGL, forced synchronous layout, real-time audio), vectorized `visual_quality_probe.py` and more probe tests; debugged probe/grader edge cases discovered during user-run A/B trials; co-authored the README badges and attribution (`gemini-code-assist[bot]`). |
| <img src="https://avatars.githubusercontent.com/u/81847?v=4&s=24" width="20" height="20" valign="middle" /> **Claude ([@claude](https://github.com/claude), Anthropic, via Claude Code)** | CI & benchmark-tooling partner — added the `.claude/skills` project copy and the cross-platform GitHub Actions workflow (Ubuntu/Windows/macOS × Python 3.10/3.12: copy sync, `perf-debug-bench` fixtures against `_golden_baseline`, probe unit tests, `--fail-on-high` probe scan); extended `bench_guard.py` with `--interleave` (A,B / B,A rounds) and `--min-speedup-ci` (paired bootstrap 95% CI of the speedup), with tests. These came from the A/B runs of the loop-engineering 2026-12 experiments; the project owner decided what to change and when to commit, push and merge. |

---

## License

Released under the [MIT License](./LICENSE).
