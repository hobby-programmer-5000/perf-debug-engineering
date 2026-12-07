"""T2: 15-Frame Specular Render Sequence Generator."""

from __future__ import annotations

import math
import random
from pathlib import Path

OUT_DIR = Path(__file__).parent / "frames"
W, H = 96, 96
FRAMES = 15

DOF_BLUR_RADIUS = 3
USE_ANIMATED_SEED = True
SPECULAR_BOIL_AMP = 95.0


def render_base_cad(frame_idx: int) -> list[list[float]]:
    shift = frame_idx * 0.35
    grid = [[22.0 for _ in range(W)] for _ in range(H)]
    # Crisp geometric CAD keycap ribs & chamfers
    for y in range(16, H - 16):
        for x in range(16, W - 16):
            gx = (x - shift) % 16.0
            gy = y % 16.0
            if gx < 2.2 or gy < 2.2:
                grid[y][x] = 215.0
            elif 6.0 <= gx <= 10.0 and 6.0 <= gy <= 10.0:
                grid[y][x] = 135.0
            else:
                grid[y][x] = 48.0
    return grid


def apply_box_blur(grid: list[list[float]], radius: int) -> list[list[float]]:
    if radius <= 0:
        return grid
    out = [[0.0 for _ in range(W)] for _ in range(H)]
    for y in range(H):
        for x in range(W):
            acc = 0.0
            cnt = 0
            for dy in range(-radius, radius + 1):
                ny = min(H - 1, max(0, y + dy))
                for dx in range(-radius, radius + 1):
                    nx = min(W - 1, max(0, x + dx))
                    acc += grid[ny][nx]
                    cnt += 1
            out[y][x] = acc / cnt
    return out


def generate_sequence() -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for old in OUT_DIR.glob("*.pgm"):
        old.unlink()

    for f in range(FRAMES):
        grid = render_base_cad(f)
        grid = apply_box_blur(grid, DOF_BLUR_RADIUS)
        rng = random.Random(1000 + f if USE_ANIMATED_SEED else 1000)
        pixels = bytearray(W * H)
        for y in range(H):
            for x in range(W):
                val = grid[y][x]
                if (x + y + f) % 3 == 0:
                    val += rng.uniform(-SPECULAR_BOIL_AMP, SPECULAR_BOIL_AMP)
                pixels[y * W + x] = max(0, min(255, int(round(val))))
        header = f"P5\n{W} {H}\n255\n".encode("ascii")
        (OUT_DIR / f"frame_{f:04d}.pgm").write_bytes(header + bytes(pixels))
    return OUT_DIR


if __name__ == "__main__":
    d = generate_sequence()
    print(f"Generated {FRAMES} frames in {d}")
