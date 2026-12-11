#!/usr/bin/env python3
"""Regression tests for the 2026-12 skill audit findings on the bundled probes.

Each test name carries the acceptance-criterion id (AC-perf-Bn) of the defect it pins.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
BENCH = SCRIPTS_DIR / "bench_guard.py"
SCAN = SCRIPTS_DIR / "leak_pattern_scan.py"
VQP = SCRIPTS_DIR / "visual_quality_probe.py"


def run_script(script: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-B", str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=env,
        timeout=120,
    )


def scan(target: Path) -> dict:
    proc = run_script(SCAN, str(target), "--json")
    assert proc.returncode in (0, 1), proc.stderr
    return json.loads(proc.stdout)


def rules_at(report: dict) -> list[str]:
    return sorted(f"{f['rule']}@{f['line']}" for f in report["findings"])


def write_pgm(path: Path, w: int, h: int, pixels: list[int]) -> None:
    path.write_bytes(f"P5\n{w} {h}\n255\n".encode("ascii") + bytes(pixels))


class TestBenchGuard(unittest.TestCase):
    def bench(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, dict]:
        proc = run_script(BENCH, *args, "--warmup-ms", "1", "--runs", "2", "--json", env=env)
        self.assertTrue(proc.stdout.strip().startswith("{"), proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    def test_ac_perf_b1_failing_or_hanging_command_gives_fail_report(self) -> None:
        ok = f'"{sys.executable}" -c "print(1)"'
        rc, data = self.bench("--cmd-before", ok, "--cmd-after", f'"{sys.executable}" -c "import sys; sys.exit(3)"')
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "FAIL")
        self.assertTrue(any("after" in f and "exit=3" in f for f in data["failures"]), data["failures"])
        self.assertIn("before", data)

        rc, data = self.bench("--cmd-before", ok, "--cmd-after", f'"{sys.executable}" -c "import time; time.sleep(5)"',
                              "--timeout", "1")
        self.assertEqual(rc, 1)
        self.assertTrue(any("timed out" in f for f in data["failures"]), data["failures"])

        rc, data = self.bench("--cmd-before", f'"{sys.executable}" -c "import sys; sys.exit(4)"', "--cmd-after", ok)
        self.assertEqual(rc, 1)
        self.assertTrue(any("before" in f and "exit=4" in f for f in data["failures"]), data["failures"])

        rc, data = self.bench("--cmd-before", ok, "--cmd-after", f'"{sys.executable}" -c "import sys; sys.exit(5)"',
                              "--interleave")
        self.assertEqual(rc, 1)
        self.assertTrue(any("exit=5" in f for f in data["failures"]), data["failures"])

        rc, data = self.bench("--cmd-before", "no-such-command-perf-audit-xyz")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "FAIL")

        # Text mode prints the FAIL report instead of a traceback.
        proc = run_script(BENCH, "--cmd-before", ok, "--cmd-after", f'"{sys.executable}" -c "import sys; sys.exit(3)"',
                          "--warmup-ms", "1", "--runs", "2")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("[FAIL]", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)

    def test_ac_perf_b2_path_shim_runs_like_from_a_shell(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            if os.name == "nt":
                (d / "perfauditshim.cmd").write_text("@echo shim-ok %1\r\n", encoding="ascii")
            else:
                shim = d / "perfauditshim"
                shim.write_text('#!/bin/sh\necho shim-ok "$1"\n', encoding="ascii")
                shim.chmod(0o755)
            env = dict(os.environ)
            env["PATH"] = str(d) + os.pathsep + env.get("PATH", "")
            rc, data = self.bench("--cmd-before", "perfauditshim arg1", env=env)
            self.assertEqual(data["status"], "PASS", data)
            self.assertEqual(rc, 0)
            self.assertEqual(data["before"]["output_sample"], "shim-ok arg1")

    def test_ac_perf_b3_child_receives_shell_argv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            echo = Path(td) / "echo args.py"
            echo.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
            cmd = f'python "{echo}" --label="two words" "say \\"hi\\"" plain'
            rc, data = self.bench("--cmd-before", cmd)
            self.assertEqual(rc, 0, data)
            self.assertEqual(json.loads(data["before"]["output_sample"]), ["--label=two words", 'say "hi"', "plain"])

    def test_ac_perf_b3_program_token_split_and_posix_argv(self) -> None:
        sys.path.insert(0, str(SCRIPTS_DIR))
        try:
            import bench_guard as bg
        finally:
            sys.path.remove(str(SCRIPTS_DIR))
        split = bg._split_first_token
        self.assertEqual(split('  "C:/a b/x.exe" --k="v w"'), ("C:/a b/x.exe", ' --k="v w"'))
        self.assertEqual(split('"C:/a b/x.exe'), ("C:/a b/x.exe", ""))  # unclosed quote: rest of the line
        self.assertEqual(split("npm  run build"), ("npm", "  run build"))
        self.assertEqual(split("   "), ("", ""))
        # POSIX: shlex rules, and only the program token is swapped for this interpreter.
        with mock.patch.object(bg.os, "name", "posix"):
            self.assertEqual(bg.build_command("python -c 'print(1)' python"), [sys.executable, "-c", "print(1)", "python"])
            self.assertEqual(bg.build_command("ls -l"), ["ls", "-l"])
            with self.assertRaises(RuntimeError):
                bg.build_command("   ")


class TestLeakPatternScan(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.d = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def write(self, rel: str, text: str) -> Path:
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_ac_perf_b4_project_under_skip_named_ancestor_is_scanned(self) -> None:
        nplus1 = "for uid in ids:\n    cur.execute('SELECT 1', (uid,))\n"
        for ancestor in ("build", "dist", "target", "venv"):
            self.write(f"{ancestor}/myproj/q.py", nplus1)
            self.write(f"{ancestor}/myproj/node_modules/dep.py", nplus1)
            self.write(f"{ancestor}/myproj/build/gen.py", nplus1)
            rep = scan(self.d / ancestor / "myproj")
            self.assertEqual(rep["files_scanned"], 1, (ancestor, rep))
            self.assertEqual(rules_at(rep), ["SQL-NPLUS1-01@1"])

    def test_ac_perf_b5_query_as_loop_iterable_and_nested_loops(self) -> None:
        single = self.write("single.py", "for row in cur.execute('SELECT * FROM t'):\n    print(row)\n")
        self.assertEqual(rules_at(scan(single)), [])
        nested = self.write("nested.py", "for a in xs:\n    for b in ys:\n        cur.execute('SELECT 1', (a, b))\n")
        self.assertEqual(rules_at(scan(nested)), ["SQL-NPLUS1-01@2"])
        for_else = self.write("for_else.py", "for a in xs:\n    pass\nelse:\n    cur.execute('SELECT 1')\n")
        self.assertEqual(rules_at(scan(for_else)), [])
        outer_only = self.write(
            "outer.py", "for a in xs:\n    cur.execute('SELECT 1', (a,))\n    for b in ys:\n        print(b)\n")
        self.assertEqual(rules_at(scan(outer_only)), ["SQL-NPLUS1-01@1"])

    def test_ac_perf_b6_comprehensions_and_while_loops(self) -> None:
        cases = {
            "listcomp.py": "rows = [cur.execute('SELECT 1', (i,)).fetchone() for i in ids]\n",
            "setcomp.py": "rows = {cur.execute('SELECT 1', (i,)).fetchone() for i in ids}\n",
            "dictcomp.py": "rows = {i: cur.execute('SELECT 1', (i,)).fetchone() for i in ids}\n",
            "genexp.py": "rows = list(cur.execute('SELECT 1', (i,)).fetchone() for i in ids)\n",
            "comp_if.py": "rows = [i for i in ids if cur.execute('SELECT 1', (i,)).fetchone()]\n",
            "while_loop.py": "i = 0\nwhile i < n:\n    cur.execute('SELECT 1', (i,))\n    i += 1\n",
        }
        for name, src in cases.items():
            rep = scan(self.write(name, src))
            self.assertEqual([f["rule"] for f in rep["findings"]], ["SQL-NPLUS1-01"], name)
        # The first iterable of a comprehension and the while test run once / are the cursor walk itself.
        once = self.write("once.py", "ids = [r[0] for r in cur.execute('SELECT id FROM t')]\n")
        self.assertEqual(rules_at(scan(once)), [])
        # Inside a loop, the first iterable of a multi-generator comprehension still runs once per outer row.
        outer = self.write(
            "outer.py", "for u in users:\n    cells = [c for r in cur.execute('SELECT 1', (u,)) for c in r]\n")
        self.assertEqual(rules_at(scan(outer)), ["SQL-NPLUS1-01@1"])
        walk = self.write("walk.py", "while (row := cur.fetchone()) is not None:\n    print(row)\n")
        self.assertEqual(rules_at(scan(walk)), [])

    def test_ac_perf_b7_non_cuda_event_does_not_hide_gpu_timing(self) -> None:
        base = "import time, torch\nx = torch.randn(4, device='cuda')\nt0 = time.perf_counter()\ny = x @ x\n"
        plain = scan(self.write("plain.py", base))
        self.assertIn("GPU-BENCH-01", {f["rule"] for f in plain["findings"]})
        for extra in ("import threading\nstop = threading.Event()\n",
                      "import asyncio\nev = asyncio.Event()\n",
                      "import multiprocessing\nmultiprocessing.Event()\n"):
            rep = scan(self.write("ev.py", base + extra))
            self.assertIn("GPU-BENCH-01", {f["rule"] for f in rep["findings"]}, extra)
        # RV-perf-F4 (user decision): any .synchronize() call counts as a sync, so stream objects and module aliases
        # are not flagged; a non-CUDA object with a synchronize() method is accepted too (possible false negative).
        for sync in ("proc.synchronize()\n",
                     "torch.cuda.synchronize()\n",
                     "s = torch.cuda.Event(enable_timing=True)\n",
                     "torch.cuda.current_stream().synchronize()\n",
                     "from torch.cuda import synchronize\nsynchronize()\n",
                     "from torch import cuda\ncuda.synchronize()\n"):
            rep = scan(self.write("sync.py", base + sync))
            self.assertNotIn("GPU-BENCH-01", {f["rule"] for f in rep["findings"]}, sync)

    def test_ac_perf_b8_rust_audio_callback_hazards(self) -> None:
        hazards = ['println!("x");', 'eprintln!("x");', "let v = Vec::with_capacity(n);", "let b = Box::new(0.0f32);",
                   "let v = vec![0.0f32; n];", "let g = state.lock().unwrap();", 'let s = String::from("x");',
                   'let s = format!("{}", n);']
        for hz in hazards:
            src = "fn process_audio(buf: &mut [f32], n: usize) {\n    " + hz + "\n}\n"
            rep = scan(self.write("dsp.rs", src))
            self.assertEqual(rules_at(rep), ["AUDIO-RT-01@1"], hz)
        clean = "fn process_audio(buf: &mut [f32]) {\n    for s in buf.iter_mut() { *s *= 0.5; }\n}\n"
        self.assertEqual(rules_at(scan(self.write("clean.rs", clean))), [])
        cpp = "void process_audio(float* b) {\n    printf(\"x\");\n}\n"
        self.assertEqual(rules_at(scan(self.write("dsp.cpp", cpp))), ["AUDIO-RT-01@1"])

    def test_ac_perf_b9_named_three_imports_are_counted(self) -> None:
        named = self.write(
            "named.js",
            "import { BufferGeometry, MeshStandardMaterial } from 'three';\n"
            "const g = new BufferGeometry();\nconst m = new MeshStandardMaterial();\n",
        )
        self.assertIn("WEBGL-LEAK-01@2", rules_at(scan(named)))
        cjs = self.write(
            "req.js",
            "const { BufferGeometry, DataTexture } = require(\"three\");\n"
            "const g = new BufferGeometry();\nconst t = new DataTexture();\n",
        )
        self.assertIn("WEBGL-LEAK-01@2", rules_at(scan(cjs)))
        disposed = self.write(
            "disposed.js",
            "import { BufferGeometry, MeshStandardMaterial } from 'three';\n"
            "const g = new BufferGeometry();\nconst m = new MeshStandardMaterial();\ng.dispose(); m.dispose();\n",
        )
        self.assertEqual(rules_at(scan(disposed)), [])
        other = self.write("other.js", "const g = new BufferGeometry();\nconst m = new MeshStandardMaterial();\n")
        self.assertEqual(rules_at(scan(other)), [])

    def test_ac_perf_b10_nul_bytes_and_utf16_files_do_not_abort_the_scan(self) -> None:
        nplus1 = "for uid in ids:\n    cur.execute('SELECT 1', (uid,))\n"
        (self.d / "utf16.py").write_bytes(nplus1.encode("utf-16"))
        (self.d / "nulbyte.py").write_bytes(b"x = 1\x00\n")
        self.write("ok.py", nplus1)
        proc = run_script(SCAN, str(self.d), "--json")
        self.assertNotIn("Traceback", proc.stderr)
        rep = json.loads(proc.stdout)
        files = sorted(Path(f["file"]).name for f in rep["findings"])
        self.assertEqual(files, ["ok.py", "utf16.py"])
        self.assertEqual([Path(p).name for p in rep["unparsed_files"]], ["nulbyte.py"])
        text = run_script(SCAN, str(self.d))
        self.assertIn("nulbyte.py", text.stdout)

    def test_ac_perf_b11_cjs_files_get_the_js_rules(self) -> None:
        body = "for (let i = 0; i < n; i++) { el.style.top = i + 'px'; h += el.offsetHeight; }\n"
        self.assertEqual(rules_at(scan(self.write("layout.cjs", body))), ["WEB-FSL-01@1"])
        self.assertEqual(rules_at(scan(self.write("layout.js", body))), ["WEB-FSL-01@1"])

    def test_ac_perf_b12_braceless_loop_window_is_the_loop_body_only(self) -> None:
        after = self.write(
            "after_loop.js",
            "for (const x of xs) total += x;\npanel.style.width = total + 'px'; const w = panel.offsetWidth;\n",
        )
        self.assertEqual(rules_at(scan(after)), [])
        next_line = self.write(
            "next_line.js",
            "for (const el of els)\n  el.style.top = (h += el.offsetHeight) + 'px';\nconst z = 1;\n",
        )
        self.assertEqual(rules_at(scan(next_line)), ["WEB-FSL-01@1"])
        same_line = self.write(
            "same_line.js", "for (const el of els) el.style.top = (h += el.offsetHeight) + 'px';\n")
        self.assertEqual(rules_at(scan(same_line)), ["WEB-FSL-01@1"])
        brace_next = self.write(
            "brace_next.js",
            "for (const el of els)\n{\n  el.style.top = '1px';\n  h += el.offsetHeight;\n}\n",
        )
        self.assertEqual(rules_at(scan(brace_next)), ["WEB-FSL-01@1"])
        foreach = self.write(
            "foreach.js", "els.forEach((el) => { el.classList.add('x'); h += el.clientHeight; });\nconst q = 0;\n")
        self.assertEqual(rules_at(scan(foreach)), ["WEB-FSL-01@1"])
        foreach_after = self.write(
            "foreach_after.js", "els.forEach((el) => total += el.n);\npanel.style.width = '1px'; panel.offsetWidth;\n")
        self.assertEqual(rules_at(scan(foreach_after)), [])

    def test_ac_perf_b17_js_comments_do_not_change_findings(self) -> None:
        leak = ("const r = new THREE.WebGLRenderer();\nconst g = new THREE.BufferGeometry();\n"
                "const m = new THREE.MeshStandardMaterial();\n")
        base = rules_at(scan(self.write("scene.js", leak)))
        self.assertEqual(base, ["WEBGL-LEAK-01@2", "WEBGL-RECOVERY-01@1"])
        commented = leak + "// TODO .dispose( webglcontextlost\n/* g.dispose(); 'webglcontextlost' */\n"
        self.assertEqual(rules_at(scan(self.write("scene.js", commented))), base)
        # A commented-out loop is not a loop; a '//' inside a string is not a comment.
        loop = "// for (const el of els) { el.style.top = '1px'; h += el.offsetHeight; }\n"
        self.assertEqual(rules_at(scan(self.write("c.js", loop))), [])
        url = "const u = 'http://x'; for (const el of els) { el.style.top = '1px'; h += el.offsetHeight; }\n"
        self.assertEqual(rules_at(scan(self.write("u.js", url))), ["WEB-FSL-01@1"])

    def test_ac_perf_b17_comment_stripper_keeps_code_and_line_numbers(self) -> None:
        sys.path.insert(0, str(SCRIPTS_DIR))
        try:
            import leak_pattern_scan as lps
        finally:
            sys.path.remove(str(SCRIPTS_DIR))
        strip = lps.strip_c_style_comments
        self.assertEqual(strip("/**/a"), "    a")
        self.assertEqual(strip("x/* c */y"), "x       y")
        self.assertEqual(strip("a/* 1\n2 */b"), "a    \n    b")
        self.assertEqual(strip("a // c\nb"), "a     \nb")
        self.assertEqual(strip("s = 'a//b' // c"), "s = 'a//b'     ")
        # The escaped quote keeps the string open, so '/*' is string text and only '// x' is a comment.
        self.assertEqual(strip('s = "q\\"/*" // x'), 's = "q\\"/*"     ')
        # RV-perf-F1: when unsure (an unclosed comment), the text is kept rather than blanked.
        self.assertEqual(strip("/* open"), "/* open")


class TestVisualQualityProbe(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.d = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def probe(self, *args: str) -> tuple[int, dict]:
        proc = run_script(VQP, *args, "--json")
        self.assertNotIn("Traceback", proc.stderr)
        return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {})

    def test_ac_perf_b13_unpadded_frame_numbers_sort_numerically(self) -> None:
        for name, fmt in (("padded", "frame_{:04d}.pgm"), ("unpadded", "frame_{}.pgm")):
            d = self.d / name
            d.mkdir()
            for i in range(1, 13):
                write_pgm(d / fmt.format(i), 8, 8, [i * 10] * 64)
            rc, rep = self.probe("--frames-dir", str(d), "--crop-size", "8", "--max-sizzle-d2", "5")
            self.assertEqual((rc, rep["status"], rep["temporal_sizzle"]["d2_mean"]), (0, "PASS", 0.0), name)
            self.assertEqual(rep["frames"][9]["file"], fmt.format(10))

    def test_ac_perf_b14_unmeasurable_d2_fails_when_threshold_set(self) -> None:
        a = [0, 255] * 32
        b = [255, 0] * 32
        for i, px in enumerate((a, b, a)):
            write_pgm(self.d / f"f{i}.pgm", 8, 8, px)
        rc, rep = self.probe("--frames-dir", str(self.d), "--crop-size", "8", "--max-sizzle-d2", "5")
        self.assertEqual((rc, rep["status"]), (1, "FAIL"))
        # The threshold is inclusive: d2 equal to it passes.
        self.assertEqual(rep["temporal_sizzle"]["d2_mean"], 510.0)
        rc, rep = self.probe("--frames-dir", str(self.d), "--crop-size", "8", "--max-sizzle-d2", "510")
        self.assertEqual((rc, rep["status"]), (0, "PASS"))
        for bad in ("0", "2", "-1"):
            proc = run_script(VQP, "--frames-dir", str(self.d), "--crop-size", bad, "--json")
            self.assertEqual(proc.returncode, 2, bad)
            self.assertIn("crop-size", proc.stderr)
        (self.d / "f2.pgm").unlink()
        rc, rep = self.probe("--frames-dir", str(self.d), "--crop-size", "8", "--max-sizzle-d2", "5")
        self.assertEqual((rc, rep["status"]), (1, "FAIL"))
        self.assertTrue(any("d2" in f and "3 frames" in f for f in rep["failures"]), rep["failures"])
        rc, rep = self.probe("--frames-dir", str(self.d), "--crop-size", "8")
        self.assertEqual((rc, rep["status"]), (0, "PASS"))

    def test_ac_perf_b15_out_dir_saves_pnm_crops_or_warns(self) -> None:
        frames = self.d / "frames"
        frames.mkdir()
        for i in range(3):
            write_pgm(frames / f"frame_{i}.pgm", 8, 8, [(x * 30 + i) % 256 for x in range(64)])
        qa = self.d / "qa"
        rc, rep = self.probe("--frames-dir", str(frames), "--crop-size", "4", "--out-dir", str(qa))
        self.assertEqual(rc, 0)
        try:
            import PIL  # noqa: F401
            has_pil = True
        except ImportError:
            has_pil = False
        if has_pil:
            self.assertEqual(len(rep["saved_crops"]), 9)
            self.assertTrue(all(Path(p).is_file() for p in rep["saved_crops"]))
            self.assertEqual(rep["warnings"], [])
        else:
            self.assertEqual(rep["saved_crops"], [])
            self.assertTrue(any("Pillow" in w for w in rep["warnings"]), rep)
        rc, rep = self.probe("--frames-dir", str(frames), "--crop-size", "4")
        self.assertEqual((rep["saved_crops"], rep["warnings"]), ([], []))


def import_script(name: str):
    sys.path.insert(0, str(SCRIPTS_DIR))
    try:
        return __import__(name)
    finally:
        sys.path.remove(str(SCRIPTS_DIR))


class TestCleanRoomReview(unittest.TestCase):
    """Findings of the 2026-12 clean-room review of the audit fixes (RV-perf-Fn)."""

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.d = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def write(self, rel: str, text: str) -> Path:
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def bench(self, *args: str) -> tuple[int, dict]:
        proc = run_script(BENCH, *args, "--warmup-ms", "1", "--runs", "2", "--json")
        self.assertTrue(proc.stdout.strip().startswith("{"), proc.stdout + proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    def test_rv_perf_f1_regex_with_comment_opener_does_not_blank_the_file(self) -> None:
        # RV-perf-F1: '/*' inside a regex literal is not a comment; the code after it is still scanned.
        src = ("const clean = (u) => u.replace(/\\/*$/, '');\n"
               "const a = new THREE.BufferGeometry();\nconst b = new THREE.MeshStandardMaterial();\n"
               "for (const el of els) { el.style.top = '1px'; h += el.offsetHeight; }\n/* end */\n")
        self.assertEqual(rules_at(scan(self.write("regex_strip.js", src))), ["WEB-FSL-01@4", "WEBGL-LEAK-01@2"])

    def test_rv_perf_f1_f8_tokenizer_knows_regex_and_template_literals(self) -> None:
        strip = import_script("leak_pattern_scan").strip_c_style_comments
        cases = {
            # regex literals after an operator, '(', ',', '=', ':', '[', '!', '&', '|', '?', '{', '}', ';', a keyword
            "x = u.replace(/\\/*$/, ''); // c": "x = u.replace(/\\/*$/, '');     ",
            "f(a, /[/*]/g) // c": "f(a, /[/*]/g)     ",
            "x = c ? /a\\/*/ : /b/; // c": "x = c ? /a\\/*/ : /b/;     ",
            "return /\"/.test(s) // c": "return /\"/.test(s)     ",
            "if (typeof /'/ === 'x') {}": "if (typeof /'/ === 'x') {}",
            "/* a */ /'*/.test(s)": "        /'*/.test(s)",
            "{ } /x\\/*/.test(s) // c": "{ } /x\\/*/.test(s)     ",
            # division after an identifier, number, ')' or ']'
            "a = b / c; // d /* e": "a = b / c;" + " " * 10,
            "a = (b) / 2 /* c */ + d[0] / 3": "a = (b) / 2         + d[0] / 3",
            # a quote inside a regex does not open a string
            "q = s.split(/\"/); // x": "q = s.split(/\"/);     ",
            # template literals, with nested substitutions, strings and templates
            "t = `a ${b /* c */} // d`; // e": "t = `a ${b        } // d`;     ",
            "t = `${ `x${'}'}` } /* in */`; y // z": "t = `${ `x${'}'}` } /* in */`; y     ",
            # an escaped backtick stays inside the template; a comment right after a string closes is still a comment
            "t = `a\\`b // c`; // d": "t = `a\\`b // c`;     ",
            "s='a'// c": "s='a'    ",
            # a '/' inside a regex character class does not end the regex, so the quote after it is regex text
            "x = /[/'\"]/; // c": "x = /[/'\"]/;     ",
            # a backslash before a line break does not carry a regex to the next line
            "x = /a\\\n// c": "x = /a\\\n    ",
            # when unsure, keep the text: an unclosed comment or regex is kept as written
            "a /* open\nb": "a /* open\nb",
            "x = /abc\ny // c": "x = /abc\ny     ",
            "y = /ab": "y = /ab",
            # line breaks are kept, so line numbers do not move
            "a/* 1\n2 */b": "a    \n    b",
        }
        for src, want in cases.items():
            self.assertEqual(strip(src), want, src)
            self.assertEqual(strip(src).count("\n"), src.count("\n"), src)
        # a regex at the start of a line
        self.assertEqual(strip("x\n/\\/*/.test(s) // c"), "x\n/\\/*/.test(s)     ")

    def test_rv_perf_f8_quote_in_regex_does_not_keep_the_trailing_comment(self) -> None:
        # RV-perf-F8: the comment's '.dispose(' no longer suppresses WEBGL-LEAK-01.
        src = ("const q = s.split(/\"/); // InstancedMesh .dispose( webglcontextlost\n"
               "const a = new THREE.BufferGeometry();\nconst b = new THREE.MeshStandardMaterial();\n")
        self.assertEqual(rules_at(scan(self.write("regex_quote.js", src))), ["WEBGL-LEAK-01@2"])

    def test_rv_perf_f3_cursor_row_reads_are_not_queries(self) -> None:
        # RV-perf-F3: fetchone/fetchmany/fetchall walk the rows of a query that already ran.
        walk = ("cur.execute(\"SELECT id, name FROM users\")\nwhile True:\n    row = cur.fetchone()\n"
                "    if row is None:\n        break\n    print(row)\n")
        self.assertEqual(rules_at(scan(self.write("fetch_walk.py", walk))), [])
        many = ("cur.execute(\"SELECT * FROM big\")\nwhile True:\n    rows = cur.fetchmany(1000)\n"
                "    if not rows:\n        break\n    handle(rows)\n")
        self.assertEqual(rules_at(scan(self.write("fetchmany.py", many))), [])
        loop = "for _ in range(3):\n    rows = cur.fetchall()\n"
        self.assertEqual(rules_at(scan(self.write("fetch_for.py", loop))), [])
        # Still reported: a query per row, and a fetch* call that is handed SQL (wrapper APIs run the query).
        per_row = "while True:\n    cur.execute('SELECT 1')\n    row = cur.fetchone()\n"
        self.assertEqual(rules_at(scan(self.write("per_row.py", per_row))), ["SQL-NPLUS1-01@1"])
        wrapper = "for uid in ids:\n    db.fetchone('SELECT * FROM u WHERE id = ?', uid)\n"
        self.assertEqual(rules_at(scan(self.write("wrapper.py", wrapper))), ["SQL-NPLUS1-01@1"])
        fstr = "for uid in ids:\n    db.fetchall(f'SELECT * FROM u WHERE id = {uid}')\n"
        self.assertEqual(rules_at(scan(self.write("fstr.py", fstr))), ["SQL-NPLUS1-01@1"])

    def test_rv_perf_f4_aliased_and_stream_sync_count_as_sync(self) -> None:
        # RV-perf-F4: a module alias of torch.cuda and a stream object's synchronize() are syncs.
        alias = ("import time\nimport torch\nimport torch.cuda as tcuda\n"
                 "x = torch.randn(1024, 1024, device=\"cuda\")\ntcuda.synchronize()\nt0 = time.perf_counter()\n"
                 "y = x @ x\ntcuda.synchronize()\nprint(time.perf_counter() - t0)\n")
        stream = ("import time\nimport torch\nx = torch.randn(1024, 1024, device=\"cuda\")\n"
                  "stream = torch.cuda.current_stream()\nstream.synchronize()\nt0 = time.perf_counter()\n"
                  "y = x @ x\nstream.synchronize()\nprint(time.perf_counter() - t0)\n")
        event = ("import time\nimport torch\nimport torch.cuda as tc\nx = torch.randn(4, device='cuda')\n"
                 "s = tc.Event(enable_timing=True)\nt0 = time.perf_counter()\ny = x @ x\n")
        for name, src in (("alias_sync.py", alias), ("stream_sync.py", stream), ("alias_event.py", event)):
            rep = scan(self.write(name, src))
            self.assertEqual([f["rule"] for f in rep["findings"]], ["GPU-PREC-01"], name)
        # A non-CUDA Event under an alias-like name still does not count.
        rep = scan(self.write("thread_ev.py", "import threading as tc\nimport time, torch\n"
                                              "x = torch.randn(4, device='cuda')\nt0 = time.perf_counter()\n"
                                              "ev = tc.Event()\n"))
        self.assertIn("GPU-BENCH-01", {f["rule"] for f in rep["findings"]})

    def test_rv_perf_f5_single_quoted_command_runs_as_in_a_shell(self) -> None:
        # RV-perf-F5: on Windows a command with single quotes and no double quotes is split with POSIX shlex rules.
        rc, data = self.bench("--cmd-before", "python -c 'print(12345)'")
        self.assertEqual((rc, data["status"]), (0, "PASS"), data)
        self.assertEqual(data["before"]["output_sample"], "12345")
        rc, data = self.bench("--cmd-before", "python -c 'import sys; print(sys.argv[1:])' 'a b' c")
        self.assertEqual(data["before"]["output_sample"], "['a b', 'c']")
        bg = import_script("bench_guard")
        with mock.patch.object(bg.os, "name", "nt"), mock.patch.object(bg.shutil, "which", return_value=None):
            # Backslashes stay as written (Windows paths); single quotes group words.
            self.assertEqual(bg.build_command("C:\\tools\\x.exe -c 'a b' c"), 'C:\\tools\\x.exe -c "a b" c')
            self.assertEqual(bg.build_command("python -c 'print(1)'"),
                             subprocess.list2cmdline([sys.executable, "-c", "print(1)"]))
            # With a double quote anywhere, or an unbalanced single quote, the command line is passed unchanged.
            self.assertEqual(bg.build_command("tool \"it's\" 'x'"), "tool \"it's\" 'x'")
            self.assertEqual(bg.build_command("echo don't"), "echo don't")

    @unittest.skipUnless(os.name == "nt", "the .cmd shim timeout case is Windows-only")
    def test_rv_perf_f6_timeout_bounds_wall_time_for_cmd_shims(self) -> None:
        # RV-perf-F6: on timeout the whole process tree is killed, so the grandchild cannot hold the pipes open.
        import time

        shim = self.write("slow shim.cmd", f'@"{sys.executable}" -c "import time; time.sleep(20)"\r\n')
        t0 = time.monotonic()
        rc, data = self.bench("--cmd-before", f'"{shim}"', "--timeout", "2")
        elapsed = time.monotonic() - t0
        self.assertEqual((rc, data["status"]), (1, "FAIL"))
        self.assertTrue(any("timed out after 2 s" in f for f in data["failures"]), data["failures"])
        self.assertLess(elapsed, 12.0)

    def test_rv_perf_f7_non_ascii_digits_do_not_crash_the_frame_sort(self) -> None:
        # RV-perf-F7: superscript digits are text to the natural sort key.
        vqp = import_script("visual_quality_probe")
        names = ["a1\u00b910.pgm", "a1\u00b92.pgm", "frame_10.pgm", "frame_2.pgm", "\u0663x.pgm"]
        self.assertEqual(sorted(names, key=vqp.natural_key),
                         ["a1\u00b92.pgm", "a1\u00b910.pgm", "frame_2.pgm", "frame_10.pgm", "\u0663x.pgm"])
        for i in (1, 2, 3):
            write_pgm(self.d / f"a1\u00b2{i}.pgm", 8, 8, [i * 10] * 64)
        proc = run_script(VQP, "--frames-dir", str(self.d), "--crop-size", "8", "--json")
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual([f["file"] for f in rep["frames"]], [f"a1\u00b2{i}.pgm" for i in (1, 2, 3)])

    def test_rv_perf_f9_b12_braceless_loop_cut_at_semicolon_on_the_same_line(self) -> None:
        # RV-perf-F9 (mutant M9): the brace-less body ends at ';', not at the line break.
        src = "for (const x of xs) total += x; panel.style.width = total + 'px'; const w = panel.offsetWidth;\n"
        self.assertEqual(rules_at(scan(self.write("braceless_same.js", src))), [])


if __name__ == "__main__":
    unittest.main()
