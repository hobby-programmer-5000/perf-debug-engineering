# Domain Pack 02: High-Fidelity 3D Graphics, WebGL2/WebGPU, Shaders & Offline Path Tracing

Load this pack when debugging or optimizing Three.js, WebGL2, WebGPU, Vulkan/DX12, GLSL/WGSL shaders, real-time ray/path tracing, or offline Blender Cycles / OptiX rendering pipelines.

---

## 1. GPU Frame-Time Profiling & Bottleneck Separation

### 1.1 NVIDIA Peak Performance Analysis (Speed-of-Light / SOL %)
Measure per-unit hardware throughput relative to theoretical peak (`SOL %`) via NVIDIA Nsight Graphics GPU Trace (or platform equivalent):
- **`> 80%` SOL:** Unit is saturated. Micro-tweaks will not move frame time; **reduce the algorithmic work** submitted to that unit (fewer triangles, lower resolution pass, compressed formats, culled draw calls).
- **`60% – 80%` SOL:** Hybrid regime. Combine workload reduction with latency hiding, warp occupancy, and instruction efficiency tuning.
- **`< 60%` SOL:** Unit is starved or stalled. Look for CPU submission bubbles, memory latency (`Long Scoreboard`), barrier/sync stalls, or an upstream bottleneck.

### 1.2 Six GPU Pipeline Bottleneck Signatures
| Bottleneck | Key Indicators / Units | High-Leverage Fixes |
| :--- | :--- | :--- |
| **CPU Draw-Call Bound** | Low SOL across GPU pipes; gaps on timeline | `InstancedMesh`, `BatchedMesh`, static mesh merging, GPU-driven indirect draw, cache picking/traversal arrays |
| **Vertex / Geometry Bound** | High PD / VAF / PES / VPC SOL | Compact vertex attributes, LOD, frustum + Hi-Z occlusion culling, meshlets (`<= 64` verts / `<= 126` prims) |
| **Fragment / Pixel Bound** | High RASTER / SM pixel SOL | Front-to-back opaque sorting (early-Z), reduce overdraw, half-res/bilateral post-processing (`0.60x–0.75x`), consolidate procedural noise ALU |
| **ROP / Framebuffer Bound** | PROP / ROP near ~100% SOL | Cut alpha-blended full-screen layers, lower MSAA or dynamic pixel budget (`<= 2.4M px`), narrow MRT formats |
| **VRAM / Bandwidth Bound** | High L1TEX / L2 / VRAM + `Long Scoreboard` stalls | KTX2/BasisU block compression, mipmaps, `R16F` half-float buffers, eliminate per-frame CPU→GPU vertex uploads |
| **ALU vs Sync Stall Bound** | `Math Pipe Throttle` vs `Barrier` stalls | Use FP16 packed math & lower register pressure (occupancy) for ALU; remove redundant barriers/readbacks/sync `getProgramInfoLog` for Sync |

### 1.3 Browser GPU Timing & Inspection Caveats
- **Never trust `performance.now()` for GPU execution:** It measures CPU command encoding/submission only.
- **WebGPU `timestamp-query` Quantization:** Request `'timestamp-query'`, attach `timestampWrites` to passes, resolve to staging buffer, decode `BigUint64Array`. Note that Chrome quantizes WebGPU timestamps to `100 us` for side-channel safety unless the WebGPU Developer Features flag is enabled.
- **Inspectors:** Use RenderDoc (native or browser with sandbox debug flags) for D3D12/Vulkan captures, Spector.js for WebGL2, and WebGPU Inspector extensions for WebGPU.
- **Always Profile Main Thread Before Splitting Bundles:** On heavy 3D web apps, CPU synchronous geometry/BVH builds (`computeBoundsTree()`) or synchronous shader error checks (`renderer.debug.checkShaderErrors = true` calling `getProgramInfoLog()`) routinely dwarf JS bundle parse time. Move BVH builds to idle slices (`requestIdleCallback` with `~6 ms` budget after 2 `requestAnimationFrame`s) and disable `checkShaderErrors` in production builds.

---

## 2. Real-Time 3D / WebGL2 / WebGPU / Three.js Optimization Playbook

### 2.1 Draw Calls, GPU Offloading & Culling
- **Move Dynamic Vertex Math to GPU:** Never evaluate wave/particle/orbit trig loops on CPU and re-upload large `Float32Array` position+normal buffers every frame.
  - Analytical displacement & tangent-bitangent (`B x T`) normals directly in the vertex shader cut CPU time by 100x+ and PCIe upload to `0 KB/frame`.
  - When CPU PDE stepping is required, upload a compact single-channel `R16F` (`HalfFloatType`) `DataTexture` for Vertex Texture Fetch (VTF) instead of full `vec3` position+normal buffers (`~-92%` PCIe bandwidth vs `vec3` position+normal float buffers).
- **Batching & Meshlets:**
  - `THREE.InstancedMesh` for identical geometry+material; `THREE.BatchedMesh` or static geometry merging for heterogeneous static architecture.
  - For Task/Mesh Shader pipelines, cap meshlets at **64 vertices and 126 primitives** (`3 * 126 + 4 = 382 B <= 384 B`, aligning cleanly to 3 x 128B blocks).
- **On-Demand Rendering & Dirty Shadow Maps:**
  - For viewers/editors/CAD tools, pause the 60fps loop when idle (`needsRender` dirty flag + `document.hidden` pause) to drop idle GPU draw calls to `0`.
  - Set `renderer.shadowMap.autoUpdate = false` and flip `shadowMap.needsUpdate = true` only when lights, geometry, poses, or clipping planes change.

### 2.2 VRAM, Textures & Procedural Shader ALU
- **KTX2 / Basis Universal (`KTX2Loader`):** Uncompressed `RGBA8` is `32 bpp` (`21.33 MiB` for 2048x2048 w/ mips).
  - **UASTC (`8 bpp` -> BC7 / ASTC 4x4):** `5.33 MiB` (**-75.0% VRAM**) — use for normal maps, hero assets, gradients.
  - **ETC1S (`4 bpp` -> BC1 / ETC1):** `2.67 MiB` (**-87.5% VRAM**) — use for albedo/diffuse, AO, emissive.
- **Shader Register Pressure & ALU Consolidation:**
  - Use hardware **FP16** where FP32 precision is unneeded (up to `2x` packed ALU throughput, half bandwidth, higher SM warp occupancy).
  - Consolidate redundant 3D procedural noise octaves (`fbm3`) and reuse scalar height fields for screen-space derivatives (`dFdx`/`dFdy` unparametrized bump mapping) instead of re-evaluating noise in both color and normal stages.
- **Post-Processing Traps (e.g., Three.js `GTAOPass` & `BokehPass`):**
  - Avoid `MeshNormalMaterial` scene override passes when meshes use custom GPU skinning (DQS), section clipping, or X-ray opacity—resolve depth from a single-pass `4x MSAA` FBO (`resolveDepthBuffer: true`) and feed depth-reconstructed normals (`NORMAL_VECTOR_TYPE: 0`) into `GTAOShader` + `PoissonDenoiseShader` at `0.60x–0.75x` bilateral upsampling (`0` extra draw calls, `0` WebGL `0x0502` feedback loops).
  - Guard `BokehPass` depth exclusions via an explicit flag (`keepBokehDepth`) so reflective water/glass surfaces preserve focus depth, and clip planar reflection cameras at the water plane (`y = 0`).

### 2.3 Specular Anti-Aliasing, Temporal Stability & Platform Shader Invariants
- **Normal-Map Variance Filtering:** Apply **Toksvig** or **LEAN Mapping** (filtering 1st and 2nd normal moments) so high-frequency micro-normals do not sparkle under minification.
- **TAA & Real-Time Path-Tracing Anti-Flicker:**
  - Never alternate fundamentally different lighting integrals on even vs odd frames (e.g., GI on even, sun shadow on odd)—that causes global luminance strobing. Use **2x2 spatial-temporal checkerboard stratification** with edge-preserving reconstruction so both signals evaluate every frame.
  - Use 3D depth reprojection (`uPrevViewProj`) + **Salvi Variance Clipping** (`mean +/- gamma * std` in perceptual/YCoCg space) to stop orbit-stop luminance pops and ghosting.
  - **Windows ANGLE D3D11 `FXC` Invariant:** On WebGL2/ANGLE D3D11, keep heavy BVH traversal calls (`bvhIntersectFirstHit`) to a **single call site** in the fragment shader to prevent FXC compilation hangs/explosion.
  - Verify temporal stability quantitatively via live GPU `gl.readPixels` grids across consecutive frames (`>= 16` frames during orbit and static hold).

### 2.4 WebGL GPU Resource Lifecycle & Context Recovery
- Maintain a protected shared-resource set (shared caches, default geometries/materials) and recursively `.dispose()` every non-shared `BufferGeometry`, `Material`, `Texture`, `WebGLRenderTarget`, and `InstancedMesh` buffer on removal, preset switch, Undo, and particle expiration.
- Handle `webglcontextlost` (`preventDefault()`) and `webglcontextrestored` (invalidate PMREM/HDR environment caches and rebuild active scene `environment`, textures, and custom shaders).
- Audit `renderer.info.memory` (geometries, textures) across repeated preset/mode/Undo/particle cycles to prove zero leak slope.

---

## 3. Offline Path Tracing & Photoreal Look-Dev (Cycles / OptiX / OIDN)

### 3.1 Variance Reduction & Anti-Sizzle Pre-Flight
- **Real-Time / Interactive:** Combine NEE + MIS with **ReSTIR DI** (spatiotemporal light reservoir resampling) and **ReSTIR GI** (1 spp multi-bounce indirect resampling).
- **Offline (Cycles + OptiX + OIDN):**
  - Before committing to a `1,000+` frame render, run **Checkpoint 1**:
    1. **1:1 Native Pixel Center & Corner Crops** (`scripts/visual_quality_probe.py`) + Laplacian sharpness (`mean` / `p95`) to catch shallow DoF blur (`f/2.2` vs crisp CAD `f/7.1–11.0`), OIDN watercolor mush, dispersion noise, and watermark glare washout.
    2. **10–20 Consecutive Full-Resolution Target-Sample Frames** during specular camera motion to measure frame-to-frame second-difference shimmer (`sizzle_d2`) before full render.
  - **Animated Seed Trade-Off (Measure via 15-Frame A/B):** High-sample (`256–512+ spp`) diffuse animations often enable `use_animated_seed = True` to avoid fixed-pattern noise, whereas lower-sample (`40–64 spp`) specular macro renders with OIDN and `filter_width = 1.5–1.65` + `sample_clamp_indirect = 3.2–10.0` can cut `sizzle_d2` dramatically with `use_animated_seed = False`. Decide empirically with a 15-frame A/B `visual_quality_probe.py` test.
  - **Look-Dev Traps:** Disable `motion_blur` on frame 1 and hard-cut boundary frames (`cut`, `cut + 1`); set emissive cyclorama backdrops to camera-ray only (`visible_glossy = False`, `visible_diffuse = False`) to prevent glossy floor washout under AgX; never call scene-light rebuild helpers *after* keyframing lighting animations; clear stale `frames/*.png` before re-running `skip_existing=True` chunked renders after polish.
  - **Cloud GPU Offloading:** Offload multi-hour renders (`NVIDIA_DRIVER_CAPABILITIES=all` for OptiX) via resumable skip-existing chunk scripts outside active LLM sessions; SHA-256 verify downloaded outputs locally and terminate cloud compute immediately.
