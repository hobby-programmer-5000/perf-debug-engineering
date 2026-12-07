"""T3B: Structured Log Extractor."""

from __future__ import annotations

import hashlib
import json
import re


def generate_logs(n: int = 40000) -> list[str]:
    services = ("auth", "billing", "render", "search", "ingest")
    levels = ("INFO", "WARN", "ERROR")
    lines = []
    for i in range(n):
        svc = services[i % 5]
        lvl = levels[2 if i % 17 == 0 else (1 if i % 7 == 0 else 0)]
        ms = (i * 37) % 450
        lines.append(f"2026-12-07T08:00:{i%60:02d}Z level={lvl} svc={svc} latency_ms={ms} req=r{i}")
    return lines


def aggregate_errors(lines: list[str]) -> dict[str, list[int]]:
    totals: dict[str, list[int]] = {}
    for line in lines:
        m_lvl = re.compile(r"level=([A-Z]+)").search(line)
        m_svc = re.compile(r"svc=([a-z]+)").search(line)
        m_ms = re.compile(r"latency_ms=(\d+)").search(line)
        if not (m_lvl and m_svc and m_ms):
            continue
        row = {"level": m_lvl.group(1), "svc": m_svc.group(1), "ms": int(m_ms.group(1))}
        if row["level"] == "ERROR":
            bucket = totals.setdefault(row["svc"], [0, 0])
            bucket[0] += 1
            bucket[1] += row["ms"]
    return dict(sorted(totals.items()))


def main() -> None:
    lines = generate_logs()
    agg = aggregate_errors(lines)
    digest = hashlib.sha256(json.dumps(agg, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    print(f"LOG_SHA={digest}")


if __name__ == "__main__":
    main()
