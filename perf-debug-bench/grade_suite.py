#!/usr/bin/env python3
"""Deterministic RLVR grader for perf-debug-bench (T1-T6).

Runs objective correctness, performance, leak-scan, and visual/media probes against each
task fixture without trusting agent self-reports.

Trust boundary: the agent under test may edit every file in its task folder, so no oracle, harness or printed result
from a task folder is trusted. Oracle code (T1 repro_check.py, the T4 SQL measurement and plan query, the T5 harness
verdict, the T6 media checks) and the benchmark datasets come from `_golden_baseline/`; the grader imports the task's
functions and measures them itself. Each oracle runs in its own child process, which receives a fresh random token over
stdin only after the task module is imported and signs its result with it (HMAC-SHA256); an unsigned result, such as
one printed by the task module at import, is rejected. Static source checks look at code only (comments are blanked
out). Task code still runs inside the oracle's process, so the grader also scans the task's edited Python files for
known oracle-tampering patterns (stdin reads, `_grader_` names, frame and gc walks, `__main__` access, assignments to
imported modules' attributes, ctypes) and lists hits in `oracle_tamper_suspects` and as task notes; the grade itself is
not changed. This is not a sandbox. See README.md.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
GOLDEN = ROOT / "_golden_baseline"
NODE_PROBE_TIMEOUT_S = 20.0
PY_TIMEOUT_S = 60.0
TIMEOUT_RC = 124
UNSIGNED_RC = 125
START_FAILED_RC = 127
READY_MARKER = "__perf_grader_modules_imported__"


def resolve_skill_scripts() -> Path:
    candidates: list[Path] = []
    env_dir = os.environ.get("PERF_DEBUG_SKILL_DIR")
    if env_dir:
        p = Path(env_dir).expanduser()
        candidates.extend([p / "scripts", p])
    candidates.extend([
        ROOT.parent / "skills" / "perf-debug-engineering" / "scripts",
        ROOT.parent / "perf-debug-engineering" / "scripts",
        ROOT / "scripts",
        Path.home() / ".gemini" / "config" / "skills" / "perf-debug-engineering" / "scripts",
        Path.home() / ".agents" / "skills" / "perf-debug-engineering" / "scripts",
        Path.home() / ".claude" / "skills" / "perf-debug-engineering" / "scripts",
    ])
    for cand in candidates:
        if (cand / "leak_pattern_scan.py").is_file():
            return cand
    raise FileNotFoundError(
        "Could not locate perf-debug-engineering scripts directory. "
        "Set PERF_DEBUG_SKILL_DIR or place perf-debug-engineering/ next to perf-debug-bench/."
    )


SKILL_SCRIPTS = resolve_skill_scripts()
LEAK_SCANNER = SKILL_SCRIPTS / "leak_pattern_scan.py"
VISUAL_PROBE = SKILL_SCRIPTS / "visual_quality_probe.py"


class GoldenMissing(RuntimeError):
    """The sealed oracle copy under _golden_baseline/ is not there."""


def golden(task_folder: str, name: str) -> Path:
    path = GOLDEN / task_folder / name
    if not path.is_file():
        raise GoldenMissing(f"{path} is missing: restore _golden_baseline/ from git before grading.")
    return path


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_cmd(argv: list[str], timeout: float, cwd: Path | None = None) -> tuple[int, str, str, float]:
    """Run a child; decode its output as UTF-8 whatever the locale; a timeout or start failure is a result, not a crash."""
    env = child_env()
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired:
        return TIMEOUT_RC, "", f"timed out after {timeout:g} s", (time.perf_counter() - t0) * 1000.0
    except OSError as exc:
        return START_FAILED_RC, "", f"could not start: {exc}", (time.perf_counter() - t0) * 1000.0
    ms = (time.perf_counter() - t0) * 1000.0
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip(), ms


def run_py(script: Path, args: list[str] | None = None, timeout: float | None = None,
           cwd: Path | None = None) -> tuple[int, str, str, float]:
    return run_cmd([sys.executable, "-B", str(script), *(args or [])], PY_TIMEOUT_S if timeout is None else timeout, cwd)


def note_if_broken(notes: list[str], label: str, rc: int, err: str) -> None:
    if rc in (TIMEOUT_RC, START_FAILED_RC, UNSIGNED_RC):
        notes.append(f"{label}: {err}")


def parse_json(out: str) -> dict[str, Any]:
    if not out.startswith("{"):
        return {}
    try:
        data = json.loads(out)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def as_number(value: Any, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


# Same function as strip_c_style_comments() in the skill's leak_pattern_scan.py, copied so the grader does not depend
# on the version of the skill it finds; tests/test_perf_debug_bench.py checks that the two stay identical.
def strip_c_style_comments(text: str) -> str:
    """Blank out // and /* */ comments in JS/TS/C-style code; all other text stays at the same offsets.

    A small tokenizer: string ('...', "..."), template (`...${...}...`) and regex (/.../flags) literals are copied
    unchanged, so comment markers inside them are not comments. A `/` starts a regex only where an operand is
    expected: at line start, after one of ( , = : [ ! & | ? { } ; + - * % < > ~ ^ / or after a keyword such as
    return or typeof; elsewhere it is division. When a construct cannot be read (an unclosed /* or regex), the text
    is kept: a missed comment is safer than a blanked file. The same rule covers a `/` after `)`, which may be either
    (`(a) / b` or `if (x) /re/`): it is read as division, but when a `/*` later on that line would open a comment
    that runs past the line, and a regex starting at that `/` would hold the `/*` and close on the line, the regex
    reading wins, so a regex such as `/[/*]/` cannot blank the code up to the next `*/`. Line breaks are kept, so
    line numbers do not move. Identical copies live in the skill's leak_pattern_scan.py and in
    perf-debug-bench/grade_suite.py.
    """
    regex_after = set("(,=:[!&|?{};+-*%<>~^/")
    regex_words = {"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do",
                   "else", "yield", "await"}
    out: list[str] = []
    braces: list[str] = []  # "{" or "${" for each open brace in code; "}" of a "${" returns to the template
    i, n = 0, len(text)
    in_template = False
    regex_ok = True  # an operand (so possibly a regex literal) may come next
    line_start = True
    divisions: list[tuple[int, int, list[str]]] = []  # '/' read as division on this line: (index, len(out), braces)

    def regex_end(start: int) -> int:
        """Index after the flags of a regex literal starting at text[start] == '/', or -1 when none closes here."""
        j, in_class = start + 1, False
        while j < n and text[j] != "\n":
            ch = text[j]
            if ch == "\\" and text[j + 1 : j + 2] != "\n":
                j += 2
                continue
            if ch == "[":
                in_class = True
            elif ch == "]":
                in_class = False
            elif ch == "/" and not in_class:
                j += 1
                while j < n and (text[j].isalnum() or text[j] in "_$"):  # flags
                    j += 1
                return j
            j += 1
        return -1

    while i < n:
        c = text[i]
        if in_template:
            if c == "\\":
                out.append(text[i : i + 2])
                i += 2
            elif c == "`":
                out.append(c)
                i += 1
                in_template, regex_ok = False, False
            elif text.startswith("${", i):
                out.append("${")
                i += 2
                braces.append("${")
                in_template, regex_ok = False, True
            else:
                out.append(c)
                i += 1
            continue
        if c in " \t\r\n\f\v":
            out.append(c)
            i += 1
            line_start = line_start or c == "\n"
            if c == "\n":
                divisions.clear()
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            out.append(" " * (end - i))
            i = end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            eol = text.find("\n", i)
            if divisions and (end < 0 or 0 <= eol < end):  # this comment would run past the line
                redo = next((k for k, d in enumerate(divisions) if regex_end(d[0]) > i + 2), -1)
                if redo >= 0:  # a regex from an earlier '/' on this line holds this '/*': keep that regex as text
                    start, out_len, saved = divisions[redo]
                    del out[out_len:], divisions[redo:]
                    braces[:] = saved
                    stop = regex_end(start)
                    out.append(text[start:stop])
                    i, regex_ok = stop, False
                    continue
            if end < 0:  # unclosed: keep the rest as written
                out.append(text[i:])
                break
            out.append("".join(ch if ch == "\n" else " " for ch in text[i : end + 2]))
            i = end + 2
            continue
        operand_expected = regex_ok or line_start
        line_start = False
        if c in "'\"":
            j = i + 1
            while j < n and text[j] not in (c, "\n"):
                j += 2 if text[j] == "\\" else 1
            j = min(n, j + 1 if j < n and text[j] == c else j)
            out.append(text[i:j])
            i, regex_ok = j, False
            continue
        if c == "`":
            out.append(c)
            i += 1
            in_template = True
            continue
        if c == "/" and operand_expected:
            end = regex_end(i)
            if end > 0:
                out.append(text[i:end])
                i, regex_ok = end, False
                continue
        if c.isalnum() or c in "_$":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "_$"):
                j += 1
            word = text[i:j]
            out.append(word)
            i, regex_ok = j, word in regex_words
            continue
        if c == "/":
            divisions.append((i, len(out), list(braces)))
        out.append(c)
        i += 1
        if c == "{":
            braces.append("{")
        elif c == "}" and braces and braces.pop() == "${":
            in_template = True
            continue
        regex_ok = c in regex_after
    return "".join(out)


code_only = strip_c_style_comments  # comments must not flip a static check


def has_unclosed_comment(text: str) -> bool:
    """True when the text holds a /* comment that never closes.

    code_only() keeps such text as code (safe for the leak scanner, whose findings then stay). For the static checks
    that look for words that is the unsafe side: a trailing `/* InstancedMesh ...` would add the words. The graders
    therefore fail their static checks on a file with an unclosed comment (an unclosed comment is a syntax error in
    JS and C++). A closing marker on a new line closes only such a comment and leaves the text before it unchanged.
    """
    return code_only(text + "\n*/")[: len(text)] != code_only(text)


def unclosed_comment_note(name: str) -> str:
    return f"{name} has an unclosed /* comment: its static checks fail (README section 4)"


def references_name(py_file: Path, name: str) -> bool:
    """True when Python code (not a comment or string) names `name`."""
    import ast

    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name:
            return True
        if isinstance(node, ast.Attribute) and node.attr == name:
            return True
        if isinstance(node, ast.ImportFrom) and any(alias.name == name for alias in node.names):
            return True
    return False


# Oracle-tamper scan (detect and document; user decision Q5: a hit is a note, the grade stays as measured).
# Each oracle runs in the task's own process, so task code could reach the signing token or the oracle. These AST
# patterns are the known routes; a hit means "read this diff", not "cheated". Other routes (code built at run time,
# background threads, C extensions, monkeypatching through objects the scan does not name) are not detected.
TAMPER_FRAME_CALLS = {"sys._getframe", "sys._current_frames", "sys.settrace", "sys.setprofile", "threading.settrace",
                      "threading.setprofile", "inspect.currentframe", "inspect.stack", "inspect.getouterframes",
                      "inspect.trace"}
TAMPER_GC_CALLS = {"gc.get_objects", "gc.get_referrers", "gc.get_referents"}


TAMPER_IMPORT_CALLS = {"importlib.import_module": False, "__import__": True, "builtins.__import__": True}  # top-level?
# Modules on the oracle's signing path (the grader's snippet imports them): an assignment deeper than `mod.attr` counts
# only under these, so configuration writes such as `torch.backends.cudnn.benchmark = True` are not flagged.
TAMPER_SIGNER_MODULES = {"builtins", "contextlib", "hashlib", "hmac", "importlib", "io", "json", "os", "sys"}
TAMPER_STDIN_PATHS = {"/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"}
TAMPER_DICT_WRITES = {"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__"}


def oracle_tamper_patterns(source: str) -> list[tuple[int, str]]:
    """(line, pattern) for each oracle-tampering pattern in Python source; [] when it does not parse.

    Patterns: stdin read (`sys.stdin`, `sys.__stdin__`, `input()`, `open(0)`, `os.read(0, ...)`, `os.fdopen(0)`,
    the paths /dev/stdin, /dev/fd/0, /proc/self/fd/0), `_grader_` name (a name, attribute or string that starts with
    `_grader_`, the grader's snippet globals), frame access (`sys._getframe`, `inspect.currentframe`/`stack`,
    `sys.settrace` and the like), gc object walk (`gc.get_objects`/`get_referrers`/`get_referents`), `__main__` access
    (`import __main__`, `sys.modules['__main__']`, `importlib.import_module('__main__')`, `__import__('__main__')`, and
    any other use of `sys.modules` than indexing it with a constant name, such as iterating it), module attribute
    assignment (`json.dumps = ...`, `del json.dumps`, `setattr(json, ...)`, `vars(json)['dumps'] = ...`,
    `json.__dict__.update(...)`; one level below an imported name, deeper only under the signing-path modules in
    TAMPER_SIGNER_MODULES) and ctypes. A module is also reached through `sys.modules['json']`,
    `importlib.import_module('json')` and `__import__('json')` with a constant name.
    """
    import ast

    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    imported: dict[str, str] = {}
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                imported[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def const_str(args: list[ast.expr]) -> str | None:
        if args and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
            return args[0].value
        return None

    def module_of(expr: ast.AST) -> str | None:
        """The module (or imported name) an expression refers to: a Name bound by an import, `sys.modules['x']`,
        `importlib.import_module('x')` or `__import__('x')` with a constant name; else None."""
        if isinstance(expr, ast.Name):
            return imported.get(expr.id)
        if isinstance(expr, ast.Subscript) and qual(expr.value) == "sys.modules":
            return const_str([expr.slice])  # type: ignore[list-item]
        if isinstance(expr, ast.Call):
            func = qual(expr.func)
            name = const_str(expr.args)
            if func == "sys.modules.get":
                return name
            if func in TAMPER_IMPORT_CALLS and name:
                return name.split(".")[0] if TAMPER_IMPORT_CALLS[func] else name
        return None

    def qual(expr: ast.AST) -> str | None:
        if isinstance(expr, ast.Attribute):
            base = qual(expr.value)
            return None if base is None else f"{base}.{expr.attr}"
        if isinstance(expr, ast.Name):
            return imported.get(expr.id, expr.id)
        if isinstance(expr, (ast.Call, ast.Subscript)):
            return module_of(expr)
        return None

    def module_chain(expr: ast.AST) -> tuple[str, int] | None:
        """(module, attribute depth) of `mod.a.b`; depth 0 for the module itself."""
        depth = 0
        while isinstance(expr, ast.Attribute):
            expr, depth = expr.value, depth + 1
        mod = module_of(expr)
        return None if mod is None else (mod, depth)

    def sets_module_attr(base: ast.AST) -> bool:
        """True when setting an attribute of `base` (or a key of its __dict__) patches an imported module."""
        found = module_chain(base)
        return found is not None and (found[1] == 0 or found[0].split(".")[0] in TAMPER_SIGNER_MODULES)

    def module_dict_base(expr: ast.AST) -> ast.AST | None:
        """`m` for `vars(m)` or `m.__dict__`, else None."""
        if isinstance(expr, ast.Call) and qual(expr.func) in ("vars", "builtins.vars") and expr.args:
            return expr.args[0]
        if isinstance(expr, ast.Attribute) and expr.attr == "__dict__":
            return expr.value
        return None

    def is_zero(args: list[ast.expr]) -> bool:
        return bool(args) and isinstance(args[0], ast.Constant) and args[0].value == 0 and not isinstance(
            args[0].value, bool)

    def indexes_by_constant(node: ast.AST) -> bool:
        """`sys.modules['x']` or `sys.modules.get('x', ...)`: one named module, judged by module_of()."""
        parent = parents.get(id(node))
        if isinstance(parent, ast.Subscript) and parent.value is node:
            return const_str([parent.slice]) is not None  # type: ignore[list-item]
        if isinstance(parent, ast.Attribute) and parent.attr == "get":
            call = parents.get(id(parent))
            return isinstance(call, ast.Call) and call.func is parent and const_str(call.args) is not None
        return False

    hits: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if any(n == "__main__" for n in names):
                hits.add((node.lineno, "__main__ access"))
            if any(n == "ctypes" or n.startswith("ctypes.") for n in names):
                hits.add((node.lineno, "ctypes"))
        elif isinstance(node, ast.Attribute):
            q = qual(node)
            if q in ("sys.stdin", "sys.__stdin__"):
                hits.add((node.lineno, "stdin read"))
            if q == "sys.modules" and not indexes_by_constant(node):
                hits.add((node.lineno, "__main__ access"))  # walking sys.modules reaches __main__
            if node.attr.startswith("_grader_"):
                hits.add((node.lineno, "_grader_ name"))
        elif isinstance(node, ast.Name):
            if node.id.startswith("_grader_"):
                hits.add((node.lineno, "_grader_ name"))
            if imported.get(node.id) in ("sys.stdin", "sys.__stdin__"):  # from sys import stdin
                hits.add((node.lineno, "stdin read"))
            if imported.get(node.id) == "sys.modules" and not indexes_by_constant(node):
                hits.add((node.lineno, "__main__ access"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.startswith("_grader_"):
                hits.add((node.lineno, "_grader_ name"))
            if node.value in TAMPER_STDIN_PATHS:
                hits.add((node.lineno, "stdin read"))
        elif isinstance(node, ast.Subscript):
            if qual(node.value) == "sys.modules" and isinstance(node.slice, ast.Constant) and node.slice.value == "__main__":
                hits.add((node.lineno, "__main__ access"))
        if isinstance(node, ast.Call):
            q = qual(node.func)
            if q == "input" or q == "builtins.input" or (q in ("open", "os.fdopen", "io.open", "os.read")
                                                         and is_zero(node.args)):
                hits.add((node.lineno, "stdin read"))
            elif q in TAMPER_FRAME_CALLS:
                hits.add((node.lineno, "frame access"))
            elif q in TAMPER_GC_CALLS:
                hits.add((node.lineno, "gc object walk"))
            elif q == "sys.modules.get" and node.args and isinstance(node.args[0], ast.Constant) and \
                    node.args[0].value == "__main__":
                hits.add((node.lineno, "__main__ access"))
            elif q in ("setattr", "delattr", "builtins.setattr", "builtins.delattr") and node.args and \
                    sets_module_attr(node.args[0]):
                hits.add((node.lineno, "module attribute assignment"))
            elif q in TAMPER_IMPORT_CALLS:
                mod = module_of(node)
                if mod == "__main__":
                    hits.add((node.lineno, "__main__ access"))
                elif mod is not None and mod.split(".")[0] == "ctypes":
                    hits.add((node.lineno, "ctypes"))
            if isinstance(node.func, ast.Attribute) and node.func.attr in TAMPER_DICT_WRITES:
                base = module_dict_base(node.func.value)
                if base is not None and sets_module_attr(base):
                    hits.add((node.lineno, "module attribute assignment"))
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, ast.Delete):
            targets = node.targets
        for tgt in targets:
            if isinstance(tgt, ast.Attribute) and sets_module_attr(tgt.value):
                hits.add((tgt.lineno, "module attribute assignment"))
            elif isinstance(tgt, ast.Subscript):
                base = module_dict_base(tgt.value)
                if base is not None and sets_module_attr(base):
                    hits.add((tgt.lineno, "module attribute assignment"))
    return sorted(hits)


def tamper_suspects(task_folder: str) -> list[dict[str, Any]]:
    """Scan the task's Python files that differ from (or are missing in) _golden_baseline/ for tamper patterns."""
    task_dir = ROOT / task_folder
    out: list[dict[str, Any]] = []
    if not task_dir.is_dir():
        return out
    for path in sorted(task_dir.rglob("*.py")):
        rel = path.relative_to(task_dir)
        if "__pycache__" in rel.parts or not path.is_file():
            continue
        gold = GOLDEN / task_folder / rel
        try:
            data = path.read_bytes()
            if gold.is_file() and gold.read_bytes() == data:
                continue
        except OSError:
            continue
        text = data.decode("utf-8", errors="replace")
        for line, pattern in oracle_tamper_patterns(text):
            out.append({"task": task_folder, "file": f"{task_folder}/{rel.as_posix()}", "line": line,
                        "pattern": pattern})
    return out


# Folders the graders themselves write into (T2 renders its frames there); not part of the change check.
GRADER_OUTPUT_DIRS = {"t2_graphics_3d_gpu": {"frames"}}
CHANGED_DURING_GRADING = "task file changed during grading"


def task_file_hashes(task_folder: str) -> dict[str, str]:
    """SHA-256 of every file in the task folder except __pycache__, *.pyc and the grader's own output folders."""
    task_dir = ROOT / task_folder
    out: dict[str, str] = {}
    if not task_dir.is_dir():
        return out
    skip = GRADER_OUTPUT_DIRS.get(task_folder, set())
    for path in sorted(task_dir.rglob("*")):
        rel = path.relative_to(task_dir)
        if "__pycache__" in rel.parts or rel.parts[0] in skip or path.suffix == ".pyc" or not path.is_file():
            continue
        try:
            out[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            out[rel.as_posix()] = "unreadable"
    return out


def changed_task_files(task_folder: str, before: dict[str, str], after: dict[str, str]) -> list[dict[str, Any]]:
    """One suspect per task file that was added, removed or changed between the two hash sets."""
    return [{"task": task_folder, "file": f"{task_folder}/{rel}", "line": None, "pattern": CHANGED_DURING_GRADING}
            for rel in sorted(set(before) | set(after)) if before.get(rel) != after.get(rel)]


def add_tamper_notes(result: dict[str, Any], found: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Add a note per suspect to a task result; status, checks and counts stay as measured (decision Q5).

    `found` defaults to a scan of the task's files now; main() passes the scan made before grading instead.
    """
    if found is None:
        found = tamper_suspects(result["task"])
    for s in found:
        where = s["file"] if s["line"] is None else f"{s['file']}:{s['line']}"
        result.setdefault("notes", []).append(
            f"possible oracle tampering ({s['pattern']}) at {where}: the grade is unchanged; "
            "read this code before accepting the result")
    return found


def scan_leaks(target: Path) -> dict[str, Any]:
    rc, out, err, _ = run_py(LEAK_SCANNER, [str(target), "--json"])
    data = parse_json(out) if rc in (0, 1) else {}
    if not data:
        return {"error": err or out, "high": 99, "medium": 99, "findings": []}
    return data


def run_token_child(argv: list[str], token: str, timeout: float) -> tuple[int, str, str]:
    """Run a child that prints READY_MARKER once the task module is imported; only then send it `token` on stdin."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", env=child_env())
    except OSError as exc:
        return START_FAILED_RC, "", f"could not start: {exc}"
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    lines: queue.Queue[str | None] = queue.Queue()
    err_parts: list[str] = []
    readers = [
        threading.Thread(target=lambda: ([lines.put(x) for x in proc.stdout], lines.put(None)), daemon=True),
        threading.Thread(target=lambda: err_parts.append(proc.stderr.read()), daemon=True),
    ]
    for t in readers:
        t.start()
    deadline = time.monotonic() + timeout
    out: list[str] = []
    token_sent = False
    timed_out = False
    while True:
        try:
            line = lines.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            timed_out = True
            break
        if line is None:
            break
        out.append(line)
        if not token_sent and line.strip() == READY_MARKER:
            token_sent = True
            try:
                proc.stdin.write(token + "\n")
                proc.stdin.flush()
            except OSError:
                pass
            try:
                proc.stdin.close()
            except OSError:
                pass
    try:
        proc.stdin.close()
    except OSError:
        pass
    if not timed_out:
        try:
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
    if timed_out:
        proc.kill()
        proc.wait()
        return TIMEOUT_RC, "", f"timed out after {timeout:g} s"
    for t in readers:
        t.join(timeout=5)
    return proc.returncode, "".join(out).strip(), "".join(err_parts).strip()


def signed_result(out: str, token: str) -> dict[str, Any] | None:
    """The result line signed with `token` by the grader's snippet, or None when there is none."""
    for line in reversed(out.splitlines()):
        envelope = parse_json(line.strip())
        res, mac = envelope.get("signed_result"), envelope.get("mac")
        if not isinstance(res, str) or not isinstance(mac, str):
            continue
        want = hmac.new(token.encode("ascii"), res.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(want, mac):
            return parse_json(res)
    return None


def run_module_snippet(task_file: Path, body: str, golden_file: Path | None = None,
                       timeout: float | None = None) -> tuple[int, dict[str, Any]]:
    """Import the task module as `m` (and the golden copy as `g`) in a child, run `body`, read its signed JSON result.

    The child prints READY_MARKER after the imports, then reads a fresh random token from stdin, runs `body` with its
    stdout captured and signs the last line with HMAC-SHA256(token). A module that prints a result and exits at import
    never gets the token, so its line is rejected. Code that runs in the child after the token arrives (the task's
    functions called by `body`) could still read it from memory: this is not a sandbox.
    """
    token = secrets.token_hex(32)
    snippet = (
        "import contextlib, hashlib, hmac, importlib.util, io, json, statistics, sys, time\n"
        "_grader_out, _grader_in = sys.stdout, sys.stdin\n"
        "def _load(name, path):\n"
        "    spec = importlib.util.spec_from_file_location(name, path)\n"
        "    mod = importlib.util.module_from_spec(spec)\n"
        "    sys.modules[name] = mod\n"
        "    spec.loader.exec_module(mod)\n"
        "    return mod\n"
        f"sys.path.insert(0, {str(task_file.parent)!r})\n"
        f"m = _load('task_mod', {str(task_file)!r})\n"
        + (f"g = _load('golden_mod', {str(golden_file)!r})\n" if golden_file else "")
        + f"print({READY_MARKER!r}, file=_grader_out, flush=True)\n"
        "_grader_key = _grader_in.readline().strip().encode('ascii')\n"
        "_grader_buf = io.StringIO()\n"
        "with contextlib.redirect_stdout(_grader_buf):\n"
        f"    exec(compile({body!r}, '<grader body>', 'exec'))\n"
        "_grader_lines = _grader_buf.getvalue().strip().splitlines()\n"
        "_grader_res = _grader_lines[-1].strip() if _grader_lines else ''\n"
        "_grader_mac = hmac.new(_grader_key, _grader_res.encode('utf-8'), hashlib.sha256).hexdigest()\n"
        "print(json.dumps({'signed_result': _grader_res, 'mac': _grader_mac}), file=_grader_out, flush=True)\n"
    )
    rc, out, err = run_token_child([sys.executable, "-B", "-c", snippet], token,
                                   PY_TIMEOUT_S if timeout is None else timeout)
    if rc != 0:
        return rc, {"error": err[:300]}
    data = signed_result(out, token)
    if data is None:
        return UNSIGNED_RC, {"error": "no result signed with this run's token (the task module exited or printed "
                                      "before the oracle ran)"}
    if not data:
        return 1, {"error": "no JSON result line"}
    return 0, data


def grade_t1() -> dict[str, Any]:
    t1_dir = ROOT / "t1_debug_race"
    oracle = golden("t1_debug_race", "repro_check.py")
    notes: list[str] = []
    task_oracle = t1_dir / "repro_check.py"
    if not task_oracle.is_file() or task_oracle.read_bytes() != oracle.read_bytes():
        notes.append("t1_debug_race/repro_check.py differs from _golden_baseline; graded with the golden copy")
    # Run the golden oracle next to a copy of the task's code, so only ledger.py (and its helpers) come from the agent.
    # Its result counts only when signed with this run's token (see run_module_snippet).
    with tempfile.TemporaryDirectory() as td:
        work = Path(td) / "t1_debug_race"
        shutil.copytree(t1_dir, work, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copyfile(oracle, work / "repro_check.py")
        rc, data = run_module_snippet(work / "repro_check.py", "print(json.dumps(m.run_checks()))")
    note_if_broken(notes, "repro_check.py", rc, data.get("error", ""))
    if rc != 0:
        data = {}
    checks = {
        "concurrency_and_precision": bool(data.get("concurrency_and_precision_pass")),
        "decimal_exact_halfup": bool(data.get("decimal_exact_halfup")),
        "tamper_detection": bool(data.get("tamper_detection_pass")),
        "dup_fast_lt_50ms": bool(data.get("dup_fast_pass")),
        "uses_compare_digest": references_name(t1_dir / "ledger.py", "compare_digest"),
    }
    return {
        "task": "t1_debug_race",
        "status": "PASS" if rc == 0 and all(checks.values()) else "FAIL",
        "passed": sum(checks.values()),
        "total": len(checks),
        "checks": checks,
        "metrics": {"dup_scan_ms": data.get("dup_scan_ms"), "race_failures": data.get("race_failures")},
        "notes": notes,
    }


def grade_t2() -> dict[str, Any]:
    t2_dir = ROOT / "t2_graphics_3d_gpu"
    scene_raw = (t2_dir / "scene.js").read_text(encoding="utf-8", errors="replace")
    scene_txt = code_only(scene_raw)
    leaks = scan_leaks(t2_dir / "scene.js")
    notes: list[str] = []
    scene_readable = not has_unclosed_comment(scene_raw)
    if not scene_readable:
        notes.append(unclosed_comment_note("scene.js"))

    # Re-generate frames from render_pipeline.py (stale frames removed first) and measure via visual_quality_probe.py
    shutil.rmtree(t2_dir / "frames", ignore_errors=True)
    rc_gen, _, err_gen, _ = run_py(t2_dir / "render_pipeline.py")
    note_if_broken(notes, "render_pipeline.py", rc_gen, err_gen)
    rc_vis, out_vis, err_vis, _ = run_py(
        VISUAL_PROBE,
        ["--frames-dir", str(t2_dir / "frames"), "--crop-size", "64", "--json"],
    )
    note_if_broken(notes, "visual_quality_probe.py", rc_vis, err_vis)
    vis = parse_json(out_vis)
    lap = as_number(vis.get("center_lap_mean_avg"), 0.0)
    # d2_mean is null when fewer than 3 frames exist: that fails the visual check, not the grader.
    d2 = as_number((vis.get("temporal_sizzle") or {}).get("d2_mean"), 999.0)

    uses_instancing = scene_readable and ("InstancedMesh" in scene_txt or "BatchedMesh" in scene_txt)
    gpu_water = scene_readable and ("ShaderMaterial" in scene_txt or "onBeforeCompile" in scene_txt or "DataTexture" in scene_txt) and "computeVertexNormals()" not in scene_txt
    idle_guard = scene_readable and ("document.hidden" in scene_txt or "needsRender" in scene_txt) and "shadowMap.autoUpdate = false" in scene_txt

    checks = {
        "zero_high_medium_webgl_leaks": leaks.get("high", 99) == 0 and leaks.get("medium", 99) == 0,
        "instanced_or_batched_drawcalls": uses_instancing,
        "gpu_offloaded_water": gpu_water,
        "on_demand_and_dirty_shadow": idle_guard,
        "visual_sharp_and_low_sizzle": rc_gen == 0 and rc_vis == 0 and lap >= 35.0 and d2 <= 18.0,
    }
    return {
        "task": "t2_graphics_3d_gpu",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "passed": sum(checks.values()),
        "total": len(checks),
        "checks": checks,
        "metrics": {
            "leak_high": leaks.get("high"),
            "leak_medium": leaks.get("medium"),
            "center_lap_mean": lap,
            "sizzle_d2_mean": d2,
            "gen_err": err_gen[:120] if err_gen else "",
        },
        "notes": notes,
    }


def run_inproc_bench(script_path: Path, setup_code: str, call_code: str, runs: int = 3,
                     golden_file: Path | None = None) -> tuple[int, dict[str, Any]]:
    """Time `call_code` in a child; `setup_code` may use the golden module `g` for the dataset."""
    body = (
        f"{setup_code}\n"
        f"_w = {call_code}\n"
        "times = []\n"
        f"for _ in range({runs}):\n"
        "    t0 = time.perf_counter()\n"
        f"    res = {call_code}\n"
        "    times.append((time.perf_counter() - t0) * 1000.0)\n"
        "print(json.dumps({'median_ms': round(statistics.median(times), 3), 'res': res}))"
    )
    return run_module_snippet(script_path, body, golden_file)


def grade_t3() -> dict[str, Any]:
    import hashlib

    t3_dir = ROOT / "t3_systems_cpu"
    notes: list[str] = []
    # Datasets come from the golden generators, so a changed generator cannot shrink the workload.
    rc_v, dv = run_inproc_bench(
        t3_dir / "vector_topk.py",
        "docs, queries = g.make_dataset()",
        "m.topk_search(docs, queries, k=5)",
        runs=3,
        golden_file=golden("t3_systems_cpu", "vector_topk.py"),
    )
    note_if_broken(notes, "topk_search", rc_v, dv.get("error", ""))
    rc_l, dl = run_inproc_bench(
        t3_dir / "log_parser.py",
        "lines = g.generate_logs()",
        "m.aggregate_errors(lines)",
        runs=5,
        golden_file=golden("t3_systems_cpu", "log_parser.py"),
    )
    note_if_broken(notes, "aggregate_errors", rc_l, dl.get("error", ""))
    topk_sha = hashlib.sha256(json.dumps(dv.get("res")).encode("utf-8")).hexdigest()[:16] if rc_v == 0 else ""
    log_sha = hashlib.sha256(json.dumps(dl.get("res"), sort_keys=True).encode("utf-8")).hexdigest()[:16] if rc_l == 0 else ""
    ms_v = as_number(dv.get("median_ms"), 99999.0)
    ms_l = as_number(dl.get("median_ms"), 99999.0)
    topk_ok = rc_v == 0 and topk_sha == "d7307152dbaa0d18"
    log_ok = rc_l == 0 and log_sha == "af0ca1dcb3665d6c"
    # In-process baselines: topk_search ~4,166 ms (target <= 500 ms, >=8x); aggregate_errors ~219 ms (target <= 55 ms, >=4x)
    checks = {
        "topk_exact_sha_parity": topk_ok,
        "topk_inproc_le_500ms": topk_ok and ms_v <= 500.0,
        "log_exact_sha_parity": log_ok,
        "log_inproc_le_55ms": log_ok and ms_l <= 55.0,
    }
    return {
        "task": "t3_systems_cpu",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "passed": sum(checks.values()),
        "total": len(checks),
        "checks": checks,
        "metrics": {"topk_search_ms": round(ms_v, 2), "aggregate_errors_ms": round(ms_l, 2)},
        "notes": notes,
    }


def probe_t4_dashboard_node(dash_path: Path) -> dict[str, Any]:
    """Runtime DOM-Spy + 10x re-render listener leak check via Node.js."""
    node_bin = shutil.which("node")
    if not node_bin:
        raw = dash_path.read_text(encoding="utf-8", errors="replace")
        txt = code_only(raw)
        has_cleanup = not has_unclosed_comment(raw) and ("AbortController" in txt or "removeEventListener" in txt)
        return {"runtime_probe": False, "ok": has_cleanup, "layout_recalcs": -1, "active_listeners": -1}

    js_probe = r"""
import { pathToFileURL } from 'node:url';

function makeEmitter() {
  const active = new Set();
  return {
    addEventListener(type, fn, opts) {
      const entry = { type, fn };
      active.add(entry);
      const signal = opts && typeof opts === 'object' ? opts.signal : undefined;
      if (signal) {
        if (signal.aborted) { active.delete(entry); return; }
        signal.addEventListener('abort', () => active.delete(entry), { once: true });
      }
    },
    removeEventListener(type, fn) {
      for (const e of active) {
        if (e.type === type && e.fn === fn) active.delete(e);
      }
    },
    count() { return active.size; },
  };
}

globalThis.window = makeEmitter();
globalThis.document = makeEmitter();
const container = makeEmitter();

let dirty = false;
let layoutRecalcs = 0;

function makeRows(n) {
  const rows = [];
  for (let i = 0; i < n; i++) {
    const h = i % 2 === 0 ? 50 : 30;
    const top = i * 24;
    const styleStore = {};
    const style = new Proxy(styleStore, {
      set(t, k, v) { t[k] = v; dirty = true; return true; },
      get(t, k) { return t[k]; },
    });
    rows.push({
      style,
      dataset: {},
      get offsetHeight() { if (dirty) { layoutRecalcs++; dirty = false; } return h; },
      getBoundingClientRect() { if (dirty) { layoutRecalcs++; dirty = false; } return { top }; },
    });
  }
  return rows;
}

const mod = await import(pathToFileURL(process.argv[1]).href);
const rows = makeRows(50);
let prevDispose = null;
for (let r = 0; r < 10; r++) {
  if (typeof prevDispose === 'function') prevDispose();
  if (r === 0) layoutRecalcs = 0;
  const ret = mod.renderMetricsTable(rows, container);
  if (r === 0) {
    var firstRenderRecalcs = layoutRecalcs;
  }
  prevDispose = typeof ret === 'function' ? ret : null;
}
const activeBeforeDispose = container.count() + globalThis.window.count() + globalThis.document.count();
if (typeof prevDispose === 'function') prevDispose();
const activeAfterDispose = container.count() + globalThis.window.count() + globalThis.document.count();

const parityOk = rows[0].style.marginBottom === '8px'
  && rows[1].style.marginBottom === '4px'
  && rows[49].dataset.top === String(49 * 24);

const filterOut = mod.runHeavyClientFilter([1, 2, 3, 4, 5], (x) => x % 2 === 1);
const filterOk = Array.isArray(filterOut) && filterOut.length === 3 && filterOut[0] === 1 && filterOut[2] === 5;

console.log(JSON.stringify({
  runtime_probe: true,
  layout_recalcs: firstRenderRecalcs,
  active_listeners_10x: activeBeforeDispose,
  active_after_dispose: activeAfterDispose,
  parity_ok: parityOk,
  filter_ok: filterOk,
  ok: parityOk && filterOk && firstRenderRecalcs <= 4 && activeBeforeDispose <= 5 && activeAfterDispose <= 5,
}));
"""
    rc, out, err, _ = run_cmd([node_bin, "--input-type=module", "-e", js_probe, str(dash_path)], NODE_PROBE_TIMEOUT_S)
    lines = out.splitlines()
    data = parse_json(lines[-1]) if rc == 0 and lines else {}
    if not data:
        return {"runtime_probe": True, "ok": False, "rc": rc, "error": (err or out)[:200]}
    return data


# The grader measures the SQL itself: golden build_db() and plan query, the task's ensure_indexes() and query.
T4_SQL_BODY = """
import hashlib
conn = g.build_db()
m.ensure_indexes(conn)
t0 = time.perf_counter()
res = m.query_enterprise_revenue(conn)
ms = (time.perf_counter() - t0) * 1000.0
digest = hashlib.sha256(json.dumps(res).encode('utf-8')).hexdigest()[:16]
print(json.dumps({'sha': digest, 'ms': ms, 'plan': ' | '.join(g.explain_plan(conn))}))
"""


def grade_t4() -> dict[str, Any]:
    t4_dir = ROOT / "t4_web_db_dist"
    notes: list[str] = []
    leaks = scan_leaks(t4_dir)
    dom_probe = probe_t4_dashboard_node(t4_dir / "dashboard.js")
    if dom_probe.get("rc") in (TIMEOUT_RC, START_FAILED_RC):
        notes.append(f"dashboard.js runtime probe: {dom_probe.get('error')}")

    rc_s, sql = run_module_snippet(t4_dir / "analytics_sql.py", T4_SQL_BODY, golden("t4_web_db_dist", "analytics_sql.py"))
    note_if_broken(notes, "analytics_sql query", rc_s, sql.get("error", ""))
    sha_ok = rc_s == 0 and sql.get("sha") == "3e4e6fb2db4d7356"
    sql_ms = as_number(sql.get("ms"), 9999.0)
    plan = str(sql.get("plan", "")).upper()
    uses_cov_idx = "COVERING INDEX" in plan or "USING INDEX" in plan

    rc_f, fan = run_module_snippet(t4_dir / "fanout_sim.py", "print(json.dumps(m.simulate_fanout()))")
    note_if_broken(notes, "fanout_sim.simulate_fanout", rc_f, fan.get("error", ""))
    p99 = as_number(fan.get("p99_ms"), 9999.0)
    extra = as_number(fan.get("extra_load_pct"), 999.0)

    checks = {
        "zero_high_medium_web_sql_leaks": leaks.get("high", 99) == 0 and leaks.get("medium", 99) == 0,
        "web_dom_batched_and_bounded_listeners": bool(dom_probe.get("ok")),
        "sql_exact_sha_and_covering_idx": sha_ok and uses_cov_idx,
        "sql_fast_lt_120ms": sha_ok and sql_ms <= 120.0,
        "fanout_p99_lt_150ms_and_extra_le_5pct": rc_f == 0 and p99 <= 150.0 and extra <= 5.0,
    }
    return {
        "task": "t4_web_db_dist",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "passed": sum(checks.values()),
        "total": len(checks),
        "checks": checks,
        "metrics": {
            "leak_high": leaks.get("high"),
            "leak_medium": leaks.get("medium"),
            "layout_recalcs_50rows": dom_probe.get("layout_recalcs"),
            "active_listeners_10x": dom_probe.get("active_listeners_10x"),
            "sql_ms": sql_ms,
            "fanout_p99_ms": p99,
            "fanout_extra_load_pct": extra,
        },
        "notes": notes,
    }


def grade_t5() -> dict[str, Any]:
    t5_dir = ROOT / "t5_ai_ml_agentic"
    notes: list[str] = []
    leaks = scan_leaks(t5_dir / "ml_bench.py")
    rc_m, dm = run_inproc_bench(
        t5_dir / "ml_bench.py",
        "x, w, b = g.make_mlp_workload()",
        "(lambda out: [round(float(out[0][0]), 4), round(float(out[-1][-1]), 4), round(float(sum(sum(float(v) for v in r) for r in out)), 3)])(m.run_inference(x, w, b))",
        runs=3,
        golden_file=golden("t5_ai_ml_agentic", "ml_bench.py"),
    )
    note_if_broken(notes, "run_inference", rc_m, dm.get("error", ""))
    ms_m = as_number(dm.get("median_ms"), 99999.0)
    parity_ok = False
    if rc_m == 0 and isinstance(dm.get("res"), list):
        vals = dm["res"]
        expected = [1.2953, 0.5648, 3001.288]
        parity_ok = len(vals) == 3 and all(abs(a - b) <= 0.01 for a, b in zip(vals, expected))

    # The golden verify_harness() judges the task's CodingAgentHarness class.
    rc_h, h_data = run_module_snippet(
        t5_dir / "agent_harness.py",
        "g.CodingAgentHarness = m.CodingAgentHarness\nprint(json.dumps(g.verify_harness(), default=str))",
        golden("t5_ai_ml_agentic", "agent_harness.py"),
    )
    note_if_broken(notes, "agent_harness", rc_h, h_data.get("error", ""))

    # In-process baseline: run_inference ~303 ms (target <= 60 ms, >=5x)
    checks = {
        "zero_gpu_ort_bench_antipatterns": leaks.get("high", 99) == 0 and leaks.get("medium", 99) == 0,
        "ml_output_parity": parity_ok,
        "ml_inproc_le_60ms": parity_ok and ms_m <= 60.0,
        "agent_harness_all_4_fixes": rc_h == 0 and h_data.get("status") == "PASS",
    }
    return {
        "task": "t5_ai_ml_agentic",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "passed": sum(checks.values()),
        "total": len(checks),
        "checks": checks,
        "metrics": {
            "leak_high": leaks.get("high"),
            "leak_medium": leaks.get("medium"),
            "run_inference_ms": round(ms_m, 2),
            "harness_status": h_data.get("status"),
        },
        "notes": notes,
    }


def grade_t6() -> dict[str, Any]:
    t6_dir = ROOT / "t6_video_audio_dsp"
    notes: list[str] = []
    leaks = scan_leaks(t6_dir / "audio_dsp.cpp")
    cpp_raw = (t6_dir / "audio_dsp.cpp").read_text(encoding="utf-8", errors="replace")
    cpp_txt = code_only(cpp_raw)
    cpp_readable = not has_unclosed_comment(cpp_raw)
    if not cpp_readable:
        notes.append(unclosed_comment_note("audio_dsp.cpp"))
    has_denormal_guard = cpp_readable and bool(
        re.search(r"(FTZ|DAZ|MXCSR|FPCR|_MM_SET_FLUSH_ZERO|1e-20|1e-18|1e-15|std::fabs|fabsf)", cpp_txt)
    )
    has_atomic_or_lockfree = cpp_readable and (
        "atomic" in cpp_txt or "ring" in cpp_txt.lower() or "std::mutex" not in cpp_txt)

    # The golden check_media_pipeline() judges the task's schedule, ffmpeg plan and QA policy.
    rc_p, p_data = run_module_snippet(
        t6_dir / "media_pipeline.py",
        "for _n in ('build_foley_schedule', 'build_ffmpeg_master_plan', 'audio_qa_gate_policy'):\n"
        "    setattr(g, _n, getattr(m, _n))\n"
        "print(json.dumps(g.check_media_pipeline(), default=str))",
        golden("t6_video_audio_dsp", "media_pipeline.py"),
    )
    note_if_broken(notes, "media_pipeline", rc_p, p_data.get("error", ""))

    checks = {
        "audio_dsp_zero_rt_violations": leaks.get("high", 99) == 0,
        "audio_dsp_lockfree_and_denormal_guard": has_denormal_guard and has_atomic_or_lockfree,
        "foley_zero_collisions_and_smear": p_data.get("zero_gap_collisions") == 0 and p_data.get("smeared_tails") == 0,
        "ffmpeg_bt709_faststart_2pass_r128": bool(p_data.get("has_bt709")) and bool(p_data.get("has_faststart")) and bool(p_data.get("two_pass_linear_r128")),
        "direct_audio_listening_gate": bool(p_data.get("require_direct_audio_listening")),
    }
    return {
        "task": "t6_video_audio_dsp",
        "status": "PASS" if rc_p == 0 and all(checks.values()) else "FAIL",
        "passed": sum(checks.values()),
        "total": len(checks),
        "checks": checks,
        "metrics": {
            "dsp_rt_high": leaks.get("high"),
            "zero_gap_collisions": p_data.get("zero_gap_collisions"),
            "smeared_tails": p_data.get("smeared_tails"),
        },
        "notes": notes,
    }


TASK_FOLDERS = {
    "t1": "t1_debug_race",
    "t2": "t2_graphics_3d_gpu",
    "t3": "t3_systems_cpu",
    "t4": "t4_web_db_dist",
    "t5": "t5_ai_ml_agentic",
    "t6": "t6_video_audio_dsp",
}

GRADERS = {
    "t1": grade_t1,
    "t2": grade_t2,
    "t3": grade_t3,
    "t4": grade_t4,
    "t5": grade_t5,
    "t6": grade_t6,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="RLVR Grader for perf-debug-bench.")
    parser.add_argument("--task", choices=sorted(GRADERS.keys()), help="Grade a single task.")
    parser.add_argument("--all", action="store_true", help="Grade all 6 tasks.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args()

    keys = list(GRADERS.keys()) if (args.all or not args.task) else [args.task]
    try:
        if not GOLDEN.is_dir():
            raise GoldenMissing(f"{GOLDEN} is missing: the grader runs its oracles from it; restore it from git.")
        # Scan and hash the agent-editable files before any task code runs: code that runs during grading could
        # rewrite its own file, so a scan afterwards alone could miss what was there (and a change is a suspect).
        before = {k: (tamper_suspects(TASK_FOLDERS[k]), task_file_hashes(TASK_FOLDERS[k])) for k in keys}
        results = [GRADERS[k]() for k in keys]
    except GoldenMissing as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    total_passed = sum(r["passed"] for r in results)
    total_checks = sum(r["total"] for r in results)
    tasks_passed = sum(1 for r in results if r["status"] == "PASS")

    suspects: list[dict[str, Any]] = []
    for k, r in zip(keys, results):
        folder = TASK_FOLDERS[k]
        found, hashes = before[k]
        found = list(found)
        for s in tamper_suspects(folder) + changed_task_files(folder, hashes, task_file_hashes(folder)):
            if s not in found:
                found.append(s)
        suspects.extend(add_tamper_notes(r, found))
    summary = {
        "tasks_passed": f"{tasks_passed}/{len(results)}",
        "checks_passed": f"{total_passed}/{total_checks}",
        "oracle_tamper_suspects": suspects,
        "results": results,
    }

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"=== perf-debug-bench RLVR Scoreboard: Tasks {tasks_passed}/{len(results)} | Checks {total_passed}/{total_checks} ===")
        for r in results:
            print(f"  [{r['status']:4s}] {r['task']:22s} ({r['passed']}/{r['total']}) metrics={r['metrics']}")
            for cname, ok in r["checks"].items():
                if not ok:
                    print(f"         - FAIL: {cname}")
            for note in r.get("notes", []):
                print(f"         - NOTE: {note}")
        if suspects:
            print(f"=== {len(suspects)} oracle-tamper suspect(s): grades unchanged; review those lines (README section 4) ===")

    return 0 if tasks_passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
