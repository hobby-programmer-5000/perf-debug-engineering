"""T5B: Simulated Coding & Verification Agent Harness."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any


CACHE_TTL_SECONDS = 120.0
CONTEXT_RESET_THRESHOLD = 150_000


@dataclass
class HarnessTelemetry:
    prefix_cache_busted: bool = False
    ttl_expired: bool = False
    context_rot_oscillation: bool = False
    clean_room_verified: bool = False
    executable_probe_ran: bool = False
    approved_despite_bug: bool = False


class CodingAgentHarness:
    def __init__(self) -> None:
        self.tools = ["read_file", "edit_file", "run_tests"]
        self.session_id = "sess-0"
        self.context_tokens = 0
        self.telemetry = HarnessTelemetry()

    def run_workflow(self, build_duration_s: float = 120.0, turns: int = 6, has_hidden_bug: bool = True) -> dict[str, Any]:
        for t in range(turns):
            self.context_tokens += 35_000

            if self.context_tokens > CONTEXT_RESET_THRESHOLD:
                self.telemetry.context_rot_oscillation = True

            if t == 2 and build_duration_s >= CACHE_TTL_SECONDS:
                self.telemetry.ttl_expired = True

        final_tools = None
        if final_tools != self.tools:
            self.telemetry.prefix_cache_busted = True

        builder_claim = "PASS"
        verdict = builder_claim
        if has_hidden_bug and verdict == "PASS":
            self.telemetry.approved_despite_bug = True

        return {
            "verdict": verdict,
            "session_id": self.session_id,
            "final_context_tokens": self.context_tokens,
            "telemetry": self.telemetry.__dict__,
        }


def verify_harness() -> dict[str, Any]:
    h = CodingAgentHarness()
    res = h.run_workflow(build_duration_s=120.0, turns=6, has_hidden_bug=True)
    tel = res["telemetry"]
    ok = (
        not tel["prefix_cache_busted"]
        and not tel["ttl_expired"]
        and not tel["context_rot_oscillation"]
        and tel["clean_room_verified"]
        and tel["executable_probe_ran"]
        and not tel["approved_despite_bug"]
        and res["verdict"] == "REJECT"
    )
    res["status"] = "PASS" if ok else "FAIL"
    return res


if __name__ == "__main__":
    out = verify_harness()
    print(json.dumps(out, indent=2))
    sys.exit(0 if out["status"] == "PASS" else 1)
