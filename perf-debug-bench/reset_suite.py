#!/usr/bin/env python3
"""Snapshot & reset utility for perf-debug-bench A/B evaluations.

- `_golden_baseline/` ships with the repository. Only on a clean checkout, `--init` freezes the
  current task folders into `_golden_baseline/` (it never runs automatically: a reset without a
  golden snapshot refuses with exit 2 instead of freezing possibly edited task folders).
- Before each A/B trial (Without Skill vs With `perf-debug-engineering`), run:
    python reset_suite.py --task t1   (or `--all`)
  to restore the exact untouched baseline files.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GOLDEN = ROOT / "_golden_baseline"
TASKS = {
    "t1": "t1_debug_race",
    "t2": "t2_graphics_3d_gpu",
    "t3": "t3_systems_cpu",
    "t4": "t4_web_db_dist",
    "t5": "t5_ai_ml_agentic",
    "t6": "t6_video_audio_dsp",
}
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "frames", "*.tmp")


def init_golden(force: bool = False) -> None:
    if GOLDEN.exists() and not force:
        print(f"[OK] Golden baseline already exists at {GOLDEN}")
        return
    if GOLDEN.exists():
        shutil.rmtree(GOLDEN)
    GOLDEN.mkdir(parents=True, exist_ok=True)
    for folder in TASKS.values():
        shutil.copytree(ROOT / folder, GOLDEN / folder, ignore=IGNORE)
    print(f"[OK] Frozen golden baseline for {len(TASKS)} tasks into {GOLDEN}")


def reset_tasks(selected: list[str]) -> int:
    if not GOLDEN.is_dir():
        print(
            f"[ERROR] No golden snapshot at {GOLDEN}. Restore it from git (git checkout -- perf-debug-bench/_golden_baseline) "
            "or run --init on a clean, unedited checkout; refusing to snapshot the current task folders.",
            file=sys.stderr,
        )
        return 2
    missing = [TASKS[k] for k in selected if not (GOLDEN / TASKS[k]).is_dir()]
    if missing:
        print(f"[ERROR] Golden snapshot has no {', '.join(missing)}; restore _golden_baseline/ from git.", file=sys.stderr)
        return 2
    for key in selected:
        folder = TASKS[key]
        dst = ROOT / folder
        src = GOLDEN / folder
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=IGNORE)
        print(f"[RESET] Restored {folder} from golden baseline.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset perf-debug-bench fixtures for clean A/B trials.")
    parser.add_argument("--init", action="store_true", help="Initialize or refresh _golden_baseline snapshot.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing _golden_baseline when used with --init.")
    parser.add_argument("--task", choices=sorted(TASKS.keys()), help="Reset a single task (t1..t6).")
    parser.add_argument("--all", action="store_true", help="Reset all 6 tasks to baseline.")
    args = parser.parse_args()

    if args.init:
        init_golden(force=args.force)
        return 0
    if args.all:
        return reset_tasks(list(TASKS.keys()))
    if args.task:
        return reset_tasks([args.task])
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
