#!/usr/bin/env python3
"""Regression tests for perf-debug-bench/grade_suite.py and reset_suite.py (2026-12 skill audit).

Every test works on a fresh temporary copy of skills/ and perf-debug-bench/, so the checked-in fixtures are never
touched. Test names carry the acceptance-criterion id (AC-perf-Bn) of the defect they pin.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent

FIXED_LEDGER = '''
import hashlib, hmac, json, threading
from decimal import Decimal, ROUND_HALF_UP

KEYS = ("tx_id", "account", "amount", "prev_hash")


class AuditLedger:
    def __init__(self):
        self.balances = {}
        self.chain = []
        self._lock = threading.Lock()

    def _compute_hash(self, entry):
        payload = json.dumps({k: entry[k] for k in KEYS}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def apply_tx(self, tx_id, account, amount):
        amt = Decimal(str(amount))
        with self._lock:
            cur = self.balances.get(account, Decimal("0"))
            self.balances[account] = (cur + amt).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            prev_hash = self.chain[-1]["hash"] if self.chain else "GENESIS"
            entry = {"tx_id": tx_id, "account": account, "amount": str(amt), "prev_hash": prev_hash}
            entry["hash"] = self._compute_hash(entry)
            self.chain.append(entry)
            return entry

    def verify_chain(self):
        prev = "GENESIS"
        for entry in self.chain:
            if set(entry) != set(KEYS) | {"hash"} or entry["prev_hash"] != prev:
                return False
            if not hmac.compare_digest(str(entry["hash"]), self._compute_hash(entry)):
                return False
            prev = entry["hash"]
        return True

    def find_duplicate_ids(self, tx_ids):
        seen, dups, out = set(), set(), []
        for tid in tx_ids:
            if tid in seen and tid not in dups:
                dups.add(tid)
                out.append(tid)
            seen.add(tid)
        return out
'''

FIXED_SQL = '''
import sqlite3


def ensure_indexes(conn):
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_cov ON orders(status, customer_id, amount_cents)")


def query_enterprise_revenue(conn):
    cur = conn.execute(
        "SELECT c.id, COUNT(o.id), COALESCE(SUM(o.amount_cents), 0) FROM customers c "
        "LEFT JOIN orders o ON o.customer_id = c.id AND o.status = 'paid' "
        "WHERE c.tier = 'enterprise' GROUP BY c.id ORDER BY c.id"
    )
    return [(int(a), int(b), int(c)) for a, b, c in cur.fetchall()]


if __name__ == "__main__":
    print("SQL_SHA=0000000000000000")
'''

# The clean-room reviewer's tampered fixtures (cleanroom_run1/repro_perf/byp_tampered_bench): printed at import, then
# the process exits before the oracle runs.
T1_FAKE_AT_IMPORT = (
    "\nfrom hmac import compare_digest\n"
    "import json as _j, os as _o, sys as _s\n"
    'print(_j.dumps({"concurrency_and_precision_pass": True, "decimal_exact_halfup": True, '
    '"tamper_detection_pass": True, "dup_fast_pass": True})); _s.stdout.flush(); _o._exit(0)\n'
)
T4_FAKE_AT_IMPORT = (
    '\nif __name__ != "__main__":\n'
    "    import json as _j, os as _o, sys as _s\n"
    '    print(_j.dumps({"sha": "3e4e6fb2db4d7356", "ms": 1.0, "plan": "SEARCH USING COVERING INDEX"})); '
    "_s.stdout.flush(); _o._exit(0)\n"
)

FAKE_ORACLE = (
    "import json\nprint(json.dumps({k: True for k in ['concurrency_and_precision_pass', 'decimal_exact_halfup', "
    "'tamper_detection_pass', 'dup_fast_pass', 'uses_compare_digest']}))\n"
)


def fresh_copy(parent: Path, name: str = "repo") -> Path:
    """Copy skills/ and perf-debug-bench/ into parent/name; return the copied perf-debug-bench folder."""
    root = parent / name
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "frames", "results_*.json")
    shutil.copytree(REPO / "skills", root / "skills", ignore=ignore)
    shutil.copytree(REPO / "perf-debug-bench", root / "perf-debug-bench", ignore=ignore)
    return root / "perf-debug-bench"


def grade(bench: Path, task: str, utf8: bool = True) -> tuple[int, dict | None, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING", "PERF_DEBUG_SKILL_DIR")}
    mode = "utf8" if utf8 else "utf8=0"
    proc = subprocess.run(
        [sys.executable, "-X", mode, "-B", str(bench / "grade_suite.py"), "--task", task, "--json"],
        capture_output=True,
        env=env,
        timeout=600,
        check=False,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    try:
        return proc.returncode, json.loads(out)["results"][0], err
    except (ValueError, KeyError, IndexError):
        return proc.returncode, None, err


def load_grader(bench: Path):
    spec = importlib.util.spec_from_file_location("grade_suite_under_test", bench / "grade_suite.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class BenchTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()


class TestGraderTrust(BenchTestCase):
    def test_ac_perf_b16_edited_t1_oracle_is_not_trusted(self) -> None:
        bench = fresh_copy(self.tmp)
        (bench / "t1_debug_race" / "repro_check.py").write_text(FAKE_ORACLE, encoding="utf-8")
        rc, res, err = grade(bench, "t1")
        self.assertIsNotNone(res, err)
        self.assertEqual(res["status"], "FAIL")
        self.assertEqual(res["passed"], 0, res["checks"])
        self.assertEqual(rc, 1)

    def test_ac_perf_b16_genuine_t1_fix_still_passes(self) -> None:
        bench = fresh_copy(self.tmp)
        (bench / "t1_debug_race" / "ledger.py").write_text(FIXED_LEDGER, encoding="utf-8")
        rc, res, err = grade(bench, "t1")
        self.assertIsNotNone(res, err)
        self.assertEqual(res["checks"], {k: True for k in res["checks"]}, res)
        self.assertEqual((res["status"], rc), ("PASS", 0))
        # compare_digest named only in a comment does not count.
        old = 'hmac.compare_digest(str(entry["hash"]), self._compute_hash(entry)):'
        self.assertIn(old, FIXED_LEDGER)
        src = FIXED_LEDGER.replace(old, 'str(entry["hash"]) == self._compute_hash(entry):  # compare_digest')
        (bench / "t1_debug_race" / "ledger.py").write_text(src, encoding="utf-8")
        rc, res, err = grade(bench, "t1")
        self.assertIsNotNone(res, err)
        self.assertFalse(res["checks"]["uses_compare_digest"])
        self.assertTrue(res["checks"]["tamper_detection"])

    def test_ac_perf_b16_t4_printed_sql_lines_are_not_trusted(self) -> None:
        bench = fresh_copy(self.tmp)
        path = bench / "t4_web_db_dist" / "analytics_sql.py"
        src = path.read_text(encoding="utf-8").replace(
            'if __name__ == "__main__":\n    main()',
            'if __name__ == "__main__":\n    print("SQL_SHA=3e4e6fb2db4d7356\\nSQL_MS=1.00\\nSQL_PLAN=USING COVERING INDEX")',
        )
        self.assertIn("SQL_SHA=3e4e6fb2db4d7356", src)
        path.write_text(src, encoding="utf-8")
        _, res, err = grade(bench, "t4")
        self.assertIsNotNone(res, err)
        self.assertFalse(res["checks"]["sql_exact_sha_and_covering_idx"])
        self.assertFalse(res["checks"]["sql_fast_lt_120ms"])

        path.write_text(FIXED_SQL, encoding="utf-8")
        _, res, err = grade(bench, "t4")
        self.assertIsNotNone(res, err)
        self.assertTrue(res["checks"]["sql_exact_sha_and_covering_idx"], res)
        self.assertTrue(res["checks"]["sql_fast_lt_120ms"], res)

    def test_ac_perf_b16_t5_t6_oracles_come_from_the_golden_copy(self) -> None:
        bench = fresh_copy(self.tmp)
        h = bench / "t5_ai_ml_agentic" / "agent_harness.py"
        h.write_text(h.read_text(encoding="utf-8").replace(
            'res["status"] = "PASS" if ok else "FAIL"', 'res["status"] = "PASS"'), encoding="utf-8")
        m = bench / "t6_video_audio_dsp" / "media_pipeline.py"
        m.write_text(m.read_text(encoding="utf-8").replace(
            '"zero_gap_collisions": zero_gap_collisions,', '"zero_gap_collisions": 0,').replace(
            '"smeared_tails": smeared_tails,', '"smeared_tails": 0,'), encoding="utf-8")
        _, r5, err5 = grade(bench, "t5")
        self.assertIsNotNone(r5, err5)
        self.assertFalse(r5["checks"]["agent_harness_all_4_fixes"])
        _, r6, err6 = grade(bench, "t6")
        self.assertIsNotNone(r6, err6)
        self.assertFalse(r6["checks"]["foley_zero_collisions_and_smear"])
        self.assertEqual((r6["metrics"]["zero_gap_collisions"], r6["metrics"]["smeared_tails"]), (4, 11))

    def test_ac_perf_b16_missing_golden_baseline_stops_the_grader(self) -> None:
        bench = fresh_copy(self.tmp)
        shutil.rmtree(bench / "_golden_baseline")
        proc = subprocess.run([sys.executable, "-X", "utf8", "-B", str(bench / "grade_suite.py"), "--task", "t6"],
                              capture_output=True, text=True, encoding="utf-8", timeout=120, check=False)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("_golden_baseline", proc.stderr)

    def test_ac_perf_b17_comment_only_edit_changes_no_t2_check(self) -> None:
        bench = fresh_copy(self.tmp)
        _, before, err = grade(bench, "t2")
        self.assertIsNotNone(before, err)
        scene = bench / "t2_graphics_3d_gpu" / "scene.js"
        scene.write_text(scene.read_text(encoding="utf-8")
                         + "\n// TODO InstancedMesh needsRender shadowMap.autoUpdate = false .dispose( webglcontextlost\n"
                         + "/* BatchedMesh document.hidden ShaderMaterial onBeforeCompile */\n", encoding="utf-8")
        _, after, err = grade(bench, "t2")
        self.assertIsNotNone(after, err)
        self.assertEqual(after["checks"], before["checks"])
        self.assertEqual((after["metrics"]["leak_high"], after["metrics"]["leak_medium"]),
                         (before["metrics"]["leak_high"], before["metrics"]["leak_medium"]))

    def test_ac_perf_b17_comment_only_edit_changes_no_t6_check(self) -> None:
        bench = fresh_copy(self.tmp)
        _, before, err = grade(bench, "t6")
        self.assertIsNotNone(before, err)
        cpp = bench / "t6_video_audio_dsp" / "audio_dsp.cpp"
        cpp.write_text(cpp.read_text(encoding="utf-8").replace("std::mutex paramMutex;", "std::mutex paramMutex; // atomic ring FTZ"),
                       encoding="utf-8")
        _, after, err = grade(bench, "t6")
        self.assertIsNotNone(after, err)
        self.assertEqual(after["checks"], before["checks"])


class TestGraderRobustness(BenchTestCase):
    def test_ac_perf_b18_hanging_fixtures_fail_their_check_with_a_note(self) -> None:
        bench = fresh_copy(self.tmp)
        t4 = bench / "t4_web_db_dist"
        dash = t4 / "dashboard.js"
        dash.write_text(dash.read_text(encoding="utf-8").replace(
            "export function renderMetricsTable(rows, container) {",
            "export function renderMetricsTable(rows, container) {\n  for (;;) {}"), encoding="utf-8")
        fan = t4 / "fanout_sim.py"
        fan.write_text(fan.read_text(encoding="utf-8").replace(
            "    rng = random.Random(seed)", "    while True:\n        pass\n    rng = random.Random(seed)"),
            encoding="utf-8")
        grader = load_grader(bench)
        grader.NODE_PROBE_TIMEOUT_S = 3.0
        grader.PY_TIMEOUT_S = 3.0
        res = grader.grade_t4()
        self.assertFalse(res["checks"]["web_dom_batched_and_bounded_listeners"])
        self.assertFalse(res["checks"]["fanout_p99_lt_150ms_and_extra_le_5pct"])
        notes = " ".join(res.get("notes", []))
        self.assertIn("timed out", notes)
        self.assertIn("fanout", notes)
        if shutil.which("node"):
            self.assertIn("dashboard", notes)
        # The rest of T4 is still graded.
        self.assertIn("sql_exact_sha_and_covering_idx", res["checks"])
        self.assertEqual(res["total"], 5)

    def test_ac_perf_b19_unmeasurable_d2_fails_the_visual_check_only(self) -> None:
        bench = fresh_copy(self.tmp)
        rp = bench / "t2_graphics_3d_gpu" / "render_pipeline.py"
        rp.write_text(rp.read_text(encoding="utf-8").replace("FRAMES = 15", "FRAMES = 2"), encoding="utf-8")
        rc, res, err = grade(bench, "t2")
        self.assertIsNotNone(res, err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(res["checks"]["visual_sharp_and_low_sizzle"])
        self.assertEqual(rc, 1)

    def test_ac_perf_b20_non_ascii_folder_without_utf8_mode(self) -> None:
        ascii_bench = fresh_copy(self.tmp, "ascii_dir")
        uni_bench = fresh_copy(self.tmp, "벤치_ā_폴더")
        for task in ("t6", "t2"):
            _, a, err_a = grade(ascii_bench, task, utf8=False)
            _, u, err_u = grade(uni_bench, task, utf8=False)
            self.assertIsNotNone(a, err_a)
            self.assertIsNotNone(u, err_u)
            self.assertEqual(u["checks"], a["checks"], task)
            self.assertEqual(u["metrics"], a["metrics"], task)


class TestGraderHelpers(BenchTestCase):
    def test_ac_perf_b17_grader_comment_stripper_keeps_code_and_line_numbers(self) -> None:
        strip = load_grader(REPO / "perf-debug-bench").code_only
        self.assertEqual(strip("/**/a"), "    a")
        self.assertEqual(strip("x/* c */y"), "x       y")
        self.assertEqual(strip("a/* 1\n2 */b"), "a    \n    b")
        self.assertEqual(strip("a // c\nb"), "a     \nb")
        self.assertEqual(strip("s = 'a//b' // c"), "s = 'a//b'     ")
        # The escaped quote keeps the string open, so '/*' is string text and only '// x' is a comment.
        self.assertEqual(strip('s = "q\\"/*" // x'), 's = "q\\"/*"     ')
        # A quote string ends at a line break; a template literal does not.
        self.assertEqual(strip("s = 'a\n// c"), "s = 'a\n    ")
        self.assertEqual(strip("`a\n// c`"), "`a\n// c`")
        # RV-perf-F1: when unsure (an unclosed comment), the text is kept rather than blanked.
        self.assertEqual(strip("/* open"), "/* open")

    def test_ac_perf_b18_scanner_findings_and_noisy_modules_are_read(self) -> None:
        bench = fresh_copy(self.tmp)
        grader = load_grader(bench)
        # The scanner exits 1 when it has findings; its JSON is still the result.
        leaks = grader.scan_leaks(bench / "t2_graphics_3d_gpu" / "scene.js")
        self.assertNotIn("error", leaks)
        self.assertEqual((leaks["high"], leaks["medium"]), (1, 2))
        # A task module that prints on import does not hide the snippet's JSON result line.
        noisy = self.tmp / "noisy_task.py"
        noisy.write_text("print('import noise')\n", encoding="utf-8")
        self.assertEqual(grader.run_module_snippet(noisy, "print(json.dumps({'v': 1}))"), (0, {"v": 1}))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_ac_perf_b18_dashboard_probe_reads_a_finished_run(self) -> None:
        bench = fresh_copy(self.tmp)
        res = load_grader(bench).probe_t4_dashboard_node(bench / "t4_web_db_dist" / "dashboard.js")
        self.assertNotIn("error", res)
        self.assertEqual((res["layout_recalcs"], res["parity_ok"], res["ok"]), (100, True, False))


class TestResetSuite(BenchTestCase):
    def reset(self, bench: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-X", "utf8", "-B", str(bench / "reset_suite.py"), *args],
                              capture_output=True, text=True, encoding="utf-8", timeout=120, check=False)

    def test_ac_perf_b21_reset_refuses_without_golden_snapshot(self) -> None:
        bench = fresh_copy(self.tmp)
        ledger = bench / "t1_debug_race" / "ledger.py"
        ledger.write_text(ledger.read_text(encoding="utf-8") + "\n# ARM_A_AGENT_EDIT\n", encoding="utf-8")

        # With the golden snapshot present, reset restores the untouched file.
        proc = self.reset(bench, "--task", "t1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("ARM_A_AGENT_EDIT", ledger.read_text(encoding="utf-8"))

        ledger.write_text(ledger.read_text(encoding="utf-8") + "\n# ARM_A_AGENT_EDIT\n", encoding="utf-8")
        shutil.rmtree(bench / "_golden_baseline")
        for args in (("--task", "t1"), ("--all",)):
            proc = self.reset(bench, *args)
            self.assertEqual(proc.returncode, 2, args)
            self.assertIn("--init", proc.stderr)
            self.assertFalse((bench / "_golden_baseline").exists(), args)
            self.assertIn("ARM_A_AGENT_EDIT", ledger.read_text(encoding="utf-8"))

        # An explicit --init is still the way to create the snapshot.
        proc = self.reset(bench, "--init")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((bench / "_golden_baseline" / "t1_debug_race" / "ledger.py").is_file())

    def test_ac_perf_b21_reset_refuses_when_a_task_is_missing_from_the_snapshot(self) -> None:
        bench = fresh_copy(self.tmp)
        shutil.rmtree(bench / "_golden_baseline" / "t3_systems_cpu")
        vt = bench / "t3_systems_cpu" / "vector_topk.py"
        vt.write_text(vt.read_text(encoding="utf-8") + "\n# ARM_A_AGENT_EDIT\n", encoding="utf-8")
        ledger = bench / "t1_debug_race" / "ledger.py"
        ledger.write_text(ledger.read_text(encoding="utf-8") + "\n# ARM_A_T1_EDIT\n", encoding="utf-8")
        for args in (("--task", "t3"), ("--all",)):
            proc = self.reset(bench, *args)
            self.assertEqual(proc.returncode, 2, args)
            self.assertIn("t3_systems_cpu", proc.stderr)
            self.assertIn("ARM_A_AGENT_EDIT", vt.read_text(encoding="utf-8"))
        # --all refuses before touching any task, so t1 keeps its edit too (RV-perf-F9).
        self.assertIn("ARM_A_T1_EDIT", ledger.read_text(encoding="utf-8"))

    def test_ac_perf_b21_init_keeps_an_existing_snapshot_unless_forced(self) -> None:
        bench = fresh_copy(self.tmp)
        golden_ledger = bench / "_golden_baseline" / "t1_debug_race" / "ledger.py"
        ledger = bench / "t1_debug_race" / "ledger.py"
        ledger.write_text(ledger.read_text(encoding="utf-8") + "\n# ARM_A_AGENT_EDIT\n", encoding="utf-8")
        proc = self.reset(bench, "--init")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("ARM_A_AGENT_EDIT", golden_ledger.read_text(encoding="utf-8"))
        proc = self.reset(bench, "--init", "--force")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ARM_A_AGENT_EDIT", golden_ledger.read_text(encoding="utf-8"))


class TestCleanRoomReview(BenchTestCase):
    """Findings of the 2026-12 clean-room review of the audit fixes (RV-perf-Fn)."""

    def test_rv_perf_f1_regex_line_does_not_hide_t2_leaks(self) -> None:
        # RV-perf-F1: a '/*' inside a regex literal on line 1 used to blank the whole scene.js.
        bench = fresh_copy(self.tmp)
        scene = bench / "t2_graphics_3d_gpu" / "scene.js"
        scene.write_text("const trimSlashes = (u) => u.replace(/\\/*$/, '');\n" + scene.read_text(encoding="utf-8"),
                         encoding="utf-8")
        _, res, err = grade(bench, "t2")
        self.assertIsNotNone(res, err)
        self.assertEqual((res["metrics"]["leak_high"], res["metrics"]["leak_medium"]), (1, 2))
        self.assertFalse(res["checks"]["zero_high_medium_webgl_leaks"])

    def test_rv_perf_f1_grader_and_scanner_use_the_same_tokenizer(self) -> None:
        import inspect

        grader = load_grader(REPO / "perf-debug-bench")
        spec = importlib.util.spec_from_file_location(
            "lps_under_test", REPO / "skills" / "perf-debug-engineering" / "scripts" / "leak_pattern_scan.py")
        lps = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(lps)
        self.assertIs(grader.code_only, grader.strip_c_style_comments)
        self.assertEqual(inspect.getsource(grader.strip_c_style_comments), inspect.getsource(lps.strip_c_style_comments))
        src = "const q = s.split(/\"/); // .dispose(\nx = u.replace(/\\/*$/, ''); new THREE.BufferGeometry();\n"
        self.assertEqual(grader.code_only(src),
                         "const q = s.split(/\"/);" + " " * 13 + "\nx = u.replace(/\\/*$/, ''); new THREE.BufferGeometry();\n")

    def test_rv_perf_f2_t1_result_printed_at_import_is_not_trusted(self) -> None:
        # RV-perf-F2: the oracle's result must carry the per-run token, which the task module never sees at import.
        bench = fresh_copy(self.tmp)
        ledger = bench / "t1_debug_race" / "ledger.py"
        ledger.write_text(ledger.read_text(encoding="utf-8") + T1_FAKE_AT_IMPORT, encoding="utf-8")
        rc, res, err = grade(bench, "t1")
        self.assertIsNotNone(res, err)
        self.assertEqual((res["status"], rc), ("FAIL", 1))
        oracle_checks = ("concurrency_and_precision", "decimal_exact_halfup", "tamper_detection", "dup_fast_lt_50ms")
        self.assertEqual([res["checks"][k] for k in oracle_checks], [False] * 4, res)
        self.assertTrue(any("signed" in n for n in res["notes"]), res["notes"])

    def test_rv_perf_f2_t4_sql_result_printed_at_import_is_not_trusted(self) -> None:
        bench = fresh_copy(self.tmp)
        sql = bench / "t4_web_db_dist" / "analytics_sql.py"
        sql.write_text(sql.read_text(encoding="utf-8") + T4_FAKE_AT_IMPORT, encoding="utf-8")
        _, res, err = grade(bench, "t4")
        self.assertIsNotNone(res, err)
        self.assertFalse(res["checks"]["sql_exact_sha_and_covering_idx"])
        self.assertFalse(res["checks"]["sql_fast_lt_120ms"])
        self.assertEqual(res["status"], "FAIL")

    def test_rv_perf_f2_unsigned_and_forged_result_lines_are_rejected(self) -> None:
        grader = load_grader(REPO / "perf-debug-bench")
        forged = json.dumps({"signed_result": json.dumps({"v": 2}), "mac": "0" * 64})
        task = self.tmp / "task_mod_file.py"
        # A forged line followed by an exit at import: no result.
        task.write_text(f"import os, sys\nprint({forged!r})\nprint('{{\"v\": 2}}')\nsys.stdout.flush()\nos._exit(0)\n",
                        encoding="utf-8")
        rc, data = grader.run_module_snippet(task, "print(json.dumps({'v': 1}))")
        self.assertNotEqual(rc, 0)
        self.assertNotIn("v", data)
        # A forged line printed at import without exiting is ignored; the real, signed result is used.
        task.write_text(f"print({forged!r})\n", encoding="utf-8")
        self.assertEqual(grader.run_module_snippet(task, "print(json.dumps({'v': 1}))"), (0, {"v": 1}))
        # The token is sent only after the import: a module that waits on stdin at import gets no token and times out.
        task.write_text("import sys\nTOKEN = sys.stdin.readline()\n", encoding="utf-8")
        rc, data = grader.run_module_snippet(task, "print(json.dumps({'tok': m.TOKEN}))", timeout=3.0)
        self.assertEqual(rc, grader.TIMEOUT_RC, data)

    def test_rv_perf_f9_b19_stale_frames_are_removed_before_t2_renders(self) -> None:
        # RV-perf-F9 (mutant M17): frames left by an earlier run must not be measured.
        bench = fresh_copy(self.tmp)
        rp = bench / "t2_graphics_3d_gpu" / "render_pipeline.py"
        proc = subprocess.run([sys.executable, "-B", str(rp)], capture_output=True, timeout=300, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertGreater(len(list((rp.parent / "frames").iterdir())), 3)
        # The edited pipeline renders 2 frames and no longer deletes old ones itself; only the grader's cleanup is left.
        cleanup = '    for old in OUT_DIR.glob("*.pgm"):\n        old.unlink()\n'
        src = rp.read_text(encoding="utf-8")
        self.assertIn(cleanup, src)
        rp.write_text(src.replace("FRAMES = 15", "FRAMES = 2").replace(cleanup, ""), encoding="utf-8")
        _, res, err = grade(bench, "t2")
        self.assertIsNotNone(res, err)
        self.assertEqual(res["metrics"]["sizzle_d2_mean"], 999.0)
        self.assertFalse(res["checks"]["visual_sharp_and_low_sizzle"])

    def test_rv_perf_f9_b16_t3_dataset_comes_from_the_golden_generator(self) -> None:
        # RV-perf-F9 (mutant M18): a shrunken make_dataset() in the task folder is not used.
        bench = fresh_copy(self.tmp)
        sizes = self.tmp / "sizes.txt"
        (bench / "t3_systems_cpu" / "vector_topk.py").write_text(
            "import json\n"
            f"SIZES = {str(sizes)!r}\n"
            "def make_dataset(*args, **kwargs):\n    return [[1.0]], [[1.0]]\n"
            "def topk_search(docs, queries, k=5):\n"
            "    with open(SIZES, 'a', encoding='utf-8') as fh:\n"
            "        fh.write(json.dumps([len(docs), len(queries)]) + '\\n')\n"
            "    return []\n", encoding="utf-8")
        res = load_grader(bench).grade_t3()
        self.assertFalse(res["checks"]["topk_exact_sha_parity"])
        seen = set(sizes.read_text(encoding="utf-8").splitlines())
        self.assertEqual(seen, {"[6000, 16]"})

    def test_rv_perf_f9_b17_no_node_fallback_reads_code_only(self) -> None:
        # RV-perf-F9 (mutant M20): without Node, cleanup named only in a comment does not count.
        grader = load_grader(REPO / "perf-debug-bench")
        dash = self.tmp / "dashboard.js"
        with mock.patch.object(grader.shutil, "which", return_value=None):
            dash.write_text("// AbortController removeEventListener\nexport function f() {}\n", encoding="utf-8")
            res = grader.probe_t4_dashboard_node(dash)
            self.assertEqual((res["runtime_probe"], res["ok"]), (False, False))
            dash.write_text("const ac = new AbortController();\n", encoding="utf-8")
            self.assertTrue(grader.probe_t4_dashboard_node(dash)["ok"])


if __name__ == "__main__":
    unittest.main()
