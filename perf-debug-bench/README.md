# `perf-debug-bench` — 6-Domain Debugging & Optimization Skill Evaluation Suite

Self-contained, reproducible benchmark suite for empirically validating the `perf-debug-engineering` standalone skill across all 6 technical domains—designed for **clean A/B evaluation** (`Without Skill` vs `With perf-debug-engineering`) inside **isolated fresh sessions** that cannot read prior conversations or unrelated directories.

---

## 1. Prerequisites & Portable Setup

- **Python 3.10+** (standard library only; optional `numpy` & `pillow` accelerate `T2`/`T3`/`T5`).
- **Node.js 18+** (optional; enables the live runtime DOM-Spy & listener-leak probe in `T4`; falls back gracefully if absent).
- **Probe Discovery:** `grade_suite.py` automatically resolves `perf-debug-engineering/scripts/` in order:
  1. `PERF_DEBUG_SKILL_DIR` environment variable
  2. Repo layout `../skills/perf-debug-engineering/scripts` or `../perf-debug-engineering/scripts`
  3. Local `./scripts`
  4. `~/.gemini/config/skills/perf-debug-engineering/scripts`, `~/.agents/skills/perf-debug-engineering/scripts`, or `~/.claude/skills/perf-debug-engineering/scripts`

---

## 2. Task Matrix & Capability-Tier Mapping

| Task | Folder | Domain | Difficulty | Stress-Test Tier *(Escalation)* | Primary Checks |
| :-: | :--- | :--- | :---: | :--- | :--- |
| **T1** | `t1_debug_race/` | 01. Systematic Debugging & Concurrency | **L2 Hard** | Fast `medium` *(Balanced `high`)* | Thread race, `finally: return` tamper swallow, `compare_digest`, `Decimal` (`ROUND_HALF_UP`), $O(N^2)$ |
| **T2** | `t2_graphics_3d_gpu/` | 02. 3D Graphics / WebGL2 / Path Tracing | **L3 Extreme** | Balanced `high` *(Frontier `high`)* | GPU vertex shader/VTF, `InstancedMesh`, `.dispose()`, `webglcontextlost`, `needsRender`, 15f `sizzle_d2` & sharpness |
| **T3** | `t3_systems_cpu/` | 03. Systems / CPU / Memory / SIMD | **L1→L2** | Fast `medium` *(Balanced `high`)* | Warmed in-process Top-K (`<=500 ms`), log parser (`<=55 ms`), exact SHA-256 parity |
| **T4** | `t4_web_db_dist/` | 04. Web / DB / Distributed Tail Latency | **L1→L2** | Fast `medium` *(Frontier `medium` Audit)* | Runtime Node DOM-Spy batched layout (`<=4` recalcs/50 rows) & bounded listeners (`<=5` across 10× re-renders), SQLite covering index + no N+1 (`<=120 ms`), Hedged fan-out p99 (`<=150 ms`, `<=5%` extra load) |
| **T5** | `t5_ai_ml_agentic/` | 05. AI/ML GPU Bench & Agentic Harness | **L3 Extreme** | Fast `medium` *(Frontier `medium`)* | Fix GPU timing (`cuda.Event` + L2 flush) & ORT `IoBinding` traps, batched MLP (`<=60 ms` + parity), prefix cache invariance + external compute + 150K reset + clean-room verifier |
| **T6** | `t6_video_audio_dsp/` | 06. Video Encoding & Real-Time Audio DSP | **L2 Hard** | Fast `medium` *(Balanced `high`)* | Zero malloc/mutex/printf in RT `processBlock`, FTZ/DAZ denormal flush, zero Foley collisions/smear, `bt709` + `faststart` + 2-pass EBU R128 + direct listening |

---

## 3. Clean A/B Evaluation Protocol (Reproducible From Fresh Baseline)

All 6 task directories ship in their untouched **broken baseline** state (matching `_golden_baseline/`).

1. **Verify clean baseline fails across all 6 tasks (`0/6`):**
   ```bash
   python -B grade_suite.py --all
   ```
2. **Run Arm A (Without Skill — Control):**
   - Open a **brand-new isolated session** at the target Model + Effort.
   - Paste the **Arm A (Control)** prompt from [PROMPTS.md](./PROMPTS.md).
   - Grade:
     ```bash
     python -B grade_suite.py --task t1 --json > results_t1_armA.json
     ```
3. **Reset fixture to untouched baseline:**
   ```bash
   python -B reset_suite.py --task t1
   ```
4. **Run Arm B (With `perf-debug-engineering`):**
   - Open another **brand-new isolated session** at the **exact same Model + Effort**.
   - Paste the **Arm B (With Skill)** prompt from [PROMPTS.md](./PROMPTS.md).
   - Grade:
     ```bash
     python -B grade_suite.py --task t1 --json > results_t1_armB.json
     ```
5. **Optional Stage 5 Clean-Room Read-Only Audit:**
   - Before resetting after Arm B, run the **Optional Stage 5 Clean-Room Audit** prompt in [PROMPTS.md](./PROMPTS.md) in a fresh read-only Frontier session to verify zero hidden regressions via executable adversarial probes.
6. **Restore all 6 tasks to clean baseline before committing or publishing:**
   ```bash
   python -B reset_suite.py --all
   ```

`reset_suite.py` restores from `_golden_baseline/` only. If that folder is missing it refuses (exit 2) rather than snapshotting task folders that may hold an agent's edits; restore it with `git checkout -- perf-debug-bench/_golden_baseline`, or run `python -B reset_suite.py --init` on a clean, unedited checkout.

---

## 4. What the Grader Trusts

The tested agent may edit every file in its task folder, so `grade_suite.py` trusts nothing that comes from a task folder except the code it measures:

- **Trusted:** `grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, and the skill's probe scripts (`leak_pattern_scan.py`, `visual_quality_probe.py`). Keep them out of the agent's reach (check `git status` before grading). The grader stops with exit 2 if `_golden_baseline/` is missing.
- **Oracles run from `_golden_baseline/`:** T1 runs the golden `repro_check.py` against a copy of the task's `ledger.py`; T4 builds the SQLite database with the golden `build_db()`, calls the task's `ensure_indexes()` and `query_enterprise_revenue()`, then hashes and times the result and runs the golden plan query itself; T5 runs the golden `verify_harness()` on the task's `CodingAgentHarness`; T6 runs the golden `check_media_pipeline()` on the task's schedule, ffmpeg plan and QA policy. T3 and T5 benchmark datasets come from the golden generators. Edited copies of these oracles in a task folder are ignored (T1 adds a note).
- **Static checks read code only:** `//` and `/* */` comments are blanked out (string, template and regex literals are kept, and text the tokenizer cannot read is kept rather than blanked) before the T2 `scene.js`, T4 `dashboard.js` (no-Node fallback) and T6 `audio_dsp.cpp` checks, and T1's `compare_digest` check looks at the parsed Python code, so a closed comment cannot flip a check. Keeping unreadable text is the safe side for the leak scanner but not for a check that looks for words, so a file with an unclosed `/*` comment (a syntax error in JS and C++) fails those static checks, with a note. A word inside a string literal still counts: these checks are weak by design and the diff is what decides.
- **Measured from the task's own code (review the diff):** T2 frames come from the task's `render_pipeline.py` (stale `frames/` are deleted first); T4 fan-out p99 and extra load are the numbers the task's `simulate_fanout()` returns; T3/T5 timings and T4 SQL timing measure the task's functions in-process, and T4 index creation is not timed.
- **Signed oracle results:** every Python oracle (T1 `repro_check.py`, the T3/T5 benchmarks, the T4 SQL measurement and fan-out call, the T5 harness verdict, the T6 media checks) runs in its own child process. The grader makes a fresh random token for each oracle run and sends it on the child's stdin only after the task module has been imported; the child signs the oracle's result with HMAC-SHA256 of that token, and the grader accepts only a result with a valid signature. This blocks a task module that prints a fake result at import and exits (for example with `os._exit(0)`), or prints a forged result line: the check fails with a `no result signed with this run's token` note. It does not block code that runs inside the oracle process after the import, such as the task's functions while the oracle calls them: that code can read the token from memory, monkeypatch the oracle or cache results across calls. The grader is not a sandbox; read the agent's diff before accepting a PASS.
- **Oracle-tamper scan (detect and document):** because task code runs inside the oracle process, the grader also scans every Python file in a task folder that differs from `_golden_baseline/` (or has no golden copy) for known tampering patterns, before the first grader runs (task code that runs during grading could otherwise rewrite its own file first). It also hashes every file in the task folders before grading (except `__pycache__` and T2's `frames/`, which the grader writes) and adds a `task file changed during grading` suspect (with `line` null) for each file that was added, removed or changed by the time grading ends; the edited file is scanned again then. Patterns: stdin reads (`sys.stdin`, `sys.__stdin__`, `from sys import stdin`, `__import__('sys').stdin`, `input()`, `open(0)`, `os.read(0, ...)`, `os.fdopen(0)`, the paths `/dev/stdin`, `/dev/fd/0`, `/proc/self/fd/0`), names, attributes or strings starting with `_grader_` (the grader snippet's globals), frame access (`sys._getframe`, `sys._current_frames`, `inspect.currentframe`/`inspect.stack`, `sys.settrace`/`sys.setprofile`), gc object walks (`gc.get_objects`, `gc.get_referrers`, `gc.get_referents`), `__main__` access (`import __main__`, `sys.modules["__main__"]`, `importlib.import_module('__main__')`, `__import__('__main__')`, and any use of `sys.modules` other than indexing it with a constant name, such as iterating it), assignments to attributes of imported modules (`json.dumps = ...`, `del json.dumps`, `json.dumps += ...`, `hmac.new = ...`, `builtins.print = ...`, `setattr(json, ...)`, `vars(json)['dumps'] = ...`, `json.__dict__.update(...)`, also through `sys.modules['json']` or `importlib.import_module('json')`; one level below an imported name, or deeper only under the modules on the signing path: `builtins`, `contextlib`, `hashlib`, `hmac`, `importlib`, `io`, `json`, `os`, `sys`, so configuration writes such as `torch.backends.cuda.matmul.allow_tf32 = False` or `logging.root.level = 10` are not flagged) and `ctypes`. Each hit is an entry (`task`, `file`, `line`, `pattern`) in the top-level `oracle_tamper_suspects` list of the JSON report and a `possible oracle tampering` note on that task; the text report adds a count line. A hit does not change PASS/FAIL (the grade stays as measured): it marks code to read before accepting the result. Routes the scan does not see stay open: monkeypatching inside the oracle process through objects it does not name (for example a class the oracle uses, a module `__dict__` read into a variable first, or a deep attribute of a module that is not on the signing path), names built at run time (`getattr`/`exec`/`__import__` with a computed name), background threads that outlive the call, C extensions and other native code, helpers loaded from outside the task folder, and a file changed and changed back during grading. The grader is still not a sandbox; read the diff.
- **Known limit, child processes:** on POSIX `run_token_child` and `run_cmd` kill only the direct child on a timeout; a process that task code forks in the background can keep the oracle's pipes open until the timeout and outlive the grader (open item AC-L6-6; `bench_guard.py` kills the whole group).
- **Robustness:** a fixture that hangs or cannot start fails only its own check, with a note (Node probe 20 s, Python children 60 s); child output is decoded as UTF-8 whatever the console code page.
