#!/usr/bin/env python3
"""High-fidelity 3D / image / video visual quality probe.

Computes:
- 1:1 native pixel center and corner crops (saved when --out-dir is given)
- Discrete 4-neighbor Laplacian edge sharpness (mean and p95)
- Multi-frame temporal first-difference (d1) and second-difference shimmer/sizzle (d2)

Supports PNG/JPG/BMP/TIFF via Pillow when installed, plus built-in zero-dependency
support for binary PGM (P5) and PPM (P6) images for offline/stdlib testing.

--frames-dir frames are ordered by natural (numeric-aware) file name, so frame_2 comes before frame_10.
--max-sizzle-d2 fails the run when d2 cannot be measured (fewer than 3 frames).
"""

from __future__ import annotations

import argparse
import json
import math
import operator
import re
import sys
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    from PIL import Image  # type: ignore

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import numpy as np  # type: ignore

    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False


def _read_pnm(path: Path) -> tuple[int, int, list[list[float]]]:
    data = path.read_bytes()
    idx = 0
    n = len(data)

    def next_token() -> bytes:
        nonlocal idx
        while idx < n:
            b = data[idx : idx + 1]
            if b in b" \t\r\n":
                idx += 1
            elif b == b"#":
                while idx < n and data[idx : idx + 1] != b"\n":
                    idx += 1
            else:
                break
        start = idx
        while idx < n and data[idx : idx + 1] not in b" \t\r\n":
            idx += 1
        return data[start:idx]

    magic = next_token()
    if magic not in (b"P5", b"P6"):
        raise ValueError(f"Unsupported PNM magic {magic!r} in {path}")
    w = int(next_token())
    h = int(next_token())
    maxval = int(next_token())
    if maxval <= 0 or maxval > 255:
        raise ValueError(f"Only 8-bit PNM supported (maxval={maxval})")
    # Skip single header delimiter (\r\n on Windows or single whitespace byte)
    if idx + 1 < n and data[idx : idx + 2] == b"\r\n":
        idx += 2
    elif idx < n:
        idx += 1
    raw = data[idx:]
    expected_bytes = w * h * (1 if magic == b"P5" else 3)
    if len(raw) < expected_bytes:
        raise ValueError(f"Truncated PNM payload in {path}: got {len(raw)} bytes, expected {expected_bytes}")
    grid: list[list[float]] = []
    if magic == b"P5":
        for y in range(h):
            row = raw[y * w : (y + 1) * w]
            grid.append([float(v) for v in row])
    else:
        for y in range(h):
            base = y * w * 3
            row_vals: list[float] = []
            for x in range(w):
                r, g, b = raw[base + x * 3], raw[base + x * 3 + 1], raw[base + x * 3 + 2]
                row_vals.append(0.2126 * r + 0.7152 * g + 0.0722 * b)
            grid.append(row_vals)
    return w, h, grid


def natural_key(name: str) -> list[Any]:
    """Sort key that orders ASCII digit runs numerically: frame_2 < frame_10. Other digits (e.g. superscripts) are text."""
    return [(0, int(part), "") if k % 2 else (1, 0, part.lower()) for k, part in enumerate(re.split(r"([0-9]+)", name))]


def load_luma_grid(path: Path) -> tuple[int, int, list[list[float]], Any]:
    if path.suffix.lower() in (".pgm", ".ppm"):
        w, h, grid = _read_pnm(path)
        img = None
        if HAS_PIL:  # Pillow reads PGM/PPM too; keep an image so --out-dir can save crops
            with Image.open(path) as raw_img:
                img = raw_img.convert("RGB")
        return w, h, grid, img
    if not HAS_PIL:
        raise RuntimeError(
            f"Pillow is required to read {path.suffix} images (install pillow or pass .pgm/.ppm)."
        )
    with Image.open(path) as raw_img:
        img = raw_img.convert("RGB")
    w, h = img.size
    gray = img.convert("L")
    px = list(gray.getdata())
    grid = [list(map(float, px[y * w : (y + 1) * w])) for y in range(h)]
    return w, h, grid, img


def laplacian_stats(grid: list[list[float]]) -> dict[str, float]:
    h = len(grid)
    w = len(grid[0]) if h else 0
    if h < 3 or w < 3:
        return {"lap_mean": 0.0, "lap_p95": 0.0}
    if HAS_NUMPY:
        arr = np.asarray(grid, dtype=np.float64)
        lap = np.abs(arr[:-2, 1:-1] + arr[2:, 1:-1] + arr[1:-1, :-2] + arr[1:-1, 2:] - 4.0 * arr[1:-1, 1:-1]).ravel()
        lap.sort()
        mean_v = float(lap.mean())
        p95_v = float(lap[min(lap.size - 1, int(0.95 * (lap.size - 1)))])
        return {"lap_mean": round(mean_v, 4), "lap_p95": round(p95_v, 4)}
    vals: list[float] = []
    append = vals.append
    for y in range(1, h - 1):
        prev_r, cur_r, next_r = grid[y - 1], grid[y], grid[y + 1]
        for x in range(1, w - 1):
            append(abs(prev_r[x] + next_r[x] + cur_r[x - 1] + cur_r[x + 1] - 4.0 * cur_r[x]))
    vals.sort()
    mean_v = sum(vals) / len(vals)
    p95_v = vals[min(len(vals) - 1, int(0.95 * (len(vals) - 1)))]
    return {"lap_mean": round(mean_v, 4), "lap_p95": round(p95_v, 4)}


def crop_grid(grid: list[list[float]], x0: int, y0: int, cw: int, ch: int) -> list[list[float]]:
    return [row[x0 : x0 + cw] for row in grid[y0 : y0 + ch]]


def temporal_sizzle(grids: list[list[list[float]]]) -> dict[str, Any]:
    if len(grids) < 2:
        return {"frames": len(grids), "d1_mean": None, "d2_mean": None, "d2_max": None}
    h = min(len(g) for g in grids)
    w = min((len(g[0]) if g else 0) for g in grids)
    if h == 0 or w == 0:
        return {"frames": len(grids), "d1_mean": None, "d2_mean": None, "d2_max": None}
    n_px = max(1, w * h)

    if HAS_NUMPY:
        uniform = all(len(g) == h and (len(g[0]) == w if g else True) for g in grids)
        if uniform:
            stack = np.asarray(grids, dtype=np.float64)
        else:
            stack = np.asarray([[row[:w] for row in g[:h]] for g in grids], dtype=np.float64)
        d1_list = np.abs(stack[1:] - stack[:-1]).mean(axis=(1, 2)).tolist()
        d2_list = np.abs(stack[2:] - 2.0 * stack[1:-1] + stack[:-2]).mean(axis=(1, 2)).tolist() if len(grids) >= 3 else []
    else:
        sub = operator.sub
        d1_list = []
        for i in range(1, len(grids)):
            g0, g1 = grids[i - 1], grids[i]
            total = 0.0
            for y in range(h):
                r0, r1 = g0[y], g1[y]
                if len(r0) == w and len(r1) == w:
                    total += sum(map(abs, map(sub, r1, r0)))
                else:
                    total += sum(map(abs, map(sub, r1[:w], r0[:w])))
            d1_list.append(total / n_px)

        d2_list = []
        for i in range(1, len(grids) - 1):
            gm, gc, gp = grids[i - 1], grids[i], grids[i + 1]
            total = 0.0
            for y in range(h):
                rm, rc, rp = gm[y], gc[y], gp[y]
                for x in range(w):
                    total += abs(rp[x] - 2.0 * rc[x] + rm[x])
            d2_list.append(total / n_px)

    return {
        "frames": len(grids),
        "d1_mean": round(sum(d1_list) / len(d1_list), 4),
        "d1_max": round(max(d1_list), 4),
        "d2_mean": round(sum(d2_list) / len(d2_list), 4) if d2_list else None,
        "d2_max": round(max(d2_list), 4) if d2_list else None,
    }


def save_crops_pil(img: Any, stem: str, crop_size: int, out_dir: Path) -> list[str]:
    if not HAS_PIL or img is None:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    w, h = img.size
    cs = min(crop_size, w, h)
    cx = max(0, (w - cs) // 2)
    cy = max(0, (h - cs) // 2)
    saved: list[str] = []
    regions = {
        "center": (cx, cy, cx + cs, cy + cs),
        "top_left": (0, 0, cs, cs),
        "bottom_right": (w - cs, h - cs, w, h),
    }
    for label, box in regions.items():
        out_p = out_dir / f"{stem}_1to1_{label}.png"
        img.crop(box).save(out_p)
        saved.append(str(out_p))
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description="1:1 crop, Laplacian sharpness & temporal sizzle probe.")
    parser.add_argument("--frames-dir", help="Directory containing ordered frames (png/jpg/pgm/ppm).")
    parser.add_argument("--image", help="Single image to inspect.")
    parser.add_argument("--crop-size", type=int, default=420, help="Square 1:1 crop size in pixels (default: 420).")
    parser.add_argument("--out-dir", help="Optional directory to save 1:1 center and corner crops (requires Pillow).")
    parser.add_argument("--max-sizzle-d2", type=float, default=None, help="Optional fail threshold for mean sizzle d2.")
    parser.add_argument("--min-lap-mean", type=float, default=None, help="Optional fail threshold for center Laplacian mean.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args()
    if args.crop_size < 3:
        parser.error("--crop-size must be at least 3 (the Laplacian needs a 3x3 neighborhood).")

    paths: list[Path] = []
    if args.image:
        paths = [Path(args.image)]
    elif args.frames_dir:
        d = Path(args.frames_dir)
        exts = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".pgm", ".ppm"}
        paths = sorted((p for p in d.iterdir() if p.is_file() and p.suffix.lower() in exts), key=lambda p: natural_key(p.name))
    else:
        parser.error("Provide either --image or --frames-dir.")

    if not paths:
        print("[FAIL] No readable image files found.", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir) if args.out_dir else None
    center_grids: list[list[list[float]]] = []
    per_frame: list[dict[str, Any]] = []
    saved_crops: list[str] = []

    for idx, p in enumerate(paths):
        w, h, grid, pil_img = load_luma_grid(p)
        cs = min(args.crop_size, w, h)
        cx = max(0, (w - cs) // 2)
        cy = max(0, (h - cs) // 2)
        cgrid = crop_grid(grid, cx, cy, cs, cs)
        center_grids.append(cgrid)
        stats = laplacian_stats(cgrid)
        per_frame.append({"file": p.name, "width": w, "height": h, "crop": cs, **stats})
        if out_dir and idx in (0, len(paths) // 2, len(paths) - 1):
            saved_crops.extend(save_crops_pil(pil_img, p.stem, cs, out_dir))

    sizzle = temporal_sizzle(center_grids)
    avg_lap = round(sum(f["lap_mean"] for f in per_frame) / len(per_frame), 4)
    avg_p95 = round(sum(f["lap_p95"] for f in per_frame) / len(per_frame), 4)

    failures: list[str] = []
    warnings: list[str] = []
    if args.min_lap_mean is not None and avg_lap < args.min_lap_mean:
        failures.append(f"Center Laplacian mean {avg_lap} < min threshold {args.min_lap_mean}")
    if args.max_sizzle_d2 is not None:
        if sizzle["d2_mean"] is None:
            failures.append(
                f"Temporal sizzle d2 is not measurable: it needs at least 3 frames, got {len(paths)} "
                "(--max-sizzle-d2 was set)"
            )
        elif sizzle["d2_mean"] > args.max_sizzle_d2:
            failures.append(f"Temporal sizzle d2 {sizzle['d2_mean']} > max threshold {args.max_sizzle_d2}")
    if out_dir and not saved_crops:
        warnings.append(f"--out-dir was given but no crops were saved: Pillow is not installed ({out_dir}).")

    report = {
        "status": "FAIL" if failures else "PASS",
        "frame_count": len(paths),
        "center_lap_mean_avg": avg_lap,
        "center_lap_p95_avg": avg_p95,
        "temporal_sizzle": sizzle,
        "saved_crops": saved_crops,
        "warnings": warnings,
        "failures": failures,
        "frames": per_frame[:20],
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"[{report['status']}] visual_quality_probe ({report['frame_count']} frames)")
        print(f"  Center 1:1 Laplacian: mean={avg_lap}, p95={avg_p95}")
        if sizzle["d2_mean"] is not None:
            print(
                f"  Temporal Shimmer    : d1_mean={sizzle['d1_mean']}, d2_mean={sizzle['d2_mean']} (d2_max={sizzle['d2_max']})"
            )
        for w in warnings:
            print(f"  [WARN] {w}")
        for f in failures:
            print(f"  [FAIL] {f}")

    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
