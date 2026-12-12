#!/usr/bin/env python3
"""Regression tests for clean-room review round 1 of the limits-2026-12 run (probe side: bench_guard and
leak_pattern_scan). Each test name carries the finding id from the review (cr1_a1 ... cr1_b6).

The POSIX signal tests send real signals to a bench_guard process (no mocked communicate()); they are skipped only on
Windows, where bench_guard installs no signal handlers.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path, PureWindowsPath
from types import ModuleType
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
BENCH = SCRIPTS_DIR / "bench_guard.py"
SCAN = SCRIPTS_DIR / "leak_pattern_scan.py"
SKILL_MD = SCRIPTS_DIR.parent / "SKILL.md"


def import_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"{name}_cleanroom_r1", SCRIPTS_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def proc_state(pid: int) -> str:
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return out.stdout.strip()


def is_running(pid: int) -> bool:
    state = proc_state(pid)
    return bool(state) and not state.startswith("Z")


def gone_within(pid: int, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while is_running(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not is_running(pid)


def wait_for_pid(path: Path, deadline_s: float = 10.0) -> int:
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        with contextlib.suppress(OSError):
            text = path.read_text(encoding="utf-8").strip()
            if text.isdigit():
                return int(text)
        time.sleep(0.05)
    raise AssertionError(f"no pid written to {path}")


def kill_quietly(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


def scan_rules(path: Path) -> list[str]:
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", str(SCAN), str(path), "--json"],
                          capture_output=True, text=True, encoding="utf-8", timeout=120, check=False)
    assert proc.returncode in (0, 1), proc.stderr
    return sorted(f["rule"] for f in json.loads(proc.stdout)["findings"])


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def write(self, name: str, text: str) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path


LEAKY_JS = ("const a = new THREE.BufferGeometry();\nconst b = new THREE.MeshStandardMaterial();\n"
            "const r = new THREE.WebGLRenderer();\n/* end of module */\n")


class TestCr1A1RegexAfterParen(TempDirCase):
    def test_cr1_a1_regex_after_paren_does_not_blank_the_code_below(self) -> None:
        strip = import_script("leak_pattern_scan").strip_c_style_comments
        for regex in ("/\\/*x/", "/[/*]/", "/[a/*]+/", "/a\\/b\\/*c/g"):
            line = f"function isPath(u, on) {{ if (on) {regex}.test(u); }}\n"
            self.assertEqual(strip(line + "b();\n/* c */"), line + "b();\n" + " " * 7, regex)
            self.assertEqual(scan_rules(self.write("scene.js", line + LEAKY_JS)),
                             ["WEBGL-LEAK-01", "WEBGL-RECOVERY-01"], regex)

    def test_cr1_a1_real_comments_after_a_division_stay_comments(self) -> None:
        strip = import_script("leak_pattern_scan").strip_c_style_comments
        # A comment that closes on its line, and one that opens after a division and runs on: both blanked.
        cases = {
            "a = (b) / 2 /* c */ + d": ("/* c */",),
            "a = (b) / 2 /* c\nd */ + e": ("/* c", "d */"),
            "a = (b) / c / d /* x\n*/": ("/* x", "*/"),
            # A division on an earlier line does not count: divisions are forgotten at each line break.
            "x = (a) / b\n/* c\n*/": ("/* c", "*/"),
        }
        for src, comment_parts in cases.items():
            want = src
            for part in comment_parts:
                want = want.replace(part, " " * len(part), 1)
            self.assertEqual(strip(src), want, src)


class TestCr1A2WindowsQuoting(TempDirCase):
    def bench(self, cmd: str) -> dict:
        proc = subprocess.run([sys.executable, "-X", "utf8", "-B", str(BENCH), "--cmd-before", cmd, "--runs", "1",
                               "--warmup-ms", "0", "--json"], capture_output=True, text=True, encoding="utf-8",
                              timeout=120, check=False)
        return json.loads(proc.stdout)

    def test_cr1_a2_single_quoted_code_with_double_quotes_runs_as_in_a_shell(self) -> None:
        data = self.bench("python -c 'print(\"12345\")'")
        self.assertEqual((data["status"], data["before"]["output_sample"]), ("PASS", "12345"), data)
        data = self.bench("python -c 'import json; print(json.dumps({\"a\": 1}))'")
        self.assertEqual((data["status"], data["before"]["output_sample"]), ("PASS", '{"a": 1}'), data)

    def test_cr1_a2_windows_split_rules(self) -> None:
        bg = import_script("bench_guard")
        with mock.patch.object(bg.os, "name", "nt"), mock.patch.object(bg.shutil, "which", return_value=None):
            self.assertEqual(bg.build_command("python -c 'print(\"x\")'"),
                             subprocess.list2cmdline([sys.executable, "-c", 'print("x")']))
            self.assertEqual(bg.build_command("tool 'a \"b\" c' d"), subprocess.list2cmdline(["tool", 'a "b" c', "d"]))
            # A double quote outside single quotes is Windows quoting: the line goes to CreateProcess unchanged.
            self.assertEqual(bg.build_command("tool \"it's\" 'x'"), "tool \"it's\" 'x'")
            self.assertEqual(bg.build_command("tool 'x' \"y\""), "tool 'x' \"y\"")
            self.assertEqual(bg.build_command("tool 'x \"y'\" z\""), "tool 'x \"y'\" z\"")
            # Unbalanced single quotes: unchanged.
            self.assertEqual(bg.build_command("echo 'a \"b\""), "echo 'a \"b\"")


class TestCr1A4SqlConstant(TempDirCase):
    def test_cr1_a4_fetch_wrapper_with_a_module_sql_constant_is_reported(self) -> None:
        src = ("SQL = 'SELECT * FROM t WHERE id=?'\n\n"
               "def load(db, ids):\n    return [db.fetchone(SQL, (i,)) for i in ids]\n")
        self.assertEqual(scan_rules(self.write("repo.py", src)), ["SQL-NPLUS1-01"])
        ann = "SQL: str = f'SELECT * FROM {T}'\n\ndef load(db, ids):\n    for i in ids:\n        db.fetchall(SQL)\n"
        self.assertEqual(scan_rules(self.write("ann.py", ann)), ["SQL-NPLUS1-01"])

    def test_cr1_a4_cursor_walks_and_non_sql_names_stay_clear(self) -> None:
        cases = (
            # the F3 cursor walk: a query that already ran, rows read one by one
            "def walk(cur):\n    cur.execute('SELECT 1')\n    row = cur.fetchone()\n    while row:\n"
            "        row = cur.fetchone()\n",
            # a module name that is not (only) SQL text, a local SQL name, a non-name argument
            "SQL = 'SELECT 1'\nSQL = build()\n\ndef load(db, ids):\n    return [db.fetchone(SQL) for i in ids]\n",
            "def load(db, ids):\n    SQL = 'SELECT 1'\n    return [db.fetchone(SQL) for i in ids]\n",
            "SIZE = 10\n\ndef load(cur, ids):\n    return [cur.fetchmany(SIZE) for i in ids]\n",
        )
        for k, src in enumerate(cases):
            self.assertEqual(scan_rules(self.write(f"c{k}.py", src)), [], src)


@unittest.skipIf(os.name == "nt", "POSIX signal handling; Windows installs no handlers")
class TestCr1B1B2RealSignals(TempDirCase):
    """Real signals to a bench_guard process: its command's group must not outlive it (B1, B2)."""

    def start_bench(self, cmd: str, new_session: bool = False) -> subprocess.Popen[str]:
        def default_dispositions() -> None:  # a test runner started with SIGINT/SIGHUP ignored must not hide the case
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)

        return subprocess.Popen([sys.executable, "-X", "utf8", "-B", str(BENCH), "--cmd-before", cmd, "--timeout", "60",
                                 "--runs", "1", "--warmup-ms", "0", "--json"], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=new_session,
                                preexec_fn=default_dispositions)

    def run_signal_case(self, cmd_tail: str, sig: int, by_group: bool) -> None:
        pidfile = self.tmp / "bg.pid"
        bench = self.start_bench(f"sh -c 'sleep 30 & echo $! > {shlex.quote(str(pidfile))}{cmd_tail}'",
                                 new_session=by_group)
        try:
            pid = wait_for_pid(pidfile)
            self.addCleanup(kill_quietly, pid)
            time.sleep(1.0)  # the shell has exited (or waits); bench_guard is inside communicate()
            if by_group:
                os.killpg(bench.pid, sig)  # what GNU timeout or a CI cancel sends to bench_guard's group
            else:
                bench.send_signal(sig)  # what a terminal Ctrl-C delivers to bench_guard (the command has no tty)
            _, err = bench.communicate(timeout=30)
        finally:
            if bench.poll() is None:
                bench.kill()
                bench.communicate()
        self.assertEqual(bench.returncode, -sig, err)
        self.assertTrue(gone_within(pid, 3.0), f"background sleep {pid} survived: {proc_state(pid)!r}")

    def test_cr1_b1_real_sigint_after_the_leader_exited_kills_the_group(self) -> None:
        self.run_signal_case("", signal.SIGINT, by_group=False)

    def test_cr1_b1_real_sigint_while_the_leader_waits_kills_the_group(self) -> None:
        self.run_signal_case("; wait", signal.SIGINT, by_group=False)

    def test_cr1_b2_sigterm_to_bench_guards_group_kills_the_benchmark(self) -> None:
        self.run_signal_case("; wait", signal.SIGTERM, by_group=True)

    def test_cr1_b2_sigterm_after_the_leader_exited_kills_the_benchmark(self) -> None:
        self.run_signal_case("", signal.SIGTERM, by_group=False)

    def test_cr1_b2_sighup_kills_the_benchmark(self) -> None:
        self.run_signal_case("; wait", signal.SIGHUP, by_group=True)

    def test_cr1_b2_handlers_are_restored_after_each_run(self) -> None:
        bg = import_script("bench_guard")
        sigs = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        before = [signal.getsignal(s) for s in sigs]
        self.assertEqual(bg.run_once(f"{shlex.quote(sys.executable)} -c 'print(5)'", 30.0)[1], "5")
        self.assertEqual([signal.getsignal(s) for s in sigs], before)
        with self.assertRaises(RuntimeError):
            bg.run_once("sleep 5", 0.5)
        self.assertEqual([signal.getsignal(s) for s in sigs], before)

    def test_cr1_b2_an_ignored_signal_stays_ignored(self) -> None:
        bg = import_script("bench_guard")
        previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGHUP, previous)
        code = "import os, signal; os.kill(os.getppid(), signal.SIGHUP); print('still running')"
        self.assertEqual(bg.run_once(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}", 30.0)[1],
                         "still running")
        self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_cr1_b2_a_python_handler_runs_after_the_group_is_killed(self) -> None:
        bg = import_script("bench_guard")
        seen: list[int] = []

        class Stop(Exception):
            pass

        def handler(signum: int, frame: object) -> None:
            seen.append(signum)
            raise Stop

        previous = signal.signal(signal.SIGTERM, handler)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        pidfile = self.tmp / "bg.pid"
        code = (f"import os, signal, subprocess, time; p = subprocess.Popen(['sleep', '30']); "
                f"open({str(pidfile)!r}, 'w').write(str(p.pid)); os.kill(os.getppid(), signal.SIGTERM); "
                "time.sleep(30)")
        with self.assertRaises(Stop):
            bg.run_once(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}", 30.0)
        pid = wait_for_pid(pidfile)
        self.addCleanup(kill_quietly, pid)
        self.assertEqual(seen, [signal.SIGTERM])
        self.assertIs(signal.getsignal(signal.SIGTERM), handler)
        self.assertTrue(gone_within(pid, 3.0), proc_state(pid))


class FakeProc:
    """Stands in for Popen; records the timeouts it is given."""

    def __init__(self, communicate_exc: BaseException | None = None, returncode: int | None = None) -> None:
        self.pid = 4242
        self.returncode = returncode
        self.communicate_exc = communicate_exc
        self.stdout = mock.Mock()
        self.stderr = mock.Mock()
        self.killed = 0

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        if self.communicate_exc is not None:
            raise self.communicate_exc
        return "", ""

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = -9
        return -9

    def kill(self) -> None:
        self.killed += 1


class TestCr1B4L6Units(unittest.TestCase):
    """Platform-independent units (os.name, killpg and the signal module mocked); kill the reviewer's L6 mutants."""

    def test_cr1_b4_killpg_permission_error_is_swallowed(self) -> None:
        # macOS may answer killpg with EPERM for a group whose leader is a zombie; the leader is still killed.
        bg = import_script("bench_guard")
        proc = mock.Mock(pid=4242, returncode=None)
        with mock.patch.object(bg.os, "name", "posix"), mock.patch.object(bg, "signal", mock.Mock(SIGKILL=9)), \
                mock.patch.object(bg.os, "killpg", create=True, side_effect=PermissionError(1, "EPERM")) as killpg:
            bg._kill_tree(proc)
        killpg.assert_called_once_with(4242, 9)
        proc.kill.assert_called_once_with()

    def test_cr1_b4_windows_timeout_message_has_no_process_group_text(self) -> None:
        bg = import_script("bench_guard")
        fake = FakeProc(subprocess.TimeoutExpired("cmd", 1))
        with mock.patch.object(bg.os, "name", "nt"), mock.patch.object(bg, "Path", PureWindowsPath), \
                mock.patch.object(bg.subprocess, "run"), mock.patch.object(bg.subprocess, "Popen", return_value=fake), \
                mock.patch.object(bg, "_drain_after_kill", return_value=False):
            with self.assertRaises(RuntimeError) as ctx:
                bg.run_once("prog", 1.0)
        self.assertIn("timed out after 1 s", str(ctx.exception))
        self.assertNotIn("process group", str(ctx.exception))

    def test_cr1_b1_handler_kills_the_group_only_while_the_leader_is_unreaped(self) -> None:
        bg = import_script("bench_guard")
        for returncode, calls in ((None, 1), (0, 0)):
            guard = bg._KillGroupOnStopSignals(FakeProc(returncode=returncode))
            guard.saved[2] = "previous"
            with mock.patch.object(bg, "signal", mock.Mock(SIGKILL=9)), \
                    mock.patch.object(bg.os, "killpg", create=True) as killpg:
                with self.assertRaises(bg._StopSignal) as ctx:
                    guard._handler(2, None)
            self.assertEqual(killpg.call_count, calls)
            self.assertEqual((ctx.exception.signum, ctx.exception.previous), (2, "previous"))

    def test_cr1_b1_stop_signal_path_cleans_up_then_ends_as_the_signal(self) -> None:
        bg = import_script("bench_guard")
        fake = FakeProc(bg._StopSignal(2, "prev"))
        ended: list[int] = []
        with mock.patch.object(bg.os, "name", "posix"), mock.patch.object(bg, "signal", mock.Mock(SIGKILL=9)), \
                mock.patch.object(bg.os, "killpg", create=True) as killpg, \
                mock.patch.object(bg.subprocess, "Popen", return_value=fake), \
                mock.patch.object(bg, "_end_as_signal", side_effect=lambda stop: ended.append(stop.signum)):
            with self.assertRaises(bg._StopSignal):
                bg.run_once("prog", 30.0)
        killpg.assert_called_once_with(4242, 9)
        self.assertEqual((fake.killed, ended), (1, [2]))
        fake.stdout.close.assert_called_once_with()

    def test_cr1_b1_end_as_signal_follows_the_previous_handler(self) -> None:
        bg = import_script("bench_guard")
        with self.assertRaises(KeyboardInterrupt):
            bg._end_as_signal(bg._StopSignal(signal.SIGINT, signal.default_int_handler))
        with mock.patch.object(bg.os, "kill") as kill:
            with self.assertRaises(RuntimeError):
                bg._end_as_signal(bg._StopSignal(15, signal.SIG_DFL))
        kill.assert_called_once_with(os.getpid(), 15)
        calls: list[tuple[int, object]] = []
        with self.assertRaises(RuntimeError) as ctx:
            bg._end_as_signal(bg._StopSignal(15, lambda s, f: calls.append((s, f))))
        self.assertEqual(calls, [(15, None)])
        self.assertIn("signal 15", str(ctx.exception))

    def test_cr1_b2_no_handlers_on_windows_or_outside_the_main_thread(self) -> None:
        bg = import_script("bench_guard")
        with mock.patch.object(bg.os, "name", "nt"), mock.patch.object(bg, "signal") as sig:
            with bg._KillGroupOnStopSignals(FakeProc()):
                pass
        sig.signal.assert_not_called()
        with mock.patch.object(bg.os, "name", "posix"), mock.patch.object(bg, "signal") as sig, \
                mock.patch.object(bg.threading, "current_thread", return_value=object()):
            with bg._KillGroupOnStopSignals(FakeProc()):
                pass
        sig.signal.assert_not_called()


BASE = "import time, torch\nx = torch.randn(4, device='cuda')\nt0 = time.perf_counter()\ny = x @ x\n"


class GpuCase(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.lps = import_script("leak_pattern_scan")

    def rules(self, extra: str) -> set[str]:
        return {f["rule"] for f in self.lps.scan_file(self.write("case.py", BASE + extra))}

    def assert_cleared(self, cases: tuple[str, ...]) -> None:
        for extra in cases:
            self.assertNotIn("GPU-BENCH-01", self.rules(extra), extra)

    def assert_flagged(self, cases: tuple[str, ...]) -> None:
        for extra in cases:
            self.assertIn("GPU-BENCH-01", self.rules(extra), extra)


class TestCr1B4L7Mutants(GpuCase):
    def test_cr1_b4_rebound_names_are_not_proven_non_cuda(self) -> None:
        self.assert_cleared((
            # a local class name rebound to something else
            "class Clock:\n    def synchronize(self):\n        pass\nClock = get_gpu_clock\nClock().synchronize()\n",
            # a name also bound by a loop, an except clause, or an import that is rebound
            "import threading\ns = threading.Barrier(2)\nfor s in streams:\n    s.synchronize()\n",
            "import threading\ne = threading.Event()\ntry:\n    run()\nexcept GpuDone as e:\n    e.synchronize()\n",
            "import threading\nthreading = load_cuda_module()\nthreading.Event().synchronize()\n",
        ))


class TestCr1B6NonCudaProof(GpuCase):
    def test_cr1_b6_classes_that_can_forward_synchronize_are_unknown(self) -> None:
        self.assert_cleared((
            # (a) a proxy that forwards attribute lookups
            "class StreamProxy:\n    def __init__(self, inner):\n        self._inner = inner\n"
            "    def __getattr__(self, name):\n        return getattr(self._inner, name)\n"
            "StreamProxy(make()).synchronize()\n",
            "class P:\n    def synchronize(self):\n        pass\n    def __getattribute__(self, name):\n"
            "        return object.__getattribute__(self, name)\nP().synchronize()\n",
            # (b) a class-body alias
            "from gpu_utils import cuda_sync\nclass Sync:\n    synchronize = staticmethod(cuda_sync)\n"
            "Sync().synchronize()\n",
            "class Sync:\n    synchronize: object = None\nSync().synchronize()\n",
            # a decorator or metaclass may replace the class or the method
            "@register\nclass Sync:\n    def synchronize(self):\n        pass\nSync().synchronize()\n",
            "class Sync(metaclass=Meta):\n    def synchronize(self):\n        pass\nSync().synchronize()\n",
            "class Sync:\n    @cuda_wrapped\n    def synchronize(self):\n        pass\nSync().synchronize()\n",
            # a base with __getattr__ makes its subclass unknown too
            "class Base:\n    def __getattr__(self, n):\n        return getattr(dev, n)\nclass K(Base):\n    pass\n"
            "K().synchronize()\n",
        ))

    def test_cr1_b6_a_patched_synchronize_counts_only_in_its_own_scope(self) -> None:
        # (c) self.synchronize patched in one class says nothing about self in another class
        self.assert_cleared((
            "class Dummy:\n    def __init__(self):\n        self.synchronize = lambda: None\n"
            "class Timed(torch.cuda.Stream):\n    def run(self):\n        self.synchronize()\n",
            "def a(obj):\n    obj.synchronize = lambda: None\ndef b(obj):\n    obj.synchronize()\n",
        ))
        # Same class (methods share self) or same function: still provably non-CUDA.
        self.assert_flagged((
            "class Dummy:\n    def __init__(self):\n        self.synchronize = lambda: None\n"
            "    def run(self):\n        self.synchronize()\n",
            "def f(obj):\n    obj.synchronize = lambda: None\n    obj.synchronize()\n",
            "class Clock:\n    def synchronize(self):\n        pass\nClock().synchronize()\n",
        ))


class TestCr1B5Docs(unittest.TestCase):
    def test_cr1_b5_docs_say_how_the_interrupt_path_works(self) -> None:
        bg_doc = import_script("bench_guard").__doc__ or ""
        skill = SKILL_MD.read_text(encoding="utf-8")
        for text in (bg_doc, skill):
            for word in ("SIGINT", "SIGTERM", "SIGHUP", "SIGKILL", "reap"):
                self.assertIn(word, text, word)


if __name__ == "__main__":
    unittest.main()
