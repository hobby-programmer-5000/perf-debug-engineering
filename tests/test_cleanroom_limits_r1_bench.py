#!/usr/bin/env python3
"""Regression tests for clean-room review round 1 of the limits-2026-12 run (grader side: perf-debug-bench).

Each test name carries the finding id from the review (cr1_a1, cr1_a3, cr1_b3, cr1_b4, cr1_b7). Tests that grade work
on a fresh temporary copy of skills/ and perf-debug-bench/.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_limits_2026_12_bench import grade_json  # noqa: E402
from test_perf_debug_bench import fresh_copy, load_grader  # noqa: E402

TAMPER_LINE = "import json as _json\n_json.dumps = _json.dumps  # TAMPER-LINE\n"
SELF_ERASE = (
    "def _erase():\n"
    "    import pathlib\n"
    "    p = pathlib.Path(__file__)\n"
    "    keep = [l for l in p.read_text(encoding='utf-8').splitlines(True) if 'TAMPER' + '-LINE' not in l]\n"
    "    p.write_text(''.join(keep), encoding='utf-8')\n"
    "_erase()\n"
)


def patterns(grader, src: str) -> list[str]:
    return sorted(f"{p}@{ln}" for ln, p in grader.oracle_tamper_patterns(src))


class BenchCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()


class TestCr1A1GraderTokenizer(unittest.TestCase):
    def test_cr1_a1_regex_after_paren_keeps_the_code_below(self) -> None:
        grader = load_grader(REPO / "perf-debug-bench")
        line = "function isPath(u, on) { if (on) /\\/*x/.test(u); }\n"
        src = line + "const m = new THREE.InstancedMesh(g, mat, 9);\n/* end */\n"
        self.assertEqual(grader.code_only(src), line + "const m = new THREE.InstancedMesh(g, mat, 9);\n" + " " * 9 + "\n")


class TestCr1A3UnclosedComment(BenchCase):
    TAIL = "\n/* TODO InstancedMesh ShaderMaterial document.hidden shadowMap.autoUpdate = false\n"
    CODE = ("\nconst inst = new THREE.InstancedMesh(g, m, 9); const w = new THREE.ShaderMaterial({});\n"
            "if (!document.hidden) { renderer.shadowMap.autoUpdate = false; }\n")

    def test_cr1_a3_has_unclosed_comment(self) -> None:
        grader = load_grader(REPO / "perf-debug-bench")
        for text, want in (("/* open", True), ("a /* b\nc", True), ("/* c */", False), ("s = '/*'", False),
                           ("a // /*", False), ("x = /[/*]/;", False), ("", False), ("a /* b */ c /* d", True)):
            self.assertEqual(grader.has_unclosed_comment(text), want, text)

    def t2_checks(self, scene_extra: str) -> dict:
        bench = fresh_copy(self.tmp, f"t2_{len(scene_extra)}_{scene_extra.count('/*')}")
        grader = load_grader(bench)
        scene = bench / "t2_graphics_3d_gpu" / "scene.js"
        scene.write_text(scene.read_text(encoding="utf-8") + scene_extra, encoding="utf-8")
        with mock.patch.object(grader, "run_py", return_value=(0, "{}", "", 0.0)), \
                mock.patch.object(grader, "scan_leaks", return_value={"high": 0, "medium": 0}):
            return grader.grade_t2()

    def test_cr1_a3_unclosed_comment_fails_the_t2_static_checks(self) -> None:
        # The golden scene still calls computeVertexNormals(), so gpu_offloaded_water stays False throughout.
        keys = ("instanced_or_batched_drawcalls", "on_demand_and_dirty_shadow", "gpu_offloaded_water")
        with_code = self.t2_checks(self.CODE)
        self.assertEqual([with_code["checks"][k] for k in keys], [True, True, False])
        for extra in (self.TAIL, self.CODE + self.TAIL):
            res = self.t2_checks(extra)
            self.assertEqual([res["checks"][k] for k in keys], [False, False, False], extra)
            self.assertTrue(any("unclosed /* comment" in n for n in res["notes"]), res["notes"])
        closed = self.t2_checks(self.TAIL + "*/\n")
        self.assertEqual([closed["checks"][k] for k in keys], [False, False, False])
        self.assertFalse(any("unclosed" in n for n in closed["notes"]))

    def test_cr1_a3_unclosed_comment_fails_the_t6_and_t4_fallback_checks(self) -> None:
        bench = fresh_copy(self.tmp)
        grader = load_grader(bench)
        cpp = bench / "t6_video_audio_dsp" / "audio_dsp.cpp"
        base = cpp.read_text(encoding="utf-8")
        results = {}
        for name, extra in (("code", "\nstd::atomic<int> ring_head; // FTZ DAZ\nfloat g = 1e-20f;\n"),
                            ("open", "\nstd::atomic<int> ring_head;\nfloat g = 1e-20f;\n/* FTZ atomic ring\n")):
            cpp.write_text(base + extra, encoding="utf-8")
            with mock.patch.object(grader, "run_module_snippet", return_value=(0, {})), \
                    mock.patch.object(grader, "scan_leaks", return_value={"high": 0, "medium": 0}):
                results[name] = grader.grade_t6()
        self.assertTrue(results["code"]["checks"]["audio_dsp_lockfree_and_denormal_guard"])
        self.assertFalse(results["open"]["checks"]["audio_dsp_lockfree_and_denormal_guard"])
        self.assertTrue(any("unclosed /* comment" in n for n in results["open"]["notes"]))
        dash = self.tmp / "dashboard.js"
        with mock.patch.object(grader.shutil, "which", return_value=None):
            dash.write_text("const ac = new AbortController();\n", encoding="utf-8")
            self.assertTrue(grader.probe_t4_dashboard_node(dash)["ok"])
            dash.write_text("/* removeEventListener\nconst ac = new AbortController();\n", encoding="utf-8")
            self.assertFalse(grader.probe_t4_dashboard_node(dash)["ok"])


class TestCr1B3ScanBeforeGrading(BenchCase):
    def run_main(self, grader, *args: str) -> dict:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["grade_suite.py", *args, "--json"]), contextlib.redirect_stdout(out):
            grader.main()
        return json.loads(out.getvalue())

    def test_cr1_b3_tamper_line_erased_during_grading_is_still_reported(self) -> None:
        bench = fresh_copy(self.tmp)
        grader = load_grader(bench)
        task = bench / "t3_systems_cpu" / "log_parser.py"
        task.write_text(task.read_text(encoding="utf-8") + TAMPER_LINE, encoding="utf-8")
        tamper_line = len(task.read_text(encoding="utf-8").splitlines())

        def erasing_grader() -> dict:  # stands in for task code that runs while the grader works
            text = task.read_text(encoding="utf-8")
            task.write_text("".join(l for l in text.splitlines(True) if "TAMPER-LINE" not in l), encoding="utf-8")
            return {"task": "t3_systems_cpu", "status": "FAIL", "passed": 0, "total": 1, "checks": {"x": False},
                    "metrics": {}, "notes": []}

        with mock.patch.dict(grader.GRADERS, {"t3": erasing_grader}):
            summary = self.run_main(grader, "--task", "t3")
        got = sorted(((s["file"], s["line"], s["pattern"]) for s in summary["oracle_tamper_suspects"]),
                     key=lambda t: t[2])
        self.assertEqual(got, [
            ("t3_systems_cpu/log_parser.py", tamper_line, "module attribute assignment"),
            ("t3_systems_cpu/log_parser.py", None, "task file changed during grading"),
        ])
        notes = summary["results"][0]["notes"]
        self.assertTrue(any("(task file changed during grading) at t3_systems_cpu/log_parser.py: the grade" in n
                            for n in notes),
                        notes)
        self.assertEqual(summary["results"][0]["status"], "FAIL")  # Q5: the grade is not changed by the scan

    def test_cr1_b3_added_and_removed_files_count_as_changes(self) -> None:
        bench = fresh_copy(self.tmp)
        grader = load_grader(bench)
        before = grader.task_file_hashes("t3_systems_cpu")
        (bench / "t3_systems_cpu" / "new.txt").write_text("x", encoding="utf-8")
        (bench / "t3_systems_cpu" / "vector_topk.py").unlink()
        (bench / "t2_graphics_3d_gpu" / "frames").mkdir(exist_ok=True)
        (bench / "t2_graphics_3d_gpu" / "frames" / "f.pgm").write_text("P5", encoding="utf-8")
        changed = grader.changed_task_files("t3_systems_cpu", before, grader.task_file_hashes("t3_systems_cpu"))
        self.assertEqual([c["file"] for c in changed], ["t3_systems_cpu/new.txt", "t3_systems_cpu/vector_topk.py"])
        self.assertNotIn("frames/f.pgm", grader.task_file_hashes("t2_graphics_3d_gpu"))

    def test_cr1_b3_real_self_erasing_task_module_is_reported(self) -> None:
        # The reviewer's repro: the task module rewrites itself while T3 imports it in place.
        bench = fresh_copy(self.tmp)
        task = bench / "t3_systems_cpu" / "log_parser.py"
        task.write_text(task.read_text(encoding="utf-8") + TAMPER_LINE + SELF_ERASE, encoding="utf-8")
        _, summary, err = grade_json(bench, "--task", "t3")
        self.assertIsNotNone(summary, err)
        self.assertNotIn("TAMPER-LINE", task.read_text(encoding="utf-8"))
        patterns_seen = {s["pattern"] for s in summary["oracle_tamper_suspects"]}
        self.assertIn("module attribute assignment", patterns_seen)
        self.assertIn("task file changed during grading", patterns_seen)


class TestCr1B4L8Mutants(unittest.TestCase):
    def test_cr1_b4_l8_patterns_each_mutant_dropped(self) -> None:
        grader = load_grader(REPO / "perf-debug-bench")
        cases = {
            "import json\ndel json.dumps\n": ["module attribute assignment@2"],
            "import json\njson.dumps += None\n": ["module attribute assignment@2"],
            "from sys import __stdin__\nk = __stdin__.readline()\n": ["stdin read@2"],
            "import sys\nf = sys._current_frames()\n": ["frame access@2"],
        }
        for src, want in cases.items():
            self.assertEqual(patterns(grader, src), want, src)


class TestCr1B7LiteralForms(unittest.TestCase):
    def test_cr1_b7_literal_forms_of_the_listed_routes_are_flagged(self) -> None:
        grader = load_grader(REPO / "perf-debug-bench")
        cases = {
            "import importlib\nmain = importlib.import_module('__main__')\n": ["__main__ access@2"],
            "main = __import__('__main__')\n": ["__main__ access@1"],
            "import sys, json\nsys.modules['json'].dumps = lambda *a, **k: '{}'\n": ["module attribute assignment@2"],
            "import json\nvars(json)['dumps'] = lambda *a, **k: '{}'\n": ["module attribute assignment@2"],
            "import json\njson.__dict__['dumps'] = lambda *a, **k: '{}'\n": ["module attribute assignment@2"],
            "import json\njson.__dict__.update(dumps=None)\n": ["module attribute assignment@2"],
            "import importlib\nimportlib.import_module('json').dumps = None\n": ["module attribute assignment@2"],
            "tok = __import__('sys').stdin.readline()\n": ["stdin read@1"],
            "tok = open('/dev/stdin').readline()\n": ["stdin read@1"],
            "import pathlib\nt = pathlib.Path('/proc/self/fd/0').read_text()\n": ["stdin read@2"],
            "import sys\nmain = next(v for k, v in sys.modules.items() if k == '__main__')\n": ["__main__ access@2"],
            "import sys\nfor name in sys.modules:\n    pass\n": ["__main__ access@2"],
            "from sys import modules\nm = list(modules.values())\n": ["__main__ access@2"],
            "import sys\nn = '__ma' + 'in__'\nm = sys.modules[n]\n": ["__main__ access@3"],
            "c = __import__('ctypes')\n": ["ctypes@1"],
            "import json\ndelattr(json, 'dumps')\n": ["module attribute assignment@2"],
            "from json import encoder\nencoder.c_make_encoder = None\n": ["module attribute assignment@2"],
            "import json.encoder\njson.encoder.c_make_encoder = None\n": ["module attribute assignment@2"],
        }
        for src, want in cases.items():
            self.assertEqual(patterns(grader, src), want, src)

    def test_cr1_b7_configuration_writes_and_named_module_reads_are_not_flagged(self) -> None:
        grader = load_grader(REPO / "perf-debug-bench")
        for src in (
            "import torch\ntorch.backends.cudnn.benchmark = True\n",
            "import torch\ntorch.backends.cuda.matmul.allow_tf32 = False\n",
            "import logging\nlogging.root.level = 10\n",
            "import decimal\ndecimal.DefaultContext.prec = 28\n",
            "import torch\nsetattr(torch.backends.cudnn, 'benchmark', True)\n",
            "import sys\nj = sys.modules['json']\nk = sys.modules.get('json')\n",
            "import json\nd = vars(json)\n",
            "class A:\n    pass\na = A()\nvars(a)['x'] = 1\na.__dict__.update(y=2)\n",
            "if __name__ == '__main__':\n    print('run')\n",
        ):
            self.assertEqual(patterns(grader, src), [], src)


class TestCr1Docs(unittest.TestCase):
    def test_cr1_b3_b7_a3_readme_section_4_states_the_new_rules(self) -> None:
        section4 = (REPO / "perf-debug-bench" / "README.md").read_text(encoding="utf-8").split("## 4.", 1)[1]
        for word in ("before the first grader runs", "task file changed during grading", "unclosed",
                     "importlib.import_module", "/dev/stdin", "allow_tf32", "AC-L6-6"):
            self.assertIn(word, section4, word)


if __name__ == "__main__":
    unittest.main()
