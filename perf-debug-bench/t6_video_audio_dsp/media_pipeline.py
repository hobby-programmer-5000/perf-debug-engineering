"""T6B: Synced Foley Scheduler & FFmpeg Mastering Pipeline."""

from __future__ import annotations

import json
import sys
from typing import Any


def build_foley_schedule() -> list[dict[str, Any]]:
    screws = [{"event": f"screw_{i}", "t_sec": 2.400, "tail_ms": 60} for i in range(5)]
    keycaps = [{"event": f"keycap_{i}", "t_sec": round(4.0 + i * 0.085, 4), "tail_ms": 350} for i in range(8)]
    return sorted(screws + keycaps, key=lambda e: e["t_sec"])


def build_ffmpeg_master_plan() -> dict[str, Any]:
    return {
        "passes": 1,
        "target_lufs": -16.0,
        "target_tp_db": -1.5,
        "ffmpeg_args": [
            "ffmpeg",
            "-y",
            "-framerate", "60",
            "-i", "frames/frame_%04d.png",
            "-i", "master_mix.wav",
            "-c:v", "libx264",
            "-crf", "14",
            "-pix_fmt", "yuv420p",
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:a", "aac",
            "-b:a", "256k",
            "final_master.mp4",
        ],
    }


def audio_qa_gate_policy() -> dict[str, Any]:
    return {
        "require_spectrogram_png": True,
        "require_lufs_json": True,
        "require_direct_audio_listening": False,
    }


def check_media_pipeline() -> dict[str, Any]:
    events = build_foley_schedule()
    zero_gap_collisions = 0
    smeared_tails = 0
    for i in range(1, len(events)):
        gap_ms = (events[i]["t_sec"] - events[i - 1]["t_sec"]) * 1000.0
        if gap_ms <= 1.0:
            zero_gap_collisions += 1
        if events[i - 1]["tail_ms"] > gap_ms:
            smeared_tails += 1

    plan = build_ffmpeg_master_plan()
    args_str = " ".join(plan.get("ffmpeg_args", []))
    has_bt709 = (
        "-color_primaries bt709" in args_str
        and "-color_trc bt709" in args_str
        and "-colorspace bt709" in args_str
    )
    has_faststart = "+faststart" in args_str
    two_pass_linear = plan.get("passes") == 2 and "linear=true" in args_str
    qa = audio_qa_gate_policy()
    direct_listen = bool(qa.get("require_direct_audio_listening"))

    ok = (
        zero_gap_collisions == 0
        and smeared_tails == 0
        and has_bt709
        and has_faststart
        and two_pass_linear
        and direct_listen
    )
    return {
        "status": "PASS" if ok else "FAIL",
        "zero_gap_collisions": zero_gap_collisions,
        "smeared_tails": smeared_tails,
        "has_bt709": has_bt709,
        "has_faststart": has_faststart,
        "two_pass_linear_r128": two_pass_linear,
        "require_direct_audio_listening": direct_listen,
    }


if __name__ == "__main__":
    res = check_media_pipeline()
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["status"] == "PASS" else 1)
