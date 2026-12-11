# Domain Pack 04: Web/Browser Frontend, Database/SQL & Distributed Backend Optimization

Load this pack when debugging or optimizing browser rendering, Core Web Vitals, JS heap leaks, relational/analytical SQL queries, storage engines, or distributed microservice tail latency.

---

## 1. Web & Browser Runtime Optimization

### 1.1 Core Web Vitals Thresholds (p75 Field Targets)
| Metric | Measures | Good (p75) | Needs Improvement | Poor (p75) |
| :--- | :--- | :---: | :---: | :---: |
| **LCP** | Main content load speed | `<= 2,500 ms` | `2.5 s – 4.0 s` | `> 4,000 ms` |
| **INP** | Full-lifecycle interaction responsiveness (replaced FID in Mar 2024; ignores 1 worst per 50 interactions) | `<= 200 ms` | `200 ms – 500 ms` | `> 500 ms` |
| **CLS** | Visual layout stability | `<= 0.10` | `0.10 – 0.25` | `> 0.25` |

### 1.2 Main-Thread Responsiveness, LoAF & Yielding
- **Long Animation Frames (LoAF) API:** Observe `{ type: 'long-animation-frame', buffered: true }` via `PerformanceObserver` to catch rendering delays `> 50 ms` with per-script URL and handler attribution.
- **Yielding Without Queue Starvation:**
  - Avoid naive `setTimeout(fn, 0)` loops for splitting long tasks (continuations drop to queue tail and clamp to `>= 4 ms` once nesting exceeds 5 levels).
  - Use **`scheduler.yield()`** to let pending user input and paint run immediately while keeping continuation priority.
  - Use **`requestIdleCallback(cb, { timeout })`** for non-critical background work (e.g., deferred 3D BVH construction, index warmup); always specify `timeout` for required work.
  - **API-Safe Empirical Yielding Gate:** Measure actual loop duration before refactoring a synchronous public API into an `async`/chunked yielding pipeline. Only split and yield when real workloads exceed the `50 ms` LoAF threshold—do not break synchronous caller contracts for sub-`15 ms` hot paths without empirical blocking evidence.
- **Eliminate Forced Synchronous Layout (Layout Thrashing):**
  - Never interleave DOM/style writes (`el.style.*`, `classList`) with geometric reads (`offsetWidth`, `clientHeight`, `getBoundingClientRect()`, `getComputedStyle()`) inside loops. Batch all reads before writes or schedule writes in `requestAnimationFrame`.
- **Off-Main-Thread Compute:** Move heavy rendering to **`OffscreenCanvas`** inside a Web Worker and accelerate numeric/codec/physics kernels with **WebAssembly SIMD (`v128`, 128-bit)**.

### 1.3 Memory Leaks, Layout QA & Asset Delivery
- **JS Heap Leak Workflow:** Capture Baseline -> Repeat Interaction 10x -> Revert -> Compare Heap Snapshots -> Inspect **Dominator Tree** and filter by `Detached` DOM nodes, unremoved event listeners, retained closures, and unbounded Maps/arrays. *(If `chrome-devtools` / `memory-leak-debugging` / `debug-optimize-lcp` companion skills are installed, you may delegate live DevTools MCP capture to them; otherwise run headless Chrome CDP profiling and `scripts/leak_pattern_scan.py` directly.)*
- **Live Dual-Viewport & Multi-Locale Layout QA:** Always verify interactive web UIs at both standard (`1440x900`) and compact (`1180x760`) viewports across all supported locales (especially verbose locales like ES/DE/RU) asserting `0` console errors, `0` uncaught exceptions, `0` failed HTTP requests, `0` horizontal overflow, and `0` hidden controls or wrapped single-line tabs.
- **Network & Asset Compression:**
  - Prefer **AVIF** (`> 50%` smaller than JPEG) or WebP; never lazy-load the LCP hero image; tag LCP hero with `fetchpriority="high"` and off-screen assets with `fetchpriority="low"`.
  - Enable **HTTP/3 (QUIC)** (removes TCP head-of-line blocking, 0-RTT/1-RTT TLS 1.3) and **Zstandard (`zstd`)** (~`42%` faster compression than Brotli at comparable ratios).
  - Verify tree-shaking + route code-splitting, but profile first—offline single-file IIFE bundles are often `< 5%` of total boot time compared to heavy initialization logic.

---

## 2. Database & Analytical Query Optimization

### 2.1 Always Inspect `EXPLAIN (ANALYZE, BUFFERS)`
- Compare **estimated rows vs actual rows** (large divergence reveals stale `ANALYZE` statistics or correlated columns needing extended statistics).
- Inspect **`BUFFERS`** (`shared hit`, `shared read`, `dirtied`, `written` in 8 KiB pages): warm OS/buffer caches can hide catastrophic page-scan volume until production load spikes.

### 2.2 Indexing & Access Method Rules (PostgreSQL Reference)
- **Multicolumn B-Tree (Leftmost Prefix):** Up to 32 columns. Put **equality (`=`) columns first**, followed by the **first range/inequality column** (`<, >, BETWEEN`). Never expect a trailing column without leading equality constraints to use a tight B-tree range scan.
- **Covering Indexes (`INCLUDE`) & Index-Only Scans:** Place non-filter payload columns in `INCLUDE (...)` (leaf pages only, no sort-key bloat). Index-Only Scans consult the **Visibility Map** (`~10,000x` smaller than the heap); high `Heap Fetches` in `EXPLAIN ANALYZE` signals that `VACUUM` is lagging behind updates.
- **Partial Indexes (`WHERE predicate`):** Shrink index size and skip write maintenance for filtered hot subsets (e.g., `WHERE status = 'pending'`).
- **BRIN Indexes:** Ideal for massive physically ordered append-only time-series tables (`pages_per_range = 128` -> `1 MiB` per summary entry).
- **GIN Indexes (`JSONB`, arrays, `tsvector`):** Watch `gin_pending_list_limit` (default `4 MB`); when `fastupdate = on`, exceeding 4 MB triggers synchronous bulk-flush latency spikes unless tuned or set `fastupdate = off`.
- **Kill N+1 Queries:** Replace per-row child queries in loops with `JOIN`, batched `WHERE parent_id = ANY($1)`, DataLoader batching, or bulk `COPY`/multi-row `INSERT`.

### 2.3 MVCC Autovacuum, WAL & Analytical Engines (DuckDB / Parquet)
- **Autovacuum Bloat Prevention:** PostgreSQL default `autovacuum_vacuum_scale_factor = 0.2` (20%) waits too long on multi-million-row hot tables. Lower per-table to `0.01–0.05`. Remember `autovacuum_vacuum_cost_limit` is **shared across all active workers**—raising `autovacuum_max_workers` (default `3`) without raising the cost limit splits the same I/O budget thinner. Monitor `autovacuum_freeze_max_age` (`200M` XIDs) to avoid wraparound emergencies.
- **WAL & Checkpoints:** On write-heavy workloads, raise `max_wal_size` (default `1 GB`) and keep `checkpoint_completion_target = 0.9` to avoid `checkpoints_req` I/O storms. Never set `fsync = off` in production; for non-critical durability trades use per-transaction `SET LOCAL synchronous_commit TO OFF`.
- **Columnar Vectorized Analytics (DuckDB / Parquet):** Vectorized engines process fixed **2,048-tuple vectors** resident in L1/L2 cache. Write Parquet with aligned row groups (DuckDB default `122,880` rows = `60 x 2,048`) sorted by primary filter keys so **min/max Zone Maps** prune entire row groups via predicate & projection pushdown before decompression.

---

## 3. Distributed Systems, Tail Latency & Observability

### 3.1 Four Golden Signals & RED Method
- Track **Latency, Traffic, Errors, Saturation** (Google SRE) or **Rate, Errors, Duration** (RED) per service boundary.
- **Always separate error latency from success latency:** Fast HTTP 500s artificially pull down mean/p50 latency while slow timeouts crush p99.

### 3.2 Tail Latency at Scale (Jeff Dean & Barroso)
- **Fan-Out Amplification:** If a leaf service has 1% probability of slowness (`p99`), fanning out to `N = 100` parallel servers yields:
  `1 - (1 - 0.01)^100 = 63.4%` probability that the parent request is slow.
- **Countermeasures:**
  - **Hedged Requests:** Issue a secondary replica request after a short deferral (e.g., p95 or `10 ms`) and take the first response (cut Bigtable p99.9 from `1,800 ms -> 74 ms` for only `+2%` load).
  - **Tied Requests:** Send twin requests tagged with each other's IDs; whichever dequeues first cancels its twin immediately.
  - **Micro-Partitioning:** Create many more shards than nodes so hot partitions rebalance smoothly off slow hosts.

### 3.3 Distributed Tracing, Pooling & Backpressure
- **OpenTelemetry Signal Correlation:** Propagate W3C `traceparent` (`version-traceId-spanId-flags`), inject `TraceId`/`SpanId` into structured logs, and attach **Exemplars** to metric histograms (never put `TraceId` as a raw metric label—causes cardinality explosion).
- **Connection Pooling:** Size DB pools near `(core_count * 2) + effective_spindle_count` (HikariCP formula) and verify via Little's Law (`L = RPS * AvgLatency`). Place transaction-mode poolers (e.g., PgBouncer) in front of PostgreSQL when scaling stateless app replicas.
- **Backpressure & Adaptive Concurrency:** Reject excess load early with bounded queues, circuit breakers, and adaptive limits (Netflix Vegas queue-delay estimation `beta = 4–6` / AIMD / Gradient2) before cascading timeouts occur.
