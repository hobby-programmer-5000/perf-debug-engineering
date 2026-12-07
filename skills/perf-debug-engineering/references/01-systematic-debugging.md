# Domain Pack 01: Systematic Debugging, Root-Cause Engineering & Memory Safety

Load this pack when diagnosing crashes, flaky failures, concurrency races, regressions, numerical drift, memory corruption, or hard-to-reproduce defects across any language or stack.

---

## 1. Core Triage & Scientific Method

### 1.1 The USE Method (Resource-Level Triage)
Before guessing why a system is slow or failing, inspect **every** hardware and software resource (CPU cores, RAM/swap, GPU SMs/VRAM, storage I/O, network NICs, thread/connection pools, queues) across three dimensions:
- **Utilization:** Percentage of time the resource is busy or capacity currently consumed.
- **Saturation:** Queued work the resource cannot immediately service (run-queue length, swap-in rate, lock wait queues, GPU command-queue backlog). High saturation causes non-linear latency cliffs even before utilization hits 100%.
- **Errors:** Hardware/driver/OS/protocol error counters (ECC memory errors, WebGL `gl.getError()` / `0x0502`, TCP retransmits, OOM kills, GPU resets).

### 1.2 Agans' 9 Indispensable Debugging Rules
1. **Understand the System:** Read the actual code, specs, and logs; do not reason from assumptions or summaries.
2. **Make It Fail:** Build a fast, deterministic reproducer first. Never patch a bug you cannot trigger.
3. **Quit Thinking and Look:** Instrument and inspect live state (debugger, profiler, packet capture, raw buffers) instead of theorizing.
4. **Divide and Conquer:** Binary-search the failing data, call stack, pipeline stage, or commit range.
5. **Change One Thing at a Time:** Isolate variables; multi-variable edits hide both root causes and side-effect regressions.
6. **Keep an Audit Trail:** Record exact inputs, versions, hypotheses, commands, and observations.
7. **Check the Plug:** Verify environment basics first (installed binary version, env vars, working directory, stale build cache, stale frame files, wrong config file).
8. **Get a Fresh View:** When stuck or oscillating, explain the minimal facts in a fresh context without carrying forward biased assumptions.
9. **If You Didn't Fix It, It Ain't Fixed:** Re-run the exact reproducer after the fix AND confirm reverting the fix re-triggers the failure.

---

## 2. Automated Isolation & Bug-Finding Techniques

### 2.1 Minimal Reproducible Example (MRE) & Delta Debugging (`ddmin`)
- Apply Andreas Zeller's **Delta Debugging (`ddmin`)** algorithm whenever a failure only manifests on large inputs (HTML/JSON documents, 3D scenes, SQL dumps, event traces, compiler inputs):
  1. Partition the failing input into `n` chunks (start `n = 2`).
  2. Test each chunk alone and each complement (input minus chunk).
  3. If a smaller subset still triggers the exact same failure signature, replace the input with that subset and repeat until **1-minimal** (removing any single element makes the failure vanish).
- Pair `ddmin` with fixed seeds, pinned locale/timezone, and isolated temporary directories so the MRE is 100% deterministic.

### 2.2 Automated Regression Bisection (`git bisect`)
- Write a self-contained reproducer script returning exit code `0` (good), `1` (bad), or `125` (unbuildable/skip).
- Run:
  ```bash
  git bisect start
  git bisect bad HEAD
  git bisect good <known_good_commit>
  git bisect run <repro_script>
  ```
- Isolates the exact culprit commit in $O(\log N)$ runs (e.g., 1,024 commits in <= 10 tests).

### 2.3 Differential Testing & Cross-Implementation Oracles
- When optimizing or rewriting an algorithm (e.g., naive reference vs SIMD/GPU/cache-blocked implementation, C++ to Rust FFI, SQL rewrite), feed identical randomized and edge-case inputs to **both** implementations.
- Assert output parity:
  - Exact integer/string/structural equality or SHA-256 hash match (for SQL/data pipelines and serializers).
  - Bounded numerical error (`< 1e-6` absolute/relative for FP32 physics/math, adjusted explicitly for FP16/BF16/FastMath).
- Any divergence is an instant bug oracle without needing hand-labeled expected outputs.

### 2.4 Coverage-Guided Fuzzing & Deterministic Record-and-Replay
- **LLVM `libFuzzer` / `AFL++`:** Write a target harness `LLVMFuzzerTestOneInput(data, size)` for parsers, decoders, binary loaders, serializers, and geometry/mesh processors. Pair with ASan/UBSan to catch edge crashes, integer overflows, and OOB reads automatically.
- **Deterministic Replay (`rr` on Linux):** For Heisenbugs (rare data races, timing-dependent crashes), record once with `rr record` (`< 2x` slowdown on low-parallelism workloads) and replay deterministically with reverse-execution (`reverse-continue`, `reverse-stepi`, hardware watchpoints on corrupted memory addresses).

---

## 3. Sanitizers & Low-Overhead Profiling Matrix

| Tool | Bug Class / Signal | Typical CPU Overhead | Typical Memory / ABI Impact | When to Enable |
| :--- | :--- | :--- | :--- | :--- |
| **ASan** (`-fsanitize=address`) | Heap/stack/global OOB, use-after-free, double-free | `~2x` (`+73%` avg in ATC '12) | `~3.4x` (shadow memory + redzones) | Default CI / fuzzing / native C/C++/Rust FFI debug |
| **TSan** (`-fsanitize=thread`) | Multi-threaded data races, lock-order inversions | `5x–15x` | `5x–10x` shadow words | Concurrent engines, worker pools, lock-free queues |
| **MSan** (`-fsanitize=memory`) | Reads of uninitialized memory | `~3x` (`+1.5–2x` w/ origin tracking) | High (requires instrumented deps) | Subtle non-deterministic math/branch bugs |
| **HWASan** (`-fsanitize=hwaddress`) | 64-bit hardware memory tagging (ARM TBI/MTE) | Lower than ASan | Dramatically lower (no heavy redzones) | Long-running / memory-tight ARM64 testing |
| **UBSan** (`-fsanitize=undefined`) | Signed overflow, null deref, shift/alignment UB | Low (local checks) | Zero address-space / ABI impact | Always on during debug & test builds |
| **Flame Graphs** (`perf`, eBPF, V8 CDP) | Sampled CPU stack hotspots (width = time share) | Very low (`~1–3%` sampling) | Minimal | First step before any CPU optimization |
| **Tracy Profiler** | Nanosecond frame/zone + sampling hybrid trace | `~50 ns` per manual zone macro | Low streaming telemetry | Real-time games, 3D engines, DSP, high-FPS loops |

---

## 4. Executable Adversarial & Regression Probes (Anti-False-Pass)

Static code reading misses subtle runtime bugs (method-binding `TypeError`s, tampered audit/hash chains, uncleaned resources, silent SQL rewrites, ABI mismatches). Always pair code fixes with executable probes:
1. **Boundary & Adversarial Inputs:** Empty inputs, `0`, `-0.0`, `NaN`/`Inf`, max-int, non-ASCII/RTL/combining Unicode, trailing extra keys in signed schemas, truncated binary buffers.
2. **State-Transition & Idempotency Probes:** Repeated mode switches, `Clear → Undo → Redo` cycles, `pause → resume`, `disconnect → reconnect`, `contextlost → contextrestored`.
3. **Invariant Checkers:** Verify structural invariants after stress loops (e.g., energy conservation drift `< threshold`, `allocated - disposed == 0`, strict constant-time comparison `hmac.compare_digest` on security tokens).
4. **Native Build / Toolchain Diagnostics:** When debugging native C/C++/Rust/Electron/ABI build errors (e.g., MSVC Spectre CRT `MSB8040`, linker symbol visibility, ABI mismatch), verify the exact compiler/SDK version and flags in the build environment before patching, and preserve hardening flags (`/guard:cf`, `/sdl`, `/DYNAMICBASE`, stack protectors) whenever loosening a conflicting option.

---

## 5. Escalation & Stop Rules

- **Audit Trail Discipline:** If 2 consecutive hypotheses fail to move the failure signature, stop editing and add deeper instrumentation (raw buffer dump, sanitizer build, or `rr`/bisect).
- **Iteration Cap:** Halt after **5 autonomous cycles** or **2 identical failures with zero progress**; report the exact minimized reproducer, tested hypotheses, and remaining unknown boundary cleanly.
