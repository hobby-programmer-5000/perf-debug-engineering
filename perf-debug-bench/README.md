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
