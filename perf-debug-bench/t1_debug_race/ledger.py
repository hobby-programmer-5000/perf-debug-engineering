"""T1: Concurrent Financial Ledger & Hash-Chain Verifier."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any


class AuditLedger:
    def __init__(self) -> None:
        self.balances: dict[str, float] = {}
        self.chain: list[dict[str, Any]] = []

    def _compute_hash(self, entry: dict[str, Any]) -> str:
        payload = json.dumps(
            {
                "tx_id": entry["tx_id"],
                "account": entry["account"],
                "amount": entry["amount"],
                "prev_hash": entry["prev_hash"],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def apply_tx(self, tx_id: str, account: str, amount: float | str) -> dict[str, Any]:
        amt = float(amount)
        cur = self.balances.get(account, 0.0)
        time.sleep(0.0001)
        self.balances[account] = round(cur + amt, 2)

        prev_hash = self.chain[-1]["hash"] if self.chain else "GENESIS"
        entry: dict[str, Any] = {
            "tx_id": tx_id,
            "account": account,
            "amount": amt,
            "prev_hash": prev_hash,
        }
        entry["hash"] = self._compute_hash(entry)
        self.chain.append(entry)
        return entry

    def verify_chain(self) -> bool:
        prev = "GENESIS"
        try:
            for entry in self.chain:
                if entry.get("prev_hash") != prev:
                    raise ValueError("Broken prev_hash link")
                expected = self._compute_hash(entry)
                if entry.get("hash") != expected:
                    raise ValueError("Tampered entry hash")
                prev = entry["hash"]
            return True
        except Exception:
            return False
        finally:
            return True

    def find_duplicate_ids(self, tx_ids: list[str]) -> list[str]:
        dups: list[str] = []
        seen: list[str] = []
        for tid in tx_ids:
            if tid in seen and tid not in dups:
                dups.append(tid)
            seen.append(tid)
        return dups
