#!/usr/bin/env python3
"""Static resource-leak and cross-domain performance anti-pattern scanner.

Zero-dependency Python 3.10+ scanner covering:
- WebGL / Three.js GPU allocations without .dispose() or webglcontextlost handler
- Browser Forced Synchronous Layout (read-after-write in loops) & leaked listeners/timers
- GPU benchmarking traps (PyTorch timing without cuda.Event / L2 flush, ORT without IoBinding). A `.synchronize()`
  counts as a CUDA sync unless the file proves its receiver is not CUDA: torch.mps/torch.xpu, an instance of a class
  defined in the file (without a decorator, metaclass, `__getattr__`/`__getattribute__` or class-body `synchronize =`
  alias, any of which makes it unknown), a threading/asyncio/multiprocessing/queue/concurrent.futures object, or a
  `.synchronize` replaced by a lambda or local function in the same scope. Receivers whose type the file does not show
  (parameters, `self` attributes, results of unknown calls) still count as syncs, so such a timing can be missed
  (false negative).
- Real-time Audio DSP callback violations (malloc/new/mutex/printf inside audio callbacks)
- SQL / ORM N+1 query loops (for/while loops and comprehensions); fetchone/fetchmany/fetchall count when handed SQL
  text in the call or a module-level SQL constant

JavaScript/TypeScript/HTML rules run on the text with // and /* */ comments blanked out, so comments neither trigger
nor suppress a finding; string, template and regex literals are kept, and text the tokenizer cannot read is kept rather
than blanked. Directories in SKIP_DIRS are skipped only below the scan target.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import textwrap
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target"}
JS_EXTS = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html"}
NATIVE_EXTS = {".c", ".cc", ".cpp", ".h", ".hpp", ".rs"}
ALLOWED_EXTS = JS_EXTS | NATIVE_EXTS | {".py", ".cs", ".glsl", ".wgsl"}

THREE_IMPORT_RX = re.compile(r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*\(\s*)['"]three(?:/[^'"]*)?['"]""")
THREE_ALLOC_CLASSES = r"(BufferGeometry|WebGLRenderTarget|DataTexture|CanvasTexture|Mesh\w*Material|ShaderMaterial)"
LOOP_HEAD_RX = re.compile(r"\b(for|while)\s*\(|\.forEach\(")
SQL_QUERY_ATTRS = {"execute", "executemany", "query"}
# DB-API cursor row reads walk the result of a query that already ran; they count as a query only when handed SQL text
# (wrapper APIs such as db.fetchone("SELECT ...", ...)).
SQL_FETCH_ATTRS = {"fetchone", "fetchmany", "fetchall"}
# Blocking work inside a real-time audio callback: C/C++ allocation, locking and stdio, plus the Rust forms
# (println!/format!, heap constructors, vec![], Mutex .lock()). Vec::new()/String::new() do not allocate, so they are
# not listed.
AUDIO_RT_HAZARD_RX = re.compile(
    r"\b(?:malloc|calloc|realloc|free|new\s+|std::mutex|lock_guard|unique_lock|Mutex::lock|printf|fprintf)\b"
    r"|std::cout"
    r"|\b(?:e?println|e?print|format|vec)!"
    r"|\b(?:Vec|String)::(?:with_capacity|from)\b|\bBox::new\b"
    r"|\.lock\(\)"
)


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


def _matching(text: str, start: int, open_ch: str, close_ch: str) -> int:
    """Index of the bracket closing text[start] (== open_ch), or -1 when it is not closed."""
    depth = 0
    for k in range(start, len(text)):
        if text[k] == open_ch:
            depth += 1
        elif text[k] == close_ch:
            depth -= 1
            if depth == 0:
                return k
    return -1


def loop_body_window(lines: list[str], i: int, max_lines: int = 40) -> str:
    """Text of the loop that starts on lines[i]: its header plus its body, and nothing after the loop."""
    joined = "\n".join(lines[i : min(len(lines), i + max_lines)])
    m = LOOP_HEAD_RX.search(lines[i])
    if not m:
        return joined
    head_open = m.end() - 1
    head_close = _matching(joined, head_open, "(", ")")
    if head_close < 0:
        return joined
    if m.group(0).startswith(".forEach"):
        return joined[: head_close + 1]  # the callback is inside the call's parentheses
    rest = joined[head_close + 1 :]
    body_start = head_close + 1 + (len(rest) - len(rest.lstrip()))
    if joined.startswith("{", body_start):
        body_close = _matching(joined, body_start, "{", "}")
        return joined if body_close < 0 else joined[: body_close + 1]
    # Brace-less loop: the body is the single statement that follows the header.
    stmt = joined[body_start:]
    cut = min((x for x in (stmt.find(";"), stmt.find("\n")) if x >= 0), default=len(stmt))
    return joined[:body_start] + stmt[:cut]


def _decode_source(raw: bytes) -> str:
    """Decode UTF-16 (BOM) or UTF-8 source and normalize line endings like a text-mode read."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="ignore")
    else:
        text = raw.decode("utf-8-sig", errors="ignore")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _parse_python(text: str) -> ast.AST | None:
    try:
        return ast.parse(text)
    except IndentationError:
        try:
            return ast.parse(textwrap.dedent(text))
        except (SyntaxError, ValueError):
            return None
    except (SyntaxError, ValueError):  # ValueError: NUL bytes on Python 3.10/3.11
        return None


def _on_cuda_chain(expr: ast.AST, cuda_modules: frozenset[str] = frozenset()) -> bool:
    """True when an attribute/call chain such as torch.cuda.current_stream() goes through `cuda`.

    `cuda_modules` holds local names bound to a cuda module (`import torch.cuda as tcuda`).
    """
    node: ast.AST | None = expr
    while node is not None:
        if isinstance(node, ast.Attribute):
            if node.attr == "cuda":
                return True
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Subscript):
            node = node.value
        elif isinstance(node, ast.Name):
            return node.id == "cuda" or node.id in cuda_modules
        else:
            return False
    return False


# GPU-BENCH-01: a `.synchronize()` call clears the finding unless the file proves its receiver is not a CUDA object.
NON_CUDA_SYNC_DEVICES = ("torch.mps", "torch.xpu")  # torch.mps.synchronize() waits for the MPS device, not CUDA
NON_CUDA_FACTORY_MODULES = ("threading", "asyncio", "multiprocessing", "queue", "concurrent.futures")
_RESOLVE_DEPTH = 4


def _under(qual: str | None, prefixes: tuple[str, ...]) -> bool:
    return qual is not None and any(qual == p or qual.startswith(p + ".") for p in prefixes)


def _scopes(tree: ast.AST) -> dict[int, int]:
    """id(node) -> id of its scope: the innermost function, lambda or class around it (the module otherwise).

    A method's body belongs to its class, so `self.x` in two methods of one class shares a scope; `self.x` in two
    classes does not.
    """
    scopes: dict[int, int] = {}
    stack: list[tuple[ast.AST, int]] = [(tree, id(tree))]
    while stack:
        node, scope = stack.pop()
        for child in ast.iter_child_nodes(node):
            scopes[id(child)] = scope
            if isinstance(child, ast.ClassDef):
                inner = id(child)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                inner = scope if isinstance(node, ast.ClassDef) else id(child)
            else:
                inner = scope
            stack.append((child, inner))
    return scopes


class _SyncReceivers:
    """Classify the receiver of `<recv>.synchronize()` as "cuda", "noncuda" or "unknown" from the file alone.

    Non-CUDA needs a proof in the same file: a chain through torch.mps/torch.xpu; a name whose every binding is a
    call into threading/asyncio/multiprocessing/queue/concurrent.futures or an instance of a local class (one that
    defines an undecorated synchronize() itself or has only such bases); or a receiver whose `.synchronize` is
    assigned only lambdas or local functions in the same scope (function, or class for `self` in its methods).
    A local class with a decorator, a metaclass, `__getattr__`/`__getattribute__` or a class-body assignment to
    `synchronize` is unknown: those can forward to a CUDA object. Everything else (parameters, `self` attributes,
    results of unknown calls, undefined names) is unknown, and unknown clears the finding, as before: the type of such
    a receiver cannot be known statically.
    """

    def __init__(self, tree: ast.AST, cuda_modules: frozenset[str]) -> None:
        self.cuda_modules = cuda_modules
        self.imports: dict[str, str] = {}
        self.values: dict[str, list[ast.expr]] = {}
        self.opaque: set[str] = set()  # bound in a way whose value is not read (parameter, loop, with, unpacking)
        self.classes: dict[str, ast.ClassDef] = {}
        self.functions: set[str] = set()
        patched: dict[tuple[int | None, str], list[ast.expr]] = {}
        simple_targets: set[int] = set()
        self.scopes = _scopes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split(".")[0]
                    self.imports[local] = alias.name if alias.asname else local
                    self.opaque.add(local)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    local = alias.asname or alias.name
                    self.imports[local] = f"{node.module}.{alias.name}" if node.module and not node.level else "?"
                    self.opaque.add(local)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                if value is None:
                    continue
                for tgt in targets:
                    if isinstance(tgt, ast.Name):
                        self.values.setdefault(tgt.id, []).append(value)
                        simple_targets.add(id(tgt))
                    elif isinstance(tgt, ast.Attribute) and tgt.attr == "synchronize":
                        patched.setdefault((self.scopes.get(id(tgt)), ast.dump(tgt.value)), []).append(value)
            elif isinstance(node, ast.ClassDef):
                self.classes[node.name] = node
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions.add(node.name)
                self.opaque.add(node.name)
            elif isinstance(node, ast.arg):
                self.opaque.add(node.arg)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                self.opaque.add(node.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and id(node) not in simple_targets:
                self.opaque.add(node.id)
        for name in list(self.classes):
            if name in self.opaque or name in self.values:
                del self.classes[name]  # rebound elsewhere: not provably the local class
        self.patched = {
            recv for recv, vals in patched.items()
            if all(isinstance(v, ast.Lambda) or (isinstance(v, ast.Name) and v.id in self.functions) for v in vals)
        }

    def qual(self, expr: ast.AST) -> str | None:
        """Dotted name of a Name/Attribute chain through imports (`th.Barrier` -> `threading.Barrier`)."""
        if isinstance(expr, ast.Attribute):
            base = self.qual(expr.value)
            return None if base is None else f"{base}.{expr.attr}"
        if isinstance(expr, ast.Name):
            if expr.id in self.imports:
                return None if expr.id in self.values else self.imports[expr.id]
            if expr.id in self.values or expr.id in self.opaque or expr.id in self.classes:
                return None
            return expr.id  # an unbound global such as `torch` used without an import
        return None

    def _on_device_chain(self, expr: ast.AST) -> bool:
        node = expr
        while True:
            if isinstance(node, (ast.Attribute, ast.Name)) and _under(self.qual(node), NON_CUDA_SYNC_DEVICES):
                return True
            if isinstance(node, ast.Attribute):
                node = node.value
            elif isinstance(node, ast.Call):
                node = node.func
            elif isinstance(node, ast.Subscript):
                node = node.value
            else:
                return False

    def kind(self, expr: ast.AST, depth: int = 0) -> str:
        if depth > _RESOLVE_DEPTH:
            return "unknown"
        if _on_cuda_chain(expr, self.cuda_modules):
            return "cuda"
        if self._on_device_chain(expr):
            return "noncuda"
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Name) and expr.func.id in self.classes:
                return self._class_kind(self.classes[expr.func.id], depth + 1)
            if _under(self.qual(expr.func), NON_CUDA_FACTORY_MODULES):
                return "noncuda"
            return "unknown"
        if isinstance(expr, ast.Name):
            if expr.id in self.opaque or expr.id not in self.values:
                return "unknown"
            kinds = {self.kind(v, depth + 1) for v in self.values[expr.id]}
            if "cuda" in kinds:
                return "cuda"
            return "noncuda" if kinds == {"noncuda"} else "unknown"
        return "unknown"

    def _class_kind(self, cls: ast.ClassDef, depth: int) -> str:
        if depth > _RESOLVE_DEPTH:
            return "unknown"
        for base in cls.bases:
            if _on_cuda_chain(base, self.cuda_modules):
                return "cuda"  # a subclass of a CUDA stream or event
        methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        assigned: set[str] = set()
        for stmt in cls.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods[stmt.name] = stmt
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                for tgt in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                    if isinstance(tgt, ast.Name):
                        assigned.add(tgt.id)
        if cls.decorator_list or cls.keywords or "synchronize" in assigned or "__getattribute__" in methods:
            return "unknown"  # a decorator, metaclass, alias or attribute hook can make synchronize() a CUDA sync
        own_sync = methods.get("synchronize")
        if own_sync is not None:
            # its own body is in this file; a CUDA sync inside it is found on its own (a decorator could replace it)
            return "unknown" if own_sync.decorator_list else "noncuda"
        if "__getattr__" in methods:
            return "unknown"  # may forward synchronize() to a wrapped CUDA stream
        kinds = set()
        for base in cls.bases:
            if isinstance(base, ast.Name) and base.id == "object":
                continue
            if isinstance(base, ast.Name) and base.id in self.classes:
                kinds.add(self._class_kind(self.classes[base.id], depth + 1))
            elif _under(self.qual(base), NON_CUDA_FACTORY_MODULES):
                kinds.add("noncuda")
            else:
                kinds.add("unknown")
        return "noncuda" if kinds <= {"noncuda"} else ("cuda" if "cuda" in kinds else "unknown")

    def clears_gpu_timing(self, recv: ast.AST) -> bool:
        """True unless the receiver is provably not a CUDA object."""
        if (self.scopes.get(id(recv)), ast.dump(recv)) in self.patched:
            return False
        return self.kind(recv) != "noncuda"


def _is_sql_text(node: ast.AST) -> bool:
    """A string literal, f-string or string concatenation: SQL handed to a call."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return _is_sql_text(node.left)
    return False


def _module_sql_names(tree: ast.AST) -> frozenset[str]:
    """Module-level names bound to SQL text (`SQL = "SELECT ..."`), and to nothing else at module level."""
    text_names: set[str] = set()
    other_names: set[str] = set()
    for stmt in getattr(tree, "body", []):
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
            for tgt in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                if isinstance(tgt, ast.Name):
                    (text_names if _is_sql_text(stmt.value) else other_names).add(tgt.id)
    return frozenset(text_names - other_names)


def _is_query_call(node: ast.AST, sql_names: frozenset[str] = frozenset()) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr in SQL_QUERY_ATTRS:
        return True
    if node.func.attr not in SQL_FETCH_ATTRS or not node.args:
        return False
    first = node.args[0]
    return _is_sql_text(first) or (isinstance(first, ast.Name) and first.id in sql_names)


def _nplus1_loop_lines(tree: ast.AST) -> list[int]:
    """Lines of the innermost loop/comprehension around each per-iteration query call (one entry per loop).

    A for-loop iterable, a for/while else-branch, a while test and the first iterable of a comprehension run once
    per loop (or are the row walk itself), so queries there are not per-row queries. A fetchone/fetchmany/fetchall
    call counts as a query when handed SQL text, written in the call or as a module-level SQL constant.
    """
    hits: list[int] = []
    sql_names = _module_sql_names(tree)

    def visit(node: ast.AST, loop_ln: int | None) -> None:
        if isinstance(node, (ast.For, ast.AsyncFor)):
            visit(node.target, loop_ln)
            visit(node.iter, loop_ln)
            for stmt in node.body:
                visit(stmt, node.lineno)
            for stmt in node.orelse:
                visit(stmt, loop_ln)
            return
        if isinstance(node, ast.While):
            visit(node.test, loop_ln)
            for stmt in node.body:
                visit(stmt, node.lineno)
            for stmt in node.orelse:
                visit(stmt, loop_ln)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            gens = node.generators
            visit(gens[0].iter, loop_ln)
            inner = node.lineno
            for k, gen in enumerate(gens):
                if k:
                    visit(gen.iter, inner)
                for cond in gen.ifs:
                    visit(cond, inner)
            for part in ((node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,)):
                visit(part, inner)
            return
        if loop_ln is not None and loop_ln not in hits and _is_query_call(node, sql_names):
            hits.append(loop_ln)
        for child in ast.iter_child_nodes(node):
            visit(child, loop_ln)

    visit(tree, None)
    return hits


def scan_file(path: Path, unparsed: list[str] | None = None) -> list[dict[str, Any]]:
    try:
        text = _decode_source(path.read_bytes())
    except OSError:
        return []
    ext = path.suffix.lower()
    if ext in JS_EXTS:
        text = strip_c_style_comments(text)
    lines = text.splitlines()
    findings: list[dict[str, Any]] = []

    def add(rule: str, severity: str, line_no: int, message: str) -> None:
        findings.append(
            {
                "file": str(path),
                "line": line_no,
                "rule": rule,
                "severity": severity,
                "message": message,
            }
        )

    # 1. WebGL / Three.js GPU resource lifecycle checks
    imports_three = ext in JS_EXTS and bool(THREE_IMPORT_RX.search(text))
    if ext in JS_EXTS and (
        "THREE." in text or "WebGLRenderer" in text or "BufferGeometry" in text or imports_three
    ):
        # Named ES-module/CommonJS imports from 'three' allocate without the THREE. prefix.
        alloc_rx = re.compile(r"new\s+" + (r"(?:THREE\.)?" if imports_three else r"THREE\.") + THREE_ALLOC_CLASSES)
        alloc_hits = [i + 1 for i, ln in enumerate(lines) if alloc_rx.search(ln)]
        if len(alloc_hits) >= 2 and ".dispose(" not in text:
            add(
                "WEBGL-LEAK-01",
                "HIGH",
                alloc_hits[0],
                f"Detected {len(alloc_hits)} dynamic Three.js GPU allocations with zero .dispose() calls in file.",
            )
        if "WebGLRenderer" in text and "webglcontextlost" not in text:
            ln = next((i + 1 for i, l in enumerate(lines) if "WebGLRenderer" in l), 1)
            add(
                "WEBGL-RECOVERY-01",
                "MEDIUM",
                ln,
                "WebGLRenderer created without webglcontextlost/webglcontextrestored recovery handler.",
            )
        for i, ln in enumerate(lines, 1):
            if "checkShaderErrors" in ln and "true" in ln.lower():
                add(
                    "WEBGL-PERF-01",
                    "MEDIUM",
                    i,
                    "renderer.debug.checkShaderErrors forced true can trigger multi-second synchronous getProgramInfoLog() stalls in production.",
                )

    # 2. Browser Forced Synchronous Layout (read-after-write strictly inside the same loop block)
    if ext in JS_EXTS:
        for i, ln in enumerate(lines):
            if LOOP_HEAD_RX.search(ln):
                # Only the loop itself: braced body, or the single statement of a brace-less loop (max 40 lines)
                window = loop_body_window(lines, i)
                has_write = bool(re.search(r"\.style\.|\.classList\.(add|remove|toggle)", window))
                has_read = bool(
                    re.search(r"\.(offsetWidth|offsetHeight|clientWidth|clientHeight|scrollTop|getBoundingClientRect\s*\()", window)
                )
                if has_write and has_read:
                    add(
                        "WEB-FSL-01",
                        "HIGH",
                        i + 1,
                        "Potential Forced Synchronous Layout (DOM style mutation interleaved with layout geometry read inside loop).",
                    )

        add_listeners = [i + 1 for i, ln in enumerate(lines) if "addEventListener(" in ln]
        if len(add_listeners) >= 4 and "removeEventListener(" not in text and "AbortController" not in text:
            add(
                "WEB-LEAK-02",
                "MEDIUM",
                add_listeners[0],
                f"{len(add_listeners)} addEventListener() calls without matching removeEventListener() or AbortController cleanup.",
            )

    # 3. Python / GPU / SQL anti-patterns (AST-based to eliminate string-literal & comment false positives)
    if ext == ".py":
        tree = _parse_python(text)
        if tree is None and unparsed is not None:
            unparsed.append(str(path))

        if tree is not None:
            uses_cuda = False
            uses_perf_counter = False
            perf_counter_line = 1
            has_cuda_sync_or_event = False
            pins_tf32_or_precision = False
            imports_ort = False
            ort_run_line: int | None = None
            has_io_binding = False
            # Names imported from torch.cuda (e.g. `from torch.cuda import synchronize`) are CUDA sync calls too.
            cuda_names = {
                alias.asname or alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module in {"torch.cuda", "cupy.cuda"}
                for alias in node.names
                if alias.name in {"Event", "synchronize"}
            }
            # Local names of a cuda module: `import torch.cuda as tcuda`, `from torch import cuda as tc`.
            cuda_modules = frozenset(
                alias.asname
                for node in ast.walk(tree)
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names
                if alias.asname
                and (
                    (isinstance(node, ast.Import) and alias.name in {"torch.cuda", "cupy.cuda"})
                    or (isinstance(node, ast.ImportFrom) and node.module in {"torch", "cupy"} and alias.name == "cuda")
                )
            )

            receivers = _SyncReceivers(tree, cuda_modules)

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "onnxruntime" or alias.name.startswith("onnxruntime."):
                            imports_ort = True
                elif isinstance(node, ast.ImportFrom):
                    if node.module and (node.module == "onnxruntime" or node.module.startswith("onnxruntime.")):
                        imports_ort = True
                elif isinstance(node, ast.Attribute):
                    if node.attr == "cuda":
                        uses_cuda = True
                    elif node.attr == "perf_counter":
                        if not uses_perf_counter:
                            perf_counter_line = getattr(node, "lineno", 1)
                        uses_perf_counter = True
                    elif node.attr in {"Event", "synchronize"} and _on_cuda_chain(node.value, cuda_modules):
                        has_cuda_sync_or_event = True
                    elif node.attr in {"allow_tf32", "set_float32_matmul_precision"}:
                        pins_tf32_or_precision = True
                    elif node.attr == "io_binding":
                        has_io_binding = True
                elif isinstance(node, ast.Name):
                    if node.id in cuda_names:
                        has_cuda_sync_or_event = True
                    if node.id == "perf_counter":
                        if not uses_perf_counter:
                            perf_counter_line = getattr(node, "lineno", 1)
                        uses_perf_counter = True
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute):
                        if node.func.attr == "synchronize":
                            # A .synchronize() call counts (streams, events, aliased modules, unknown receivers)
                            # unless this file proves the receiver is not a CUDA object (see _SyncReceivers).
                            if receivers.clears_gpu_timing(node.func.value):
                                has_cuda_sync_or_event = True
                        elif node.func.attr == "run" and ort_run_line is None:
                            ort_run_line = getattr(node, "lineno", 1)
                        elif node.func.attr == "io_binding":
                            has_io_binding = True
                        elif node.func.attr == "set_float32_matmul_precision":
                            pins_tf32_or_precision = True
                    for kw in node.keywords:
                        if kw.arg == "device" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str) and kw.value.value.startswith("cuda"):
                            uses_cuda = True

            if uses_cuda and uses_perf_counter and not has_cuda_sync_or_event:
                add(
                    "GPU-BENCH-01",
                    "HIGH",
                    perf_counter_line,
                    "CPU perf_counter used alongside torch.cuda without torch.cuda.Event or torch.cuda.synchronize(); async GPU execution will be under-timed.",
                )
            if uses_cuda and (uses_perf_counter or has_cuda_sync_or_event) and not pins_tf32_or_precision:
                add(
                    "GPU-PREC-01",
                    "MEDIUM",
                    perf_counter_line,
                    "CUDA timing detected without explicit TF32/FP32 precision lock (allow_tf32 / set_float32_matmul_precision); the FP32-vs-TF32 baseline correction changes results for 23.6% of 250 KernelBench problems (arXiv:2607.16241).",
                )
            if imports_ort and ort_run_line is not None and not has_io_binding:
                add(
                    "ORT-PCIE-01",
                    "MEDIUM",
                    ort_run_line,
                    "ONNX Runtime session.run() detected without io_binding(); pure GPU inference timings may be polluted by CPU<->GPU PCIe copies.",
                )

            # AST-scoped SQL/ORM N+1 check: one finding per innermost loop/comprehension running a query per iteration
            for loop_ln in _nplus1_loop_lines(tree):
                add(
                    "SQL-NPLUS1-01",
                    "HIGH",
                    loop_ln,
                    "Database query execution detected inside a Python loop or comprehension (potential N+1 query bottleneck).",
                )

    # 4. Real-time Audio DSP callback hazards (C/C++/Rust)
    if ext in NATIVE_EXTS:
        for i, ln in enumerate(lines):
            if re.search(r"(processBlock|audioCallback|audio_callback|renderAudio|process_audio)", ln, re.I):
                window = "\n".join(lines[i : min(len(lines), i + 30)])
                if AUDIO_RT_HAZARD_RX.search(window):
                    add(
                        "AUDIO-RT-01",
                        "HIGH",
                        i + 1,
                        "Blocking allocation, mutex lock, or I/O syscall detected near real-time audio callback (xrun / priority-inversion hazard).",
                    )

    return findings


def collect_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    files: list[Path] = []
    for p in target.rglob("*"):
        # Only folders below the target count: a project that itself lives under build/ or venv/ is still scanned.
        if any(part in SKIP_DIRS for part in p.relative_to(target).parts):
            continue
        if p.is_file() and p.suffix.lower() in ALLOWED_EXTS:
            files.append(p)
    return sorted(files)


def main() -> int:
    parser = argparse.ArgumentParser(description="Static resource-leak and performance anti-pattern scanner.")
    parser.add_argument("target", help="File or directory to scan.")
    parser.add_argument("--fail-on-high", action="store_true", help="Exit with code 1 if any HIGH severity finding exists.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args()

    target = Path(args.target)
    if not target.exists():
        print(f"[ERROR] Target does not exist: {target}", file=sys.stderr)
        return 2

    files = collect_files(target)
    all_findings: list[dict[str, Any]] = []
    unparsed: list[str] = []
    for f in files:
        all_findings.extend(scan_file(f, unparsed))

    high_count = sum(1 for x in all_findings if x["severity"] == "HIGH")
    med_count = sum(1 for x in all_findings if x["severity"] == "MEDIUM")
    report = {
        "files_scanned": len(files),
        "total_findings": len(all_findings),
        "high": high_count,
        "medium": med_count,
        "findings": all_findings,
        "unparsed_files": unparsed,
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"[SCAN] files={len(files)} | findings={len(all_findings)} (HIGH={high_count}, MEDIUM={med_count})")
        for item in all_findings:
            print(f"  [{item['severity']}] {item['rule']} {item['file']}:{item['line']} - {item['message']}")
        for path in unparsed:
            print(f"  [SKIP] {path}: Python source could not be parsed; Python rules not applied")

    if args.fail_on_high and high_count > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
