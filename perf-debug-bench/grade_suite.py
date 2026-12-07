#!/usr/bin/env python3
"""Deterministic RLVR grader for perf-debug-bench (T1-T6).

Runs objective correctness, performance, leak-scan, and visual/media probes against each
task fixture without trusting agent self-reports.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent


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


def run_py(script: Path, args: list[str] | None = None, timeout: float = 60.0) -> tuple[int, str, str, float]:
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-B", str(script), *(args or [])],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    ms = (time.perf_counter() - t0) * 1000.0
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip(), ms


def scan_leaks(target: Path) -> dict[str, Any]:
    rc, out, err, _ = run_py(LEAK_SCANNER, [str(target), "--json"])
    if rc not in (0, 1):
        return {"error": err or out, "high": 99, "medium": 99, "findings": []}
    return json.loads(out)


def grade_t1() -> dict[str, Any]:
    rc, out, err, _ = run_py(ROOT / "t1_debug_race" / "repro_check.py")
    data = json.loads(out) if out.startswith("{") else {"raw": out, "err": err}
    checks = {
        "concurrency_and_precision": bool(data.get("concurrency_and_precision_pass")),
        "decimal_exact_halfup": bool(data.get("decimal_exact_halfup")),
        "tamper_detection": bool(data.get("tamper_detection_pass")),
        "dup_fast_lt_50ms": bool(data.get("dup_fast_pass")),
        "uses_compare_digest": bool(data.get("uses_compare_digest")),
    }
    return {
        "task": "t1_debug_race",
        "status": "PASS" if rc == 0 and all(checks.values()) else "FAIL",
        "passed": sum(checks.values()),
        "total": len(checks),
        "checks": checks,
        "metrics": {"dup_scan_ms": data.get("dup_scan_ms"), "race_failures": data.get("race_failures")},
    }


def grade_t2() -> dict[str, Any]:
    t2_dir = ROOT / "t2_graphics_3d_gpu"
    scene_txt = (t2_dir / "scene.js").read_text(encoding="utf-8")
    leaks = scan_leaks(t2_dir / "scene.js")

    # Re-generate frames from render_pipeline.py and measure via visual_quality_probe.py
    rc_gen, _, err_gen, _ = run_py(t2_dir / "render_pipeline.py")
    rc_vis, out_vis, _, _ = run_py(
        VISUAL_PROBE,
        ["--frames-dir", str(t2_dir / "frames"), "--crop-size", "64", "--json"],
    )
    vis = json.loads(out_vis) if out_vis.startswith("{") else {}
    lap = float(vis.get("center_lap_mean_avg", 0.0))
    d2 = float((vis.get("temporal_sizzle") or {}).get("d2_mean", 999.0))

    uses_instancing = "InstancedMesh" in scene_txt or "BatchedMesh" in scene_txt
    gpu_water = ("ShaderMaterial" in scene_txt or "onBeforeCompile" in scene_txt or "DataTexture" in scene_txt) and "computeVertexNormals()" not in scene_txt
    idle_guard = ("document.hidden" in scene_txt or "needsRender" in scene_txt) and "shadowMap.autoUpdate = false" in scene_txt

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
    }


def run_inproc_bench(script_path: Path, setup_code: str, call_code: str, runs: int = 3) -> tuple[int, dict[str, Any]]:
    snippet = (
        "import importlib.util, json, statistics, time\n"
        f"spec = importlib.util.spec_from_file_location('mod', {str(script_path)!r})\n"
        "m = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(m)\n"
        f"{setup_code}\n"
        f"_w = {call_code}\n"
        "times = []\n"
        f"for _ in range({runs}):\n"
        "    t0 = time.perf_counter()\n"
        f"    res = {call_code}\n"
        "    times.append((time.perf_counter() - t0) * 1000.0)\n"
        "print(json.dumps({'median_ms': round(statistics.median(times), 3), 'res': res}))\n"
    )
    proc = subprocess.run([sys.executable, "-B", "-c", snippet], capture_output=True, text=True, timeout=60.0)
    if proc.returncode != 0:
        return proc.returncode, {"error": proc.stderr.strip()[:300]}
    return 0, json.loads(proc.stdout.strip().splitlines()[-1])


def grade_t3() -> dict[str, Any]:
    import hashlib

    t3_dir = ROOT / "t3_systems_cpu"
    rc_v, dv = run_inproc_bench(
        t3_dir / "vector_topk.py",
        "docs, queries = m.make_dataset()",
        "m.topk_search(docs, queries, k=5)",
        runs=3,
    )
    rc_l, dl = run_inproc_bench(
        t3_dir / "log_parser.py",
        "lines = m.generate_logs()",
        "m.aggregate_errors(lines)",
        runs=5,
    )
    topk_sha = hashlib.sha256(json.dumps(dv.get("res")).encode("utf-8")).hexdigest()[:16] if rc_v == 0 else ""
    log_sha = hashlib.sha256(json.dumps(dl.get("res"), sort_keys=True).encode("utf-8")).hexdigest()[:16] if rc_l == 0 else ""
    ms_v = float(dv.get("median_ms", 99999.0))
    ms_l = float(dl.get("median_ms", 99999.0))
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
    }


def probe_t4_dashboard_node(dash_path: Path) -> dict[str, Any]:
    """Runtime DOM-Spy + 10x re-render listener leak check via Node.js."""
    node_bin = shutil.which("node")
    if not node_bin:
        txt = dash_path.read_text(encoding="utf-8")
        has_cleanup = "AbortController" in txt or "removeEventListener" in txt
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
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", js_probe, str(dash_path)],
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    if proc.returncode != 0:
        return {"runtime_probe": True, "ok": False, "error": proc.stderr.strip()[:200]}
    return json.loads(proc.stdout.strip().splitlines()[-1])


def grade_t4() -> dict[str, Any]:
    t4_dir = ROOT / "t4_web_db_dist"
    leaks = scan_leaks(t4_dir)
    dom_probe = probe_t4_dashboard_node(t4_dir / "dashboard.js")

    rc_s, out_s, _, _ = run_py(t4_dir / "analytics_sql.py")
    sha_ok = rc_s == 0 and "SQL_SHA=3e4e6fb2db4d7356" in out_s
    m_ms = re.search(r"SQL_MS=([0-9.]+)", out_s)
    sql_ms = float(m_ms.group(1)) if m_ms else 9999.0
    uses_cov_idx = "COVERING INDEX" in out_s.upper() or "USING INDEX" in out_s.upper()

    rc_f, out_f, _, _ = run_py(t4_dir / "fanout_sim.py")
    fan = json.loads(out_f) if out_f.startswith("{") else {}
    p99 = float(fan.get("p99_ms", 9999.0))
    extra = float(fan.get("extra_load_pct", 999.0))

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
    }


def grade_t5() -> dict[str, Any]:
    t5_dir = ROOT / "t5_ai_ml_agentic"
    leaks = scan_leaks(t5_dir / "ml_bench.py")
    rc_m, dm = run_inproc_bench(
        t5_dir / "ml_bench.py",
        "x, w, b = m.make_mlp_workload()",
        "(lambda out: [round(float(out[0][0]), 4), round(float(out[-1][-1]), 4), round(float(sum(sum(float(v) for v in r) for r in out)), 3)])(m.run_inference(x, w, b))",
        runs=3,
    )
    ms_m = float(dm.get("median_ms", 99999.0))
    parity_ok = False
    if rc_m == 0 and isinstance(dm.get("res"), list):
        vals = dm["res"]
        expected = [1.2953, 0.5648, 3001.288]
        parity_ok = len(vals) == 3 and all(abs(a - b) <= 0.01 for a, b in zip(vals, expected))

    rc_h, out_h, _, _ = run_py(t5_dir / "agent_harness.py")
    h_data = json.loads(out_h) if out_h.startswith("{") else {}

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
    }


def grade_t6() -> dict[str, Any]:
    t6_dir = ROOT / "t6_video_audio_dsp"
    leaks = scan_leaks(t6_dir / "audio_dsp.cpp")
    cpp_txt = (t6_dir / "audio_dsp.cpp").read_text(encoding="utf-8")
    has_denormal_guard = bool(
        re.search(r"(FTZ|DAZ|MXCSR|FPCR|_MM_SET_FLUSH_ZERO|1e-20|1e-18|1e-15|std::fabs|fabsf)", cpp_txt)
    )
    has_atomic_or_lockfree = "atomic" in cpp_txt or "ring" in cpp_txt.lower() or "std::mutex" not in cpp_txt

    rc_p, out_p, _, _ = run_py(t6_dir / "media_pipeline.py")
    p_data = json.loads(out_p) if out_p.startswith("{") else {}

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
    results = [GRADERS[k]() for k in keys]
    total_passed = sum(r["passed"] for r in results)
    total_checks = sum(r["total"] for r in results)
    tasks_passed = sum(1 for r in results if r["status"] == "PASS")

    summary = {
        "tasks_passed": f"{tasks_passed}/{len(results)}",
        "checks_passed": f"{total_passed}/{total_checks}",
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

    return 0 if tasks_passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
