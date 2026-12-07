#!/usr/bin/env python3
"""Self-contained smoke & unit test suite for perf-debug-engineering probe scripts."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent


def write_pgm(path: Path, w: int, h: int, pixels: list[int]) -> None:
    header = f"P5\n{w} {h}\n255\n".encode("ascii")
    path.write_bytes(header + bytes(pixels))


class TestProbeScripts(unittest.TestCase):
    def test_bench_guard_pass_and_parity_fail(self) -> None:
        cmd_fast = f'"{sys.executable}" -c "print(42)"'
        cmd_diff = f'"{sys.executable}" -c "print(99)"'

        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "bench_guard.py"),
                "--cmd-before",
                cmd_fast,
                "--cmd-after",
                cmd_fast,
                "--warmup-ms",
                "50",
                "--runs",
                "3",
                "--min-speedup",
                "0.1",
                "--check-cgroup",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "PASS")
        self.assertTrue(data["parity"]["ok"])

        proc_fail = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "bench_guard.py"),
                "--cmd-before",
                cmd_fast,
                "--cmd-after",
                cmd_diff,
                "--warmup-ms",
                "20",
                "--runs",
                "2",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_fail.returncode, 1)
        data_fail = json.loads(proc_fail.stdout)
        self.assertFalse(data_fail["parity"]["ok"])

    def test_visual_quality_probe_sharpness_and_sizzle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 16, 16
            # Frame 0 & 2 checkerboard high contrast, Frame 1 inverted -> high sizzle d2
            f0 = [255 if (x + y) % 2 == 0 else 0 for y in range(h) for x in range(w)]
            f1 = [0 if (x + y) % 2 == 0 else 255 for y in range(h) for x in range(w)]
            write_pgm(d / "f0001.pgm", w, h, f0)
            write_pgm(d / "f0002.pgm", w, h, f1)
            write_pgm(d / "f0003.pgm", w, h, f0)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "visual_quality_probe.py"),
                    "--frames-dir",
                    str(d),
                    "--crop-size",
                    "12",
                    "--max-sizzle-d2",
                    "10.0",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertGreater(data["center_lap_mean_avg"], 100.0)
            self.assertGreater(data["temporal_sizzle"]["d2_mean"], 400.0)

    def test_leak_pattern_scan_detects_all_domains(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "scene.js").write_text(
                """
                const r = new THREE.WebGLRenderer();
                const g = new THREE.BufferGeometry();
                const m = new THREE.MeshStandardMaterial();
                for (let i = 0; i < items.length; i++) {
                  items[i].style.top = i + 'px';
                  const h = items[i].offsetHeight;
                }
                """,
                encoding="utf-8",
            )
            (d / "bench.py").write_text(
                """
                import time, torch
                t0 = time.perf_counter()
                x = torch.randn(4, device="cuda")
                for uid in user_ids:
                    cur.execute("SELECT * FROM users WHERE id=%s", (uid,))
                """,
                encoding="utf-8",
            )
            (d / "dsp.cpp").write_text(
                """
                void processBlock(float* buf, int n) {
                    std::lock_guard<std::mutex> lk(mtx);
                    float* tmp = (float*)malloc(n * sizeof(float));
                }
                """,
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "leak_pattern_scan.py"),
                    str(d),
                    "--fail-on-high",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            rules = {item["rule"] for item in data["findings"]}
            self.assertIn("WEBGL-LEAK-01", rules)
            self.assertIn("WEBGL-RECOVERY-01", rules)
            self.assertIn("WEB-FSL-01", rules)
            self.assertIn("GPU-BENCH-01", rules)
            self.assertIn("SQL-NPLUS1-01", rules)
            self.assertIn("AUDIO-RT-01", rules)

            # Separated write loop and read loop must NOT trigger false-positive WEB-FSL-01
            (d / "clean_fsl.js").write_text(
                """
                function writePass(rows) {
                  for (let i = 0; i < rows.length; i++) {
                    rows[i].style.height = 'auto';
                  }
                }
                function readPass(rows) {
                  const h = [];
                  for (let i = 0; i < rows.length; i++) {
                    h.push(rows[i].offsetHeight);
                  }
                  return h;
                }
                """,
                encoding="utf-8",
            )
            proc_clean = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "leak_pattern_scan.py"), str(d / "clean_fsl.js"), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_clean.returncode, 0)
            clean_data = json.loads(proc_clean.stdout)
            self.assertEqual(clean_data["total_findings"], 0)


if __name__ == "__main__":
    unittest.main()
