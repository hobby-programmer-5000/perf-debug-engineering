# Domain Pack 03: Systems, CPU/Memory Hierarchy, Concurrency, Native & Compiler Optimization

Load this pack when optimizing CPU-bound or memory-bound workloads in C, C++, Rust, C#/.NET, Go, Python (NumPy/Numba/Cython/PyO3), or FFI migrations.

---

## 1. Hardware-Aware Performance Modeling

### 1.1 The Roofline Model (Williams, Waterman, Patterson)
Always classify a kernel before rewriting it:
- **Operational (Arithmetic) Intensity (`OI`):** `FLOPs / Byte` transferred from DRAM.
- **Attainable Performance:** `min(Peak FLOP/s, Peak Memory Bandwidth * OI)`.
- **Ridge Point:** `Peak FLOP/s / Peak Memory Bandwidth`.
  - **Left of Ridge Point (Memory-Bandwidth-Bound):** Adding SIMD or faster math instructions will barely help. Fix data layout and reuse: **L1/L2 cache blocking (tiling)**, Structure of Arrays (**SoA**), smaller data types (`f32`→`f16`/`u16`/`u8`), compression, and eliminating redundant passes over large buffers.
  - **Right of Ridge Point (Compute-Bound):** Optimize instruction-level parallelism (**ILP**), break loop-carried dependency chains, vectorize (**AVX2 / AVX-512 / ARM NEON / SIMD intrinsics / `TensorPrimitives`**), and use FMA/reciprocal approximations where accuracy allows.

### 1.2 Cache Lines (64B), False Sharing & Data-Oriented Design
- Modern x86-64 CPUs maintain cache coherence (MESI/MOESI) in **64-byte cache lines** (128B on Apple Silicon / some ARM servers).
- **False Sharing:** When multiple threads concurrently write to independent variables located inside the same 64B cache line, core-to-core cache invalidation ping-pong serializes parallel execution.
  - **Fix:** Pad/align per-thread accumulators (`alignas(64)` / `#[repr(align(64))]`) or accumulate in local stack variables/registers and reduce once after the loop.
- **Cache Blocking (Loop Tiling):** When matching `Q` queries against a large corpus (e.g., `200K x 768` embeddings = `~600 MB`), scanning the entire corpus once per query wastes DRAM bandwidth by `Q`x. Process corpus chunks that fit in L2 cache (e.g., `256–4,096` vectors) against all `Q` queries together before advancing (empirically yields `8x+` speedups on CPU SIMD).
- **SoA vs AoS:** Store hot fields contiguously in separate arrays (SoA) so SIMD loads pull 100% useful data per cache line instead of striding across cold struct fields.

---

## 2. Memory Allocation, GC Pressure & Language Runtime Tuning

### 2.1 Zero-Allocation Hot Paths
- Allocations inside tight loops destroy throughput via allocator locks, cache pollution, and GC pauses.
- **Managed Runtimes (C#/.NET, Java, Go, JS):**
  - Replace heap-allocating parsing/regex APIs with span-based streaming (`Utf8JsonReader`, `ReadOnlySpan<char>`, `Regex.EnumerateMatches`, `SearchValues<T>`, `Dictionary.GetAlternateLookup<ReadOnlySpan<char>>`).
  - Reuse buffers via `ArrayPool<T>` / `sync.Pool` / pre-allocated typed arrays.
- **Python Native Boundaries:**
  - Crossing the Python↔C/Numba boundary per tiny item (e.g., `ThreadPoolExecutor` calling `@njit(nogil=True)` 4,096 times) is dominated by Python future/dispatch overhead. Move the entire outer loop inside compiled native code (`@njit(parallel=True)` + `prange`, Cython, Rust PyO3, or C++ extension) or use vectorized NumPy/BLAS calls.
  - Watch the GIL: pure-Python multi-threading on CPU work can run slower than single-threaded code due to GIL contention (unless running verified Free-Threaded Python builds with nogil extensions).

### 2.2 Container cgroup v2 Thread Oversubscription Trap
- Inside Docker/Kubernetes/cloud pods, BLAS/OpenMP libraries (OpenBLAS, MKL, libgomp) frequently inspect **host** physical core counts (e.g., 128 cores) rather than the container's **cgroup v2 CPU quota** (e.g., `14 vCPUs`), spawning 128 threads that thrash the scheduler (`3x+` slowdown).
- **Mandatory Check (`scripts/bench_guard.py --check-cgroup`):** Read `/sys/fs/cgroup/cpu.max` (or OS equivalent) and explicitly pin `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS`, and runtime thread pools to the container's effective vCPU quota.

### 2.3 Benchmark Methodology & JIT Warmup Rigor
- **Time-Based Warmup (`>= 500 ms`):** Fixed 1–2 iteration warmups trap tiered JIT compilers (.NET TieredPGO, HotSpot C2, V8 TurboFan) in unoptimized Tier-0 code, causing `5x–10x` false slowdowns.
- **Prevent Dead-Code Elimination (DCE):** Feed dynamic inputs, consume/reduce outputs into a deterministic checksum, and use compiler barriers (`benchmark::DoNotOptimize`, `std::hint::black_box`, `GC.KeepAlive`).
- **Statistical Rigor:** Report median, p95, IQR/MAD, and cold-start vs steady-state separately; never compare un-warmed cold runs against steady-state runs or mix different CPU frequency/power states.
- **Process Cold-Import Isolation:** When benchmarking short-to-medium Python/Node/JVM kernels (`< 200 ms`) via subprocess wrappers, interpreter boot + heavy package imports (e.g., NumPy/PyTorch `~400–900 ms`) + fixture setup can drown out `10x–60x` algorithmic wins. Always measure and report warmed-up **in-process kernel median** separately from full subprocess E2E wall time.

---

## 3. Concurrency, Zero-Copy I/O & Compiler/Binary Optimization

### 3.1 Low-Contention Concurrency & I/O
- **Thread-Local Sharding:** Prefer per-thread data structures + merge over shared mutexes.
- **RCU (Read-Copy-Update):** For read-mostly shared state, RCU eliminates read-side locks, atomic writes, and shared cache-line writes (literally zero read-side overhead on non-preemptible Linux configs).
- **Zero-Copy & Async Ring I/O (`io_uring`):** Use memory-mapped shared Submission/Completion rings (`io_uring`, with `SQPOLL` for zero-syscall submission) and `sendfile`/`splice`/`mmap` (watching TLB shootdowns on frequent munmap) to eliminate syscall and user/kernel copy overhead.
- **Amdahl vs Gustafson:** On fixed-size latency-critical requests, Amdahl's Law governs—aggressively shrink the serial fraction first. On throughput/batch scaling within a fixed time budget, Gustafson's Law governs—partition work cleanly across cores/nodes.

### 3.2 Compiler, Link-Time & Post-Link Optimization Pipeline
1. **Release Flags & Target ISA:** Enable `-O3` / `Release`, check `-march=native` (or explicit AVX2/ARM NEON target tiers) and `-fno-math-errno` / fast-math *only* when numerical tolerances permit.
2. **ThinLTO:** Enables near-full cross-module inlining and dead-code stripping with parallel incremental build scalability.
3. **PGO / AutoFDO:** Feed representative production/benchmark profiles (or PMU samples via AutoFDO) to guide branch layout, inlining, and hot/cold code splitting.
4. **Post-Link Binary Optimization (BOLT):** Rewrites final linked binary layout using hardware branch samples (e.g., Intel LBR), delivering up to `+8%` over profile-guided function reordering + LTO on data-center services (BOLT, [arXiv:1807.06735](https://arxiv.org/abs/1807.06735)), `+20.4%` on GCC/Clang over FDO+LTO, and `+52.1%` over non-FDO/LTO builds.
5. **JIT vs NativeAOT Trade-Off:** Dynamic PGO JIT frequently beats static AOT in peak steady-state CPU throughput (`~9–23%`), whereas AOT wins cold-start latency, RSS memory footprint, and short-lived CLI/serverless bursts. Measure both when both are available.

### 3.3 Safe Refactoring & FFI Migration Gate
- Before migrating hot paths (e.g., Python→C++/Rust/C#, C++→Rust FFI), lock a zero-dependency **Golden Snapshot** test suite (`< 1e-6` or bit-exact tolerance) and verify cross-language checksums on every workload.
