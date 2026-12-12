#!/usr/bin/env python3
"""Tests for the limits-2026-12 run: L6 (bench_guard process-group kill on POSIX) and L7 (which .synchronize() calls
clear GPU-BENCH-01 in leak_pattern_scan).

Each test name carries the acceptance-criterion id from the run's spec (AC-L6-n, AC-L7-n). The L6 POSIX tests are
skipped only on Windows; on Linux and macOS they have no other skip condition, so a CI log shows them as run.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shlex
import shutil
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
POSIX = os.name != "nt"


def import_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"{name}_limits_2026_12", SCRIPTS_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def proc_state(pid: int) -> str:
    """'' when no process has this pid any more, else its ps state letters ('Z...' for a zombie)."""
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return out.stdout.strip()


def is_running(pid: int) -> bool:
    state = proc_state(pid)
    return bool(state) and not state.startswith("Z")


def wait_for_pid(path: Path, deadline_s: float = 10.0) -> int:
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text.isdigit():
            return int(text)
        time.sleep(0.05)
    raise AssertionError(f"no pid written to {path}")


def kill_quietly(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):  # already gone
        os.kill(pid, signal.SIGKILL)


@unittest.skipIf(os.name == "nt", "POSIX process groups; Windows keeps taskkill /T /F")
class TestBenchGuardProcessGroup(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.survivors: list[int] = []

    def tearDown(self) -> None:
        for pid in self.survivors:
            kill_quietly(pid)
        self._td.cleanup()

    def run_bench(self, cmd: str, timeout: str = "2") -> tuple[float, dict]:
        t0 = time.monotonic()
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(BENCH), "--cmd-before", cmd, "--timeout", timeout,
             "--runs", "1", "--warmup-ms", "0", "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
        elapsed = time.monotonic() - t0
        self.assertNotIn("Traceback", proc.stderr)
        return elapsed, json.loads(proc.stdout)

    def test_ac_l6_1_timeout_kills_the_grandchild_that_holds_the_pipe(self) -> None:
        pidfile = self.tmp / "sleep.pid"
        cmd = f"sh -c 'sleep 30 & echo $! > {shlex.quote(str(pidfile))}; wait'"
        elapsed, data = self.run_bench(cmd)
        pid = wait_for_pid(pidfile, 1.0)
        self.survivors.append(pid)
        running = is_running(pid)
        self.assertEqual(data["status"], "FAIL", data)
        self.assertTrue(any("timed out" in f for f in data["failures"]), data["failures"])
        self.assertLess(elapsed, 6.0, data)
        self.assertFalse(running, f"grandchild sleep {pid} survived the timeout: {proc_state(pid)!r}")

    def test_ac_l6_2_grandchild_in_its_own_session_survives_but_is_bounded_and_reported(self) -> None:
        pidfile = self.tmp / "escaped.pid"
        code = (f"import os, time; os.setsid(); open({str(pidfile)!r}, 'w').write(str(os.getpid())); "
                "time.sleep(30)")
        # `; echo done` keeps sh from exec-ing python, so python is a group member, not the leader, and setsid works.
        cmd = f"sh -c {shlex.quote(shlex.quote(sys.executable) + ' -c ' + shlex.quote(code) + '; echo done')}"
        elapsed, data = self.run_bench(cmd)
        pid = wait_for_pid(pidfile, 1.0)
        self.survivors.append(pid)
        self.assertEqual(data["status"], "FAIL", data)
        self.assertLess(elapsed, 2 + 8, data)
        msg = " ".join(data["failures"])
        self.assertIn("timed out", msg)
        self.assertIn("outside", msg)
        self.assertIn("process group", msg)
        self.assertIn("pipe", msg)
        # The limit the docs state: a descendant that left the group is not killed.
        self.assertTrue(is_running(pid), proc_state(pid))

    def test_ac_l6_3_interrupted_wait_kills_the_group_before_reraising(self) -> None:
        bg = import_script("bench_guard")
        pidfile = self.tmp / "int.pid"
        cmd = f"sh -c 'sleep 30 & echo $! > {shlex.quote(str(pidfile))}; wait'"
        real_popen = subprocess.Popen
        calls: list[tuple[int, int]] = []
        real_killpg = os.killpg

        class InterruptedPopen(real_popen):  # type: ignore[misc, valid-type]
            interrupted = False

            def communicate(self, *args, **kwargs):  # type: ignore[override]
                if not InterruptedPopen.interrupted:
                    InterruptedPopen.interrupted = True
                    wait_for_pid(pidfile)
                    raise KeyboardInterrupt
                return super().communicate(*args, **kwargs)

        def spy_killpg(pgid: int, sig: int) -> None:
            calls.append((pgid, sig))
            real_killpg(pgid, sig)

        with mock.patch.object(bg.subprocess, "Popen", InterruptedPopen), \
                mock.patch.object(bg.os, "killpg", side_effect=spy_killpg):
            with self.assertRaises(KeyboardInterrupt):
                bg.run_once(cmd, 30.0)
        pid = wait_for_pid(pidfile, 1.0)
        self.survivors.append(pid)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0][1], signal.SIGKILL)
        end = time.monotonic() + 3.0
        while is_running(pid) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(is_running(pid), proc_state(pid))

    def test_ac_l6_4_group_is_killed_before_the_leader_is_reaped(self) -> None:
        bg = import_script("bench_guard")
        pidfile = self.tmp / "order.pid"
        cmd = f"sh -c 'sleep 30 & echo $! > {shlex.quote(str(pidfile))}; wait'"
        seen: list[tuple[int, str]] = []
        real_killpg = os.killpg

        def spy_killpg(pgid: int, sig: int) -> None:
            seen.append((pgid, proc_state(pgid)))  # the leader still exists (alive or zombie): not reaped yet
            real_killpg(pgid, sig)

        with mock.patch.object(bg.os, "killpg", side_effect=spy_killpg):
            with self.assertRaises(RuntimeError):
                bg.run_once(cmd, 1.0)
        self.survivors.append(wait_for_pid(pidfile, 1.0))
        self.assertEqual(len(seen), 1, seen)
        self.assertNotEqual(seen[0][1], "", "killpg was sent after the leader was reaped")

    def test_ac_l6_4_no_group_kill_after_a_successful_run(self) -> None:
        bg = import_script("bench_guard")
        with mock.patch.object(bg.os, "killpg") as killpg:
            ms, out = bg.run_once(f"{shlex.quote(sys.executable)} -c 'print(7)'", 30.0)
            self.assertEqual(out, "7")
            with self.assertRaises(RuntimeError):
                bg.run_once(f"{shlex.quote(sys.executable)} -c 'import sys; sys.exit(3)'", 30.0)
        killpg.assert_not_called()

    def test_ac_l6_4_group_kill_is_skipped_once_the_leader_was_reaped(self) -> None:
        # A reaped leader's pid may be reused by an unrelated group: no killpg then.
        bg = import_script("bench_guard")
        proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        proc.wait()
        with mock.patch.object(bg.os, "killpg") as killpg:
            bg._kill_tree(proc)
        killpg.assert_not_called()

    def test_ac_l6_1_child_leads_its_own_session(self) -> None:
        bg = import_script("bench_guard")
        real_popen = subprocess.Popen
        seen: list[dict] = []

        def spy(*args, **kwargs):
            seen.append(kwargs)
            return real_popen(*args, **kwargs)

        with mock.patch.object(bg.subprocess, "Popen", side_effect=spy):
            bg.run_once(f"{shlex.quote(sys.executable)} -c 'print(1)'", 30.0)
        self.assertTrue(seen and seen[0].get("start_new_session") is True, seen)


class TestBenchGuardPlatformSplit(unittest.TestCase):
    def test_ac_l6_5_posix_tests_have_what_they_need(self) -> None:
        # On Linux/macOS the L6 tests must run, not skip: fail loudly if a tool they use is missing.
        if not POSIX:
            self.assertFalse(hasattr(os, "killpg"))
            return
        for tool in ("sh", "ps", "sleep"):
            self.assertIsNotNone(shutil.which(tool), tool)
        self.assertTrue(hasattr(os, "killpg") and hasattr(os, "setsid"))

    def test_ac_l6_5_windows_keeps_taskkill_and_no_new_session(self) -> None:
        bg = import_script("bench_guard")
        runs: list[list[str]] = []
        # pathlib picks its flavour from os.name at instantiation, so the mocked Windows run uses PureWindowsPath.
        with mock.patch.object(bg.os, "name", "nt"), mock.patch.object(bg, "Path", PureWindowsPath), \
                mock.patch.object(bg.subprocess, "run", side_effect=lambda argv, **kw: runs.append(argv)):
            proc = mock.Mock(pid=4242, returncode=None)
            bg._kill_tree(proc)
            self.assertEqual(bg._popen_kwargs(), {})
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0][1:], ["/T", "/F", "/PID", "4242"])
        self.assertTrue(runs[0][0].lower().endswith("taskkill.exe"))
        proc.kill.assert_called_once_with()
        if POSIX:
            self.assertEqual(bg._popen_kwargs(), {"start_new_session": True})


class FakeProc:
    """Stands in for Popen in the drain and interrupt paths; records the timeouts it is given."""

    def __init__(self, communicate_exc: BaseException | None = None) -> None:
        self.pid = 4242
        self.returncode: int | None = None
        self.communicate_exc = communicate_exc
        self.communicate_timeouts: list[float | None] = []
        self.wait_timeouts: list[float | None] = []
        self.stdout = mock.Mock()
        self.stderr = mock.Mock()
        self.killed = 0

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        self.communicate_timeouts.append(timeout)
        if self.communicate_exc is not None:
            raise self.communicate_exc
        return "", ""

    def wait(self, timeout: float | None = None) -> int:
        self.wait_timeouts.append(timeout)
        self.returncode = -9
        return -9

    def kill(self) -> None:
        self.killed += 1


class TestBenchGuardDrainUnits(unittest.TestCase):
    """Platform-independent checks of the drain and interrupt paths (os.name, killpg and SIGKILL mocked)."""

    def test_ac_l6_2_drain_waits_5_s_then_closes_the_pipes_on_posix(self) -> None:
        bg = import_script("bench_guard")
        fake = FakeProc(subprocess.TimeoutExpired("cmd", 5))
        with mock.patch.object(bg.os, "name", "posix"):
            self.assertFalse(bg._drain_after_kill(fake))
        self.assertEqual(fake.communicate_timeouts, [5])
        fake.stdout.close.assert_called_once_with()
        fake.stderr.close.assert_called_once_with()
        self.assertEqual(fake.wait_timeouts, [5])
        ok = FakeProc()
        with mock.patch.object(bg.os, "name", "posix"):
            self.assertTrue(bg._drain_after_kill(ok))
        ok.stdout.close.assert_not_called()

    def test_ac_l6_5_windows_drain_is_unchanged(self) -> None:
        bg = import_script("bench_guard")
        fake = FakeProc(subprocess.TimeoutExpired("cmd", 5))
        with mock.patch.object(bg.os, "name", "nt"):
            self.assertFalse(bg._drain_after_kill(fake))
        self.assertEqual(fake.communicate_timeouts, [5])
        fake.stdout.close.assert_not_called()
        self.assertEqual(fake.wait_timeouts, [])

    def test_ac_l6_3_interrupt_path_kills_group_waits_5_s_and_closes_pipes(self) -> None:
        bg = import_script("bench_guard")
        fake = FakeProc(KeyboardInterrupt())
        sig = mock.Mock(SIGKILL=9)
        with mock.patch.object(bg.os, "name", "posix"), mock.patch.object(bg, "signal", sig), \
                mock.patch.object(bg.os, "killpg", create=True) as killpg, \
                mock.patch.object(bg.subprocess, "Popen", return_value=fake):
            with self.assertRaises(KeyboardInterrupt):
                bg.run_once("prog --flag", 30.0)
        killpg.assert_called_once_with(4242, 9)
        self.assertEqual(fake.killed, 1)
        self.assertEqual(fake.wait_timeouts, [5])
        fake.stdout.close.assert_called_once_with()
        fake.stderr.close.assert_called_once_with()

    def test_ac_l6_2_timeout_message_names_the_outside_process_only_when_the_drain_failed(self) -> None:
        bg = import_script("bench_guard")
        sig = mock.Mock(SIGKILL=9)
        for drained, outside in ((True, False), (False, True)):
            fake = FakeProc(subprocess.TimeoutExpired("cmd", 1))
            with mock.patch.object(bg.os, "name", "posix"), mock.patch.object(bg, "signal", sig), \
                    mock.patch.object(bg.os, "killpg", create=True), \
                    mock.patch.object(bg.subprocess, "Popen", return_value=fake), \
                    mock.patch.object(bg, "_drain_after_kill", return_value=drained):
                with self.assertRaises(RuntimeError) as ctx:
                    bg.run_once("prog", 1.0)
            self.assertIn("timed out after 1 s", str(ctx.exception))
            self.assertEqual("outside the command's process group" in str(ctx.exception), outside)


def scan_rules(path: Path) -> set[str]:
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", str(SCAN), str(path), "--json"],
                          capture_output=True, text=True, encoding="utf-8", timeout=120, check=False)
    assert proc.returncode in (0, 1), proc.stderr
    return {f["rule"] for f in json.loads(proc.stdout)["findings"]}


BASE = "import time, torch\nx = torch.randn(4, device='cuda')\nt0 = time.perf_counter()\ny = x @ x\n"


class TestGpuBenchSync(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.lps = import_script("leak_pattern_scan")

    def tearDown(self) -> None:
        self._td.cleanup()

    def rules(self, extra: str, name: str = "case.py") -> set[str]:
        path = self.tmp / name
        path.write_text(BASE + extra, encoding="utf-8")
        return {f["rule"] for f in self.lps.scan_file(path)}

    def assert_flagged(self, cases: tuple[str, ...]) -> None:
        for extra in cases:
            self.assertIn("GPU-BENCH-01", self.rules(extra), extra)

    def assert_cleared(self, cases: tuple[str, ...]) -> None:
        for extra in cases:
            self.assertNotIn("GPU-BENCH-01", self.rules(extra), extra)

    def test_ac_l7_1_local_class_instance_is_not_a_cuda_sync(self) -> None:
        self.assert_flagged((
            "class Clock:\n    def synchronize(self):\n        pass\nClock().synchronize()\n",
            "class Clock:\n    def synchronize(self):\n        pass\nc = Clock()\nc.synchronize()\n",
            "class Clock:\n    def synchronize(self):\n        pass\nc = Clock()\nd = c\nd.synchronize()\n",
            "class Base:\n    pass\nclass Clock(Base):\n    pass\nClock().synchronize()\n",
            "import threading\nclass Worker(threading.Thread):\n    pass\nWorker().synchronize()\n",
        ))

    def test_ac_l7_1_stdlib_concurrency_objects_are_not_cuda_syncs(self) -> None:
        self.assert_flagged((
            "import threading\nb = threading.Barrier(2)\nb.synchronize()\n",
            "import threading as th\nb = th.Barrier(2)\nb.synchronize()\n",
            "from threading import Barrier\nb = Barrier(2)\nb.synchronize()\n",
            "import asyncio\nloop = asyncio.new_event_loop()\nloop.synchronize()\n",
            "import multiprocessing\nev = multiprocessing.Event()\nev.synchronize()\n",
            "import queue\nq = queue.Queue()\nq.synchronize()\n",
            "import concurrent.futures\nex = concurrent.futures.ThreadPoolExecutor()\nex.synchronize()\n",
            "from concurrent import futures\nex = futures.ThreadPoolExecutor()\nex.synchronize()\n",
            "from concurrent.futures import ThreadPoolExecutor as TPE\nex: TPE = TPE()\nex.synchronize()\n",
            "import threading\nthreading.Barrier(2).synchronize()\n",
            "import threading\nb = threading.Barrier(1)\nb.synchronize = lambda: None\nb.synchronize()\n",
        ))

    def test_ac_l7_1_attribute_assigned_a_lambda_or_local_function(self) -> None:
        self.assert_flagged((
            "import types\nns = types.SimpleNamespace()\nns.synchronize = lambda: None\nns.synchronize()\n",
            "import types\ndef noop():\n    pass\nns = types.SimpleNamespace()\nns.synchronize = noop\nns.synchronize()\n",
            "def f(obj):\n    obj.synchronize = lambda: None\n    obj.synchronize()\n",
        ))

    def test_ac_l7_2_mps_sync_does_not_clear_cuda_timing(self) -> None:
        self.assert_flagged((
            "torch.mps.synchronize()\n",
            "from torch import mps\nmps.synchronize()\n",
            "import torch.mps as tmps\ntmps.synchronize()\n",
            "m = torch.mps\nm.synchronize()\n",
        ))

    def test_ac_l7_3_xpu_sync_does_not_clear_cuda_timing(self) -> None:
        self.assert_flagged((
            "torch.xpu.synchronize()\n",
            "from torch import xpu\nxpu.synchronize()\n",
            "s = torch.xpu.Stream()\ns.synchronize()\n",
        ))

    def test_ac_l7_4_cuda_syncs_clear_the_finding(self) -> None:
        self.assert_cleared((
            "s = torch.cuda.Stream()\ns.synchronize()\n",
            "e = torch.cuda.Event()\ne.synchronize()\n",
            "torch.cuda.default_stream().synchronize()\n",
            "import cupy\ncupy.cuda.Stream().synchronize()\n",
            "import cupy\ncupy.cuda.Device(0).synchronize()\n",
            "from numba import cuda\ncuda.synchronize()\n",
            "s = torch.cuda.ExternalStream(0)\ns.synchronize()\n",
            "import cupy\ns = cupy.cuda.Stream()\nt = s\nt.synchronize()\n",
            # CUDA and MPS in one file: the CUDA sync clears it.
            "torch.mps.synchronize()\ntorch.cuda.synchronize()\n",
            # A local class that subclasses a CUDA stream is a CUDA stream.
            "class MyStream(torch.cuda.Stream):\n    pass\nMyStream().synchronize()\n",
            # A local class whose synchronize() calls the CUDA sync.
            "class Clock:\n    def synchronize(self):\n        torch.cuda.synchronize()\nClock().synchronize()\n",
        ))

    def test_ac_l7_5_unknown_receivers_still_clear_the_finding(self) -> None:
        self.assert_cleared((
            "proc.synchronize()\n",
            "def f(obj):\n    obj.synchronize()\n",
            "class Runner:\n    def run(self):\n        self.stream.synchronize()\n",
            "s = make_stream()\ns.synchronize()\n",
            # Bound twice, once to something unknown: not provably non-CUDA.
            "import threading\nb = threading.Barrier(2)\nb = get_stream()\nb.synchronize()\n",
            # An attribute of a stdlib object can hold anything.
            "import threading\ntl = threading.local()\ntl.stream = torch.cuda.Stream()\ntl.stream.synchronize()\n",
            # A local class with an unknown base may inherit a CUDA synchronize().
            "from mylib import GpuThing\nclass Clock(GpuThing):\n    pass\nClock().synchronize()\n",
            # A name bound by a loop, a with-statement or a parameter is unknown.
            "for s in streams:\n    s.synchronize()\n",
            "with ctx() as s:\n    s.synchronize()\n",
            # A synchronize attribute set to something other than a lambda or local function stays unknown.
            "import types\nns = types.SimpleNamespace()\nns.synchronize = lambda: None\nns.synchronize = other\n"
            "ns.synchronize()\n",
        ))

    def test_ac_l7_5_existing_b7_and_f4_cases_still_hold(self) -> None:
        # The B7 sync list and the F4 stream case, rerun here against the new receiver rule.
        self.assert_cleared((
            "proc.synchronize()\n",
            "torch.cuda.synchronize()\n",
            "s = torch.cuda.Event(enable_timing=True)\n",
            "torch.cuda.current_stream().synchronize()\n",
            "from torch.cuda import synchronize\nsynchronize()\n",
            "from torch import cuda\ncuda.synchronize()\n",
            "stream = torch.cuda.current_stream()\nstream.synchronize()\n",
        ))

    def test_ac_l7_1_resolution_depth_bound(self) -> None:
        # Mutant-smoke kills: name aliases and local base classes are followed 4 levels deep, then the receiver is
        # unknown (and clears the finding).
        aliases = "import threading\na0 = threading.Barrier(2)\n" + "".join(
            f"a{i} = a{i - 1}\n" for i in range(1, 5))
        self.assert_flagged((aliases + "a3.synchronize()\n",))
        self.assert_cleared((aliases + "a4.synchronize()\n",))
        classes = "class K0:\n    pass\n" + "".join(f"class K{i}(K{i - 1}):\n    pass\n" for i in range(1, 5))
        self.assert_flagged((classes + "K3().synchronize()\n",))
        self.assert_cleared((classes + "K4().synchronize()\n",))

    def test_ac_l7_1_own_synchronize_method_decides_over_unknown_bases(self) -> None:
        self.assert_flagged((
            "from mylib import GpuThing\nclass Clock(GpuThing):\n    def synchronize(self):\n        pass\n"
            "Clock().synchronize()\n",
        ))
        self.assert_cleared((
            "from mylib import GpuThing\nclass Clock(GpuThing):\n    def run(self):\n        pass\n"
            "Clock().synchronize()\n",
        ))

    def test_ac_l7_1_dotted_import_binds_only_its_top_level_name(self) -> None:
        # `import concurrent.futures` binds `concurrent`, so a later local `futures` is an ordinary variable.
        self.assert_flagged(("import threading\nimport concurrent.futures\nfutures = threading.Barrier(2)\n"
                             "futures.synchronize()\n",))

    def test_ac_l7_cli_reports_the_mps_case(self) -> None:
        path = self.tmp / "mps_cli.py"
        path.write_text(BASE + "torch.mps.synchronize()\n", encoding="utf-8")
        self.assertIn("GPU-BENCH-01", scan_rules(path))


if __name__ == "__main__":
    unittest.main()
