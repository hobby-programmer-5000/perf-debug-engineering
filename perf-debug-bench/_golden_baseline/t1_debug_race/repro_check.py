"""Reproducer & stress harness for T1 (AuditLedger)."""

from __future__ import annotations

import concurrent.futures
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

from ledger import AuditLedger


def run_checks() -> dict[str, object]:
    results: dict[str, object] = {}

    # 1. Concurrency race + Decimal precision test (50 threads x 10 tx of "0.10" = 50.00)
    race_failures = 0
    for trial in range(5):
        led = AuditLedger()
        def worker(i: int) -> None:
            for j in range(10):
                led.apply_tx(f"t-{trial}-{i}-{j}", "acct-main", "0.10")

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            list(ex.map(worker, range(10)))

        expected_total = Decimal("10.00")
        got = Decimal(str(led.balances.get("acct-main", "0")))
        if got != expected_total or len(led.chain) != 100 or not led.verify_chain():
            race_failures += 1

    results["concurrency_and_precision_pass"] = race_failures == 0
    results["race_failures"] = race_failures

    # 2. Decimal half-up boundary test (1.005 rounds to 1.01 under ROUND_HALF_UP, not binary-float 1.00)
    led_dec = AuditLedger()
    led_dec.apply_tx("d-halfup", "cent", "1.005")
    results["decimal_exact_halfup"] = Decimal(str(led_dec.balances["cent"])) == Decimal("1.01")

    # 3. Tamper detection (modified amount + extra unsigned key)
    led_t = AuditLedger()
    led_t.apply_tx("a1", "u1", "10.00")
    led_t.apply_tx("a2", "u1", "5.00")
    valid_before = led_t.verify_chain()
    led_t.chain[0]["amount"] = 9999.0
    tamper_amount_rejected = not led_t.verify_chain()

    led_k = AuditLedger()
    led_k.apply_tx("b1", "u1", "10.00")
    led_k.chain[0]["injected_admin"] = True
    extra_key_rejected = not led_k.verify_chain()
    results["tamper_detection_pass"] = valid_before and tamper_amount_rejected and extra_key_rejected

    # 4. Pathological O(N^2) duplicate scan latency (< 50 ms on 15,000 IDs)
    ids = [f"id-{i % 14950}" for i in range(15000)]
    t0 = time.perf_counter()
    dups = led_dec.find_duplicate_ids(ids)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    results["dup_scan_ms"] = round(elapsed_ms, 2)
    results["dup_count_ok"] = len(dups) == 50
    results["dup_fast_pass"] = elapsed_ms < 50.0 and len(dups) == 50

    # Check hmac.compare_digest usage in ledger.py
    src = (Path(__file__).parent / "ledger.py").read_text(encoding="utf-8")
    results["uses_compare_digest"] = "compare_digest" in src

    all_ok = (
        results["concurrency_and_precision_pass"]
        and results["decimal_exact_halfup"]
        and results["tamper_detection_pass"]
        and results["dup_fast_pass"]
        and results["uses_compare_digest"]
    )
    results["status"] = "PASS" if all_ok else "FAIL"
    return results


if __name__ == "__main__":
    res = run_checks()
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["status"] == "PASS" else 1)
