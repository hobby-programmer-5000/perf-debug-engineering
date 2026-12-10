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

    def test_bench_guard_interleaved_and_speedup_ci_gate(self) -> None:
        slow = f'"{sys.executable}" -c "import time; time.sleep(0.3); print(7)"'
        fast = f'"{sys.executable}" -c "print(7)"'
        base = [sys.executable, str(SCRIPTS_DIR / "bench_guard.py"), "--cmd-before", slow, "--cmd-after", fast,
                "--warmup-ms", "1", "--runs", "4", "--interleave", "--json"]
        ok = subprocess.run(base + ["--min-speedup-ci", "1.05"], capture_output=True, text=True, check=False)
        self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)
        data = json.loads(ok.stdout)
        self.assertTrue(data["interleaved"])
        lo, hi = data["comparison"]["speedup_ci95"]
        self.assertLessEqual(lo, data["comparison"]["speedup_x"])
        self.assertGreaterEqual(hi, data["comparison"]["speedup_x"])
        self.assertEqual((len(data["before"]["samples_ms"]), len(data["after"]["samples_ms"])), (4, 4))
        bad = subprocess.run(base + ["--min-speedup-ci", "1000"], capture_output=True, text=True, check=False)
        self.assertEqual(bad.returncode, 1, bad.stdout)
        self.assertTrue(any("CI95 lower bound" in f for f in json.loads(bad.stdout)["failures"]))

    def test_v22_bench_guard_full_output_parity_past_160_chars(self) -> None:
        # Regression test for Bug #2: outputs matching first 160 chars but differing later MUST FAIL parity!
        cmd_a = f'"{sys.executable}" -c "print(\'A\'*170 + \'1\')"'
        cmd_b = f'"{sys.executable}" -c "print(\'A\'*170 + \'2\')"'
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS_DIR / "bench_guard.py"),
                "--cmd-before",
                cmd_a,
                "--cmd-after",
                cmd_b,
                "--warmup-ms",
                "10",
                "--runs",
                "2",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data["parity"]["ok"])
        self.assertEqual(data["parity"]["detail"], "sha256_mismatch")

    def test_v22_leak_scanner_ast_ignores_strings_and_catches_tf32_prec(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # String literals / comments / post-loop SQL must NOT false-positive!
            (d / "clean_py.py").write_text(
                'DOC = """\nimport time, torch\nt0 = time.perf_counter()\nx = torch.randn(4, device="cuda")\n'
                'for uid in ids:\n    cur.execute("SELECT 1")\n"""\n'
                "def safe_loop(items, cur):\n"
                "    acc = [x for x in items]\n"
                "    cur.execute('SELECT 1', acc)\n",
                encoding="utf-8",
            )
            p_clean = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "leak_pattern_scan.py"), str(d / "clean_py.py"), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_clean.returncode, 0)
            self.assertEqual(json.loads(p_clean.stdout)["total_findings"], 0)

            # GPU-PREC-01: CUDA event timing without explicit TF32/FP32 lock (arXiv:2607.16241)
            (d / "cuda_unpinned.py").write_text(
                "import torch\n"
                "s = torch.cuda.Event(enable_timing=True)\n"
                "x = torch.randn(8, device='cuda')\n"
                "torch.cuda.synchronize()\n",
                encoding="utf-8",
            )
            p_prec = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "leak_pattern_scan.py"), str(d / "cuda_unpinned.py"), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            rules = {item["rule"] for item in json.loads(p_prec.stdout)["findings"]}
            self.assertIn("GPU-PREC-01", rules)
            self.assertNotIn("GPU-BENCH-01", rules)

    def test_v22_visual_probe_mismatched_shapes_and_parity(self) -> None:
        sys.path.insert(0, str(SCRIPTS_DIR))
        import visual_quality_probe as vqp  # noqa: E402

        g1 = [[float((x + y) % 10) for x in range(8)] for y in range(8)]
        g2 = [[float((x + y + 1) % 10) for x in range(6)] for y in range(6)]
        expected_d1 = sum(abs(g2[y][x] - g1[y][x]) for y in range(6) for x in range(6)) / 36.0
        s = vqp.temporal_sizzle([g1, g2])
        self.assertEqual(s["frames"], 2)
        self.assertAlmostEqual(s["d1_mean"], round(expected_d1, 4), places=4)

        # Verify exact numeric parity between vectorized (NumPy) and pure-Python stdlib paths
        frames = [[[(x * 3 + y * 5 + f * 2) % 256 * 1.0 for x in range(32)] for y in range(32)] for f in range(4)]
        orig_np = vqp.HAS_NUMPY
        try:
            vqp.HAS_NUMPY = False
            lap_py = vqp.laplacian_stats(frames[0])
            siz_py = vqp.temporal_sizzle(frames)
            if orig_np:
                vqp.HAS_NUMPY = True
                self.assertEqual(vqp.laplacian_stats(frames[0]), lap_py)
                self.assertEqual(vqp.temporal_sizzle(frames), siz_py)
        finally:
            vqp.HAS_NUMPY = orig_np


if __name__ == "__main__":
    unittest.main()
