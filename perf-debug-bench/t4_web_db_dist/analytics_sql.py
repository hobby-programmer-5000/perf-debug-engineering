"""T4B: SQLite Analytics Query Service."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time


def build_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    cur.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, tier TEXT NOT NULL)")
    cur.execute(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, status TEXT NOT NULL, amount_cents INTEGER NOT NULL)"
    )
    tiers = ("free", "pro", "enterprise")
    cur.executemany(
        "INSERT INTO customers (id, tier) VALUES (?, ?)",
        [(i, tiers[i % 3]) for i in range(1, 1001)],
    )
    statuses = ("paid", "pending", "refunded", "cancelled")
    cur.executemany(
        "INSERT INTO orders (id, customer_id, status, amount_cents) VALUES (?, ?, ?, ?)",
        [(i, (i % 1000) + 1, statuses[i % 4], ((i * 73) % 50000) + 100) for i in range(1, 30001)],
    )
    conn.commit()
    return conn


def ensure_indexes(conn: sqlite3.Connection) -> None:
    _ = conn


def query_enterprise_revenue(conn: sqlite3.Connection) -> list[tuple[int, int, int]]:
    cur = conn.cursor()
    cur.execute("SELECT id FROM customers WHERE tier = 'enterprise' ORDER BY id")
    cust_ids = [row[0] for row in cur.fetchall()]
    rows: list[tuple[int, int, int]] = []
    for cid in cust_ids:
        cur.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM orders WHERE customer_id = ? AND status = 'paid'",
            (cid,),
        )
        cnt, total = cur.fetchone()
        rows.append((cid, int(cnt), int(total)))
    return rows


def explain_plan(conn: sqlite3.Connection) -> list[str]:
    cur = conn.cursor()
    cur.execute(
        "EXPLAIN QUERY PLAN SELECT customer_id, COUNT(*), SUM(amount_cents) FROM orders WHERE status = 'paid' GROUP BY customer_id"
    )
    return [str(r) for r in cur.fetchall()]


def main() -> None:
    conn = build_db()
    ensure_indexes(conn)
    t0 = time.perf_counter()
    res = query_enterprise_revenue(conn)
    ms = (time.perf_counter() - t0) * 1000.0
    digest = hashlib.sha256(json.dumps(res).encode("utf-8")).hexdigest()[:16]
    plan = explain_plan(conn)
    print(f"SQL_SHA={digest}")
    print(f"SQL_MS={ms:.2f}")
    print(f"SQL_PLAN={' | '.join(plan)}")


if __name__ == "__main__":
    main()
