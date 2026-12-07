# Domain Pack 06: Video Encoding, Multimodal Media Pipelines & Real-Time Audio DSP

Load this pack when debugging or optimizing FFmpeg video/audio pipelines, color management, loudness compliance, Foley/SFX synchronization, or low-latency real-time audio DSP engines.

---

## 1. High-Fidelity Video Encoding & Color Pipelines (FFmpeg / Hardware Encoders)

### 1.1 Single-Generation Master Encoding
Never re-encode intermediate lossy MP4s across multiple passes—render frames losslessly (PNG/EXR/ProRes) and encode the final delivery master in **one single generation**.

| Encoder | Visually Lossless Target (`VMAF ~93–95`) | Archive / Showcase Master | Notes |
| :--- | :--- | :--- | :--- |
| **`libx264` (H.264)** | `-crf 18` to `22` | `-crf 14` to `16` (`-preset slow`) | Universal browser/social compatibility (`-pix_fmt yuv420p -movflags +faststart`) |
| **`libx265` (HEVC)** | `-crf 20` to `24` | `-crf 16` to `18` | Better compression at 4K / 10-bit (`yuv420p10le`) |
| **`libsvtav1` (AV1)** | `-crf 24` to `30` | `-crf 18` to `22` | Highest compression efficiency for web streaming |
| **NVIDIA NVENC** (`h264_nvenc`, `hevc_nvenc`, `av1_nvenc`) | `-rc vbr -cq 20` to `24` | `-rc vbr -cq 16` to `18` | Use `-rc vbr -cq` (not `-crf`); fast hardware throughput |

### 1.2 Explicit Color Space & Range Metadata (Prevent Gamma/Washout Shifts)
Always tag SDR HD/4K masters explicitly so browsers, QuickTime, and social platforms do not misinterpret Rec.601 vs Rec.709 matrices or full vs TV range:
```bash
-color_primaries bt709 -color_trc bt709 -colorspace bt709 -color_range tv
```
*(Use `-color_range pc` only for verified end-to-end 0–255 full-range pipelines.)*

### 1.3 Post-Encode Integrity Verification
After encoding, run automated checks on the **actual encoded MP4** (not just source PNGs):
1. `ffprobe`: exact resolution, frame rate (`r_frame_rate == avg_frame_rate`), exact frame count, pixel format (`yuv420p`), color tags (`bt709`), audio sample rate (`48 kHz`), bitrate, duration match.
2. **Full-Frame Glitch Scan:** Scan every frame for dropped frames, black frames, or hard-cut motion-blur ghosts; visually inspect any high-MAD spike window to distinguish genuine glitches from fast intentional motion.
3. **1:1 Native Pixel Crop Check (`scripts/visual_quality_probe.py`):** Extract 1:1 pixel crops directly from the encoded MP4 (not just uncompressed source PNGs) to verify compression did not introduce macroblocking, banding, or softening.

---

## 2. Audio Mastering, Foley Sync & Multimodal Auditing

### 2.1 EBU R128 2-Pass Loudness Normalization
- **Streaming / Web / Podcast Targets:** Integrated loudness **`-14` to `-16 LUFS`**, True Peak ceiling **`-1.0` to `-1.5 dBTP`** (or `<= -1.8 dBTP` extra headroom for aggressive AAC transcoders).
- **Broadcast (EBU R128):** **`-23 LUFS`**, True Peak **`-1.0 dBTP`**.
- **Use 2-Pass `loudnorm` (Never 1-Pass Dynamic Pumping):**
  1. Pass 1: Measure exact `input_i`, `input_tp`, `input_lra`, `input_thresh`, `offset` via `loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json` to `-f null -`.
  2. Pass 2: Feed measured values back with `linear=true` for transparent gain normalization, then re-verify `ebur128` on the **final AAC-decoded** track (AAC encoding can raise True Peak by `+0.3–1.0 dB`).

### 2.2 Eliminating Mechanical Collision & Smear in Synced Foley
- **Zero Unintended Simultaneous Event Collisions:** Never schedule multiple distinct mechanical impacts onto identical timestamps (`dt == 0.000 s`); stagger physical events to match visible motion frames.
- **Transient Separation:** In rapid cascades (typing, footsteps, switches), trim onset slices strictly shorter than inter-event spacing (`<= 65–90 ms` decay) and strip multi-peak `300 ms+` ringing tails that smear adjacent hits into mush.
- **Anti-Machine-Gun Diversity:** Vary gain/velocity, subtle pitch/spectral tilt, spatial panning (matching 3D X-position), and distinct source recordings per physical joint.
- **Smooth Sidechain Ducking:** Use smooth attack/release envelopes rather than abrupt `< 65 ms` box-filter volume drops.

### 2.3 Mandatory Direct Audio Listening Gate
- **FORBIDDEN:** Approving audio mixes from a `spectrogram.png` and `LUFS/dBTP` JSON report alone (spectrographic averages hide simultaneous clip collisions, smeared transient tails, and low-quality synthetic music).
- **REQUIRED:** Attach the actual encoded audio file (`type="audio"`, MP3/WAV) directly to the multimodal verification step (or perform human playback) alongside an event-timing audit (`min_gap_ms`, `zero_gap_collisions`, per-slice peak count).

---

## 3. Real-Time Audio DSP Optimization & Xrun Debugging

### 3.1 The Hard Real-Time Audio Callback Contract (Ross Bencina)
An audio callback typically executes under a strict **`5–10 ms` hardware deadline** (e.g., 256 samples @ 48 kHz = `5.33 ms`). Missing the deadline by even a fraction of a millisecond triggers an **xrun** (buffer underrun on playback / overrun on capture), heard immediately as clicks, pops, or audio dropouts.

**Strictly Forbidden on the Real-Time Audio Thread:**
1. **Dynamic Memory Allocation (`malloc`, `free`, `new`, `delete`, `Vec::push` realloc, GC allocations):** Unbounded allocator locks and page-fault latency. Pre-allocate all buffers, delay lines, and voice pools before stream start.
2. **Mutexes & Blocking Locks (`std::mutex`, `pthread_mutex_lock`, condvars):** Causes unbounded blocking and **priority inversion** when a low-priority UI/file thread holds the lock.
3. **OS / Disk / Network / Logging Syscalls (`printf`, file I/O, sockets, thread spawn):** Non-deterministic kernel scheduling and I/O stalls.

### 3.2 Lock-Free Architecture & Denormal (`FTZ`/`DAZ`) Protection
- **Lock-Free SPSC Ring Buffers:** Pass UI parameter changes, MIDI events, and streamed PCM audio between non-real-time threads and the real-time callback using a Single-Producer Single-Consumer circular buffer with atomic acquire/release read/write indices (padded to separate **64-byte cache lines** to avoid false sharing).
- **Denormal (Subnormal) Float CPU Spikes:** Decaying IIR filters, biquads, and reverbs exponentially decay toward `0.0`, producing IEEE-754 subnormal numbers (`~1e-38` in FP32) that trap into slow CPU microcode and trigger sudden xruns during quiet passages.
  - **Fix:** Enable hardware **FTZ (Flush-To-Zero)** and **DAZ (Denormals-Are-Zero)** control register bits (`MXCSR` on x86-64 / `FPCR` on ARM64) at audio-thread startup, and add tiny DC/anti-denormal guards or hard-zero thresholds (`if (fabsf(s) < 1e-20f) s = 0.0f;`) in portable DSP loops.
- **Debugging Xruns:** Instrument audio callback duration vs buffer deadline (recording max/p99 callback load `%` into a lock-free ring buffer—never logging from the callback!), run TSan on non-RT stress harnesses, and verify zero allocator calls via custom `malloc` interposition / RT-safety assertions in debug builds.
