#!/usr/bin/env python3
"""Static resource-leak and cross-domain performance anti-pattern scanner.

Zero-dependency Python 3.10+ scanner covering:
- WebGL / Three.js GPU allocations without .dispose() or webglcontextlost handler
- Browser Forced Synchronous Layout (read-after-write in loops) & leaked listeners/timers
- GPU benchmarking traps (PyTorch timing without cuda.Event / L2 flush, ORT without IoBinding)
- Real-time Audio DSP callback violations (malloc/new/mutex/printf inside audio callbacks)
- SQL / ORM N+1 query loops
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
ALLOWED_EXTS = {
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html",
    ".py", ".c", ".cc", ".cpp", ".h", ".hpp", ".rs", ".cs", ".glsl", ".wgsl",
}


def scan_file(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    lines = text.splitlines()
    ext = path.suffix.lower()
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
    if ext in {".js", ".mjs", ".ts", ".tsx", ".jsx", ".html"} and (
        "THREE." in text or "WebGLRenderer" in text or "BufferGeometry" in text
    ):
        alloc_hits = [
            i + 1
            for i, ln in enumerate(lines)
            if re.search(r"new\s+THREE\.(BufferGeometry|WebGLRenderTarget|DataTexture|CanvasTexture|Mesh\w*Material|ShaderMaterial)", ln)
        ]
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
    if ext in {".js", ".mjs", ".ts", ".tsx", ".jsx", ".html"}:
        for i, ln in enumerate(lines):
            if re.search(r"\b(for|while)\s*\(", ln) or ".forEach(" in ln:
                # Extract only the body of this loop block using brace depth (max 40 lines)
                depth = 0
                saw_open = False
                block_lines: list[str] = []
                for j in range(i, min(len(lines), i + 40)):
                    cur_ln = lines[j]
                    block_lines.append(cur_ln)
                    opens = cur_ln.count("{")
                    closes = cur_ln.count("}")
                    if opens > 0:
                        saw_open = True
                    depth += opens - closes
                    if saw_open and depth <= 0:
                        break
                    if not saw_open and j > i + 1:
                        break
                window = "\n".join(block_lines)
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
        tree: ast.AST | None = None
        try:
            tree = ast.parse(text)
        except IndentationError:
            try:
                tree = ast.parse(textwrap.dedent(text))
            except SyntaxError:
                tree = None
        except SyntaxError:
            tree = None

        if tree is not None:
            uses_cuda = False
            uses_perf_counter = False
            perf_counter_line = 1
            has_cuda_sync_or_event = False
            pins_tf32_or_precision = False
            imports_ort = False
            ort_run_line: int | None = None
            has_io_binding = False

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
                    elif node.attr in {"Event", "synchronize"}:
                        has_cuda_sync_or_event = True
                    elif node.attr in {"allow_tf32", "set_float32_matmul_precision"}:
                        pins_tf32_or_precision = True
                    elif node.attr == "io_binding":
                        has_io_binding = True
                elif isinstance(node, ast.Name):
                    if node.id == "perf_counter":
                        if not uses_perf_counter:
                            perf_counter_line = getattr(node, "lineno", 1)
                        uses_perf_counter = True
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute):
                        if node.func.attr == "run" and ort_run_line is None:
                            ort_run_line = getattr(node, "lineno", 1)
                        elif node.func.attr in {"synchronize", "Event"}:
                            has_cuda_sync_or_event = True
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
                    "CUDA timing detected without explicit TF32/FP32 precision lock (allow_tf32 / set_float32_matmul_precision); FP32 vs TF32 drift invalidates ~21.2% of benchmarks (arXiv:2607.16241).",
                )
            if imports_ort and ort_run_line is not None and not has_io_binding:
                add(
                    "ORT-PCIE-01",
                    "MEDIUM",
                    ort_run_line,
                    "ONNX Runtime session.run() detected without io_binding(); pure GPU inference timings may be polluted by CPU<->GPU PCIe copies.",
                )

            # Accurate AST-scoped SQL/ORM N+1 loop check (only flags queries inside loop body, at any depth)
            flagged_loop_lines: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.For, ast.AsyncFor)):
                    loop_ln = getattr(node, "lineno", 1)
                    if loop_ln in flagged_loop_lines:
                        continue
                    for sub in ast.walk(node):
                        if (
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr in {"execute", "executemany", "query", "fetchone", "fetchall"}
                        ):
                            flagged_loop_lines.add(loop_ln)
                            add(
                                "SQL-NPLUS1-01",
                                "HIGH",
                                loop_ln,
                                "Database query execution detected inside a Python for-loop (potential N+1 query bottleneck).",
                            )
                            break

    # 4. Real-time Audio DSP callback hazards (C/C++/Rust)
    if ext in {".c", ".cc", ".cpp", ".h", ".hpp", ".rs"}:
        for i, ln in enumerate(lines):
            if re.search(r"(processBlock|audioCallback|audio_callback|renderAudio|process_audio)", ln, re.I):
                window = "\n".join(lines[i : min(len(lines), i + 30)])
                if re.search(r"\b(malloc|calloc|realloc|free|new\s+|std::mutex|lock_guard|unique_lock|Mutex::lock|printf|fprintf|std::cout|println!)\b", window):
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
        if any(part in SKIP_DIRS for part in p.parts):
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
    for f in files:
        all_findings.extend(scan_file(f))

    high_count = sum(1 for x in all_findings if x["severity"] == "HIGH")
    med_count = sum(1 for x in all_findings if x["severity"] == "MEDIUM")
    report = {
        "files_scanned": len(files),
        "total_findings": len(all_findings),
        "high": high_count,
        "medium": med_count,
        "findings": all_findings,
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"[SCAN] files={len(files)} | findings={len(all_findings)} (HIGH={high_count}, MEDIUM={med_count})")
        for item in all_findings:
            print(f"  [{item['severity']}] {item['rule']} {item['file']}:{item['line']} - {item['message']}")

    if args.fail_on_high and high_count > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
