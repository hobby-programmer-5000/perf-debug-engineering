#!/usr/bin/env python3
"""Snapshot & reset utility for perf-debug-bench A/B evaluations.

- First run `--init` (or runs automatically if `_golden_baseline/` is missing) to freeze
  the clean broken baseline into `_golden_baseline/`.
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


def reset_tasks(selected: list[str]) -> None:
    if not GOLDEN.exists():
        init_golden(force=False)
    for key in selected:
        folder = TASKS[key]
        dst = ROOT / folder
        src = GOLDEN / folder
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=IGNORE)
        print(f"[RESET] Restored {folder} from golden baseline.")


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
        reset_tasks(list(TASKS.keys()))
        return 0
    if args.task:
        reset_tasks([args.task])
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
