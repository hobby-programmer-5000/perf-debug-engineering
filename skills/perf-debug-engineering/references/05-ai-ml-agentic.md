# Domain Pack 05: AI/ML GPU Kernels, Inference Serving & Agentic Harness Optimization

Load this pack when debugging or optimizing CUDA/Triton/PyTorch/ONNX Runtime workloads, LLM inference/training throughput, quantization, KV-cache memory, or agentic coding/verification workflows.

---

## 1. AI/ML GPU Compute & Kernel Optimization

### 1.1 Rigorous GPU Micro-Benchmarking Rules
1. **Flush GPU L2 Cache Before Every Iteration:** Modern GPUs have massive L2 caches (e.g., 72 MB on the RTX 4090, 96 MB on full AD102). Overwrite a `>= 256 MB` dummy GPU buffer before each timed iteration on memory-bound kernels so L2 residency does not distort throughput.
2. **Use Device-Side Stream Timers:** Measure GPU kernels with `torch.cuda.Event(enable_timing=True)` (or CUDA/Vulkan/WebGPU device timestamps) + proper synchronization—never raw CPU wall clocks alone.
3. **Lock Precision & Tensor-Core Flags Explicitly:** On Ampere/Ada/Hopper+ GPUs, explicitly set `allow_tf32 = False` for strict FP32 parity baselines and `allow_tf32 = True` + BF16/FP8 + `scaled_dot_product_attention` for full-power tracks.
4. **Verify Installed Binary APIs by Reflection:** Do not assume features like `autocast`, `GradScaler`, or SDPA exist in a specific binding version from web snippets—inspect the installed package/assembly directly (`dir()`, reflection, or smoke test).

### 1.2 IO-Aware SRAM Tiling, Fusion & Dispatch Elimination
- **FlashAttention-2 / FlashAttention-3:** Keep attention tiles inside on-chip SRAM to avoid $O(N^2)$ HBM materialization. On Hopper GPUs, FlashAttention-3 uses async TMA + WGMMA + warp-specialization + FP8 Hadamard incoherent processing (`1.5x–2.0x` over FA2; up to `740 TFLOPs/s` FP16 / close to `1.2 PFLOPs/s` FP8).
- **Custom GPU Kernels & Shared Memory:** For stencil/convolution kernels (e.g., 5x5 Conv2D), stage halo tiles (e.g., `20x20` tile for a `16x16` thread block) in on-chip `SharedMemory` with barrier sync—cuts global memory reads ~16x (`13x+` measured speedup). Enable compiler `-O2` and `FastMath` where numerical error bounds permit; never hand-roll dense GEMM when vendor cuBLAS/cuDNN exists.
- **Kernel Fusion (`torch.compile` / TorchInductor / Triton):** Eliminates intermediate HBM round-trips between elementwise/reduction ops.
- **CUDA Graphs (`mode="reduce-overhead"`):** Eager frameworks incur `~5–20 us` CPU launch overhead per tiny op. Capturing static decode/step graphs into a CUDA Graph replays thousands of ops in a single CPU launch (`2x–6x` speedup on launch-bound loops; watch dynamic shape re-capture overhead).

### 1.3 Zero-Copy Inference Serving, Quantization & KV-Cache
- **ONNX Runtime Zero-Copy `IoBinding`:** Default `session.run()` copies inputs CPU->GPU and outputs GPU->CPU every call, inflating small-batch latency by `1.5x–2x`. Always benchmark GPU-resident `IoBinding` separately from end-to-end CPU pre/post-processing serving (`ArrayPool`/pinned memory + parallel CPU pipeline).
- **Quantization Regime Selection:**
  - Low-batch **decode** is HBM-bandwidth bound -> weight-only **W4A16 (AWQ / GPTQ)** (`~4x` weight reduction; AWQ protects ~1% salient channels).
  - **Prefill / large-batch** is compute bound -> **W8A8 FP8** (native Ada/Hopper/Blackwell Tensor Cores: `2x` memory cut, `1.4x–1.6x` speedup) or **SmoothQuant INT8** (migrates activation outliers (~100x larger than typical values) into weights, up to `1.56x`).
- **LLM Serving Engine Stack:**
  - **Continuous (Iteration-Level) Batching (Orca):** Rebuilds batch every decode step (`36.9x` throughput vs NVIDIA FasterTransformer at equal latency, GPT-3 175B).
  - **PagedAttention (vLLM):** Non-contiguous virtual-memory KV blocks cut KV waste from `~60–80%` (`2x–4x` throughput).
  - **RadixAttention (SGLang):** LRU prefix tree reuses KV blocks across shared system prompts, RAG docs, and multi-turn agent turns (`up to 6.4x` throughput).
  - **Speculative Decoding:** Draft model proposes tokens verified in one parallel target forward pass (lossless `2x–3x` decode speedup).
- **Resumable Long-Running Training/Eval (QLoRA / RLVR):** Stage multi-seed evaluations with disk-cached checkpoints (e.g., saving every N samples) so interruptions resume cleanly with zero recompute.

---

## 2. Agentic Coding, Context & Cost-Reliability Optimization

### 2.1 Structured Fault Localization Over Unguided Loops
- Across coding benchmarks (SWE-bench / Defects4J), structured interfaces and deterministic localization beat raw-shell trial-and-error in both resolve rate and cost:
  1. **Structured ACI (Agent-Computer Interface):** Scoped file viewing, symbol/AST search, and linter-guarded edits instead of raw shell dumps.
  2. **Hierarchical / Spectrum-Based Fault Localization:** Narrow repository -> file -> class/function -> failing line before drafting any patch.
  3. **Finite-State Machine (FSM) Debugging Loop:** Enforce explicit transitions (`Diagnose -> Gather Context -> Patch -> Run Verifier -> Decide`) with bounded retries.

### 2.2 Context Rot, Prefix Cache TTL & Fresh-Context Reset
- **Context Rot & RULER:** Effective model accuracy degrades continuously as input tokens grow—far below nominal 1M+ window limits.
- **Prefix Cache Preservation Rules:**
  - Place static content (system instructions, tool schemas, locked contracts) at the **exact prefix**; append volatile logs/turns strictly at the tail.
  - Never mutate the `tools` array mid-loop (e.g., dropping tools to switch to `response_format` busts implicit prefix cache by ~22%). Keep structured output submission inside the same tool list from Turn 0.
  - **Canary Warm-Up:** Before fanning out parallel workers sharing a large prefix, finish Turn 0 of **1 canary worker** so subsequent workers hit warm prefix cache (`~75%+` hit rate vs cold burst misses).
  - **Protect the Prefix-Cache TTL (5 min default on Anthropic):** Never execute `90s+` builds, renders, or heavy test suites inside an active multi-turn LLM session; run heavy compute in an external non-LLM runner and pass back compact summaries.
- **Fresh-Context Reset Guard (`> 150K–200K` Tokens):** When a multi-iteration debug session bloats past `~150K` tokens and starts oscillating (fixing bug B breaks bug A), reset the session history and have a fresh context read live files + compact checkpoint artifacts directly from disk (`10x–15x` input reduction).
- **Progressive Disclosure for Skills/Tools:** Keep always-on metadata compact (`< 350` chars/skill) and load full instructions, references, and scripts only on demand.

### 2.3 Multi-Agent Collaboration Tax & Clean-Room Verification
- **Coupling-Aware Routing (Avoid MAST Failures):**
  - Multi-agent orchestration excels at **parallelizable breadth-first search/research** and **decoupled independent slices** (batch 3–6 slices/worker for cache lift + dual-query checksums), where it can significantly outperform single agents.
  - However, multi-agent runs multiply token usage (agents use `~4x` the tokens of chat and multi-agent systems `~15x`, per Anthropic) and suffer **14 documented MAST failure modes** (misalignment, hallucination propagation, premature termination). Splitting builders across separate sessions on **tightly-coupled shared-state codebases** incurs `~40–65%` collaboration tax and lowers pass rates—keep tightly-coupled edits in a single builder session.
- **Defeat Intrinsic Self-Correction Failure:** LLMs reviewing their own reasoning without external ground truth frequently flip right answers to wrong ones. Always pair edits with:
  1. **External Deterministic Verifiers (RLVR / Executable Probes):** Unit/E2E tests, compilers, profilers, checksums, tamper probes.
  2. **Clean-Room Independent Verification (Frontier Reasoning Tier):** Fresh, read-only session receiving ONLY the spec, current code, and empirical probe outputs—zero builder chat history—with **visual/QA parity** (on revision turns, give the builder every diagnostic artifact the verifier saw so it never fixes defects blind).
