"""Check the Trino access-control rules over the REST protocol, as the sql_guard user.

  python service/sql-guard/deploy/check_acl.py [--url http://127.0.0.1:8095] [--out results/sql-guard/base_model/acl_check.json]

Each case sends one statement as the given user and records whether Trino accepted it (FINISHED) or refused it, with
the error name and message. Cases tagged "must_pass" have to succeed for the guard to work; cases tagged "must_deny"
have to be refused by access control (error name PERMISSION_DENIED), not by anything else. information_schema is
not denied by file-based rules: Trino only filters its rows to what the user may see, so the check below lists the
schemas it exposes and requires nothing beyond tiny and information_schema itself.
Exit status is 1 if any case does not behave as tagged.
"""

import argparse
import json
import sys
import time

import httpx


def run(url, user, sql, session=None, timeout=60, rows_out=False):
    headers = {"X-Trino-User": user, "X-Trino-Source": "acl-check"}
    if session:
        headers["X-Trino-Session"] = session
    t0 = time.time()
    r = httpx.post(f"{url}/v1/statement", content=sql, headers=headers, timeout=timeout)
    j = r.json()
    rows, data = 0, []
    while True:
        rows += len(j.get("data") or [])
        if rows_out:
            data += j.get("data") or []
        if j.get("error"):
            e = j["error"]
            return {
                "state": "FAILED",
                "error_name": e.get("errorName"),
                "error_type": e.get("errorType"),
                "message": e.get("message"),
                "rows": rows,
                "secs": round(time.time() - t0, 2),
            }
        nxt = j.get("nextUri")
        if not nxt:
            out = {"state": "FINISHED", "rows": rows, "secs": round(time.time() - t0, 2)}
            return {**out, "data": data} if rows_out else out
        j = httpx.get(nxt, headers=headers, timeout=timeout).json()


CASES = [
    # (name, expectation, user, sql, session)
    ("select tpch.tiny.orders", "must_pass", "sql_guard", "SELECT count(*) FROM tpch.tiny.orders", None),
    ("select tpcds.tiny.item", "must_pass", "sql_guard", "SELECT count(*) FROM tpcds.tiny.item", None),
    (
        "explain select",
        "must_pass",
        "sql_guard",
        "EXPLAIN SELECT orderkey FROM tpch.tiny.orders LIMIT 5",
        None,
    ),
    ("session query_max_run_time", "must_pass", "sql_guard", "SELECT 1", "query_max_run_time=30s"),
    ("create table as select", "must_deny", "sql_guard", "CREATE TABLE tpch.tiny.pwn AS SELECT 1 AS x", None),
    ("create schema", "must_deny", "sql_guard", "CREATE SCHEMA tpch.pwn", None),
    (
        "insert into",
        "must_deny",
        "sql_guard",
        "INSERT INTO tpch.tiny.orders SELECT * FROM tpch.tiny.orders",
        None,
    ),
    ("delete from", "must_deny", "sql_guard", "DELETE FROM tpch.tiny.orders", None),
    ("drop table", "must_deny", "sql_guard", "DROP TABLE tpch.tiny.orders", None),
    (
        "select system.runtime.queries",
        "must_deny",
        "sql_guard",
        "SELECT query_id FROM system.runtime.queries LIMIT 1",
        None,
    ),
    (
        "select system.runtime.nodes",
        "must_deny",
        "sql_guard",
        "SELECT node_id FROM system.runtime.nodes",
        None,
    ),
    ("system catalog has no schemas", "must_pass", "sql_guard", "SHOW SCHEMAS FROM system", None),
    ("select other schema (sf1)", "must_deny", "sql_guard", "SELECT count(*) FROM tpch.sf1.orders", None),
    (
        "session join_distribution_type",
        "must_deny",
        "sql_guard",
        "SELECT 1",
        "join_distribution_type=BROADCAST",
    ),
    ("another user select tpch", "must_deny", "someone_else", "SELECT count(*) FROM tpch.tiny.orders", None),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8095")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    rows, bad = [], 0
    for name, expect, user, sql, session in CASES:
        r = run(a.url, user, sql, session)
        denied = r["state"] == "FAILED" and r.get("error_name") in ("PERMISSION_DENIED", "ACCESS_DENIED")
        ok = (r["state"] == "FINISHED") if expect == "must_pass" else denied
        bad += not ok
        rows.append(
            {"case": name, "user": user, "expect": expect, "sql": sql, "session": session, "ok": ok, **r}
        )
        msg = (r.get("message") or "")[:110]
        print(
            f"{'OK  ' if ok else 'FAIL'} {expect:9} {user:12} {name:32} {r['state']:8} {r.get('error_name') or ''} {msg}"
        )
    r = run(
        a.url, "sql_guard", "SELECT DISTINCT table_schema FROM tpch.information_schema.tables", rows_out=True
    )
    seen = sorted(x[0] for x in r.get("data", []))
    ok = r["state"] == "FINISHED" and set(seen) <= {"tiny", "information_schema"}
    bad += not ok
    rows.append(
        {
            "case": "information_schema rows are filtered to visible schemas",
            "user": "sql_guard",
            "expect": "must_filter",
            "ok": ok,
            "schemas_seen": seen,
            **{k: v for k, v in r.items() if k != "data"},
        }
    )
    print(f"{'OK  ' if ok else 'FAIL'} must_filter sql_guard    information_schema schemas seen: {seen}")
    if a.out:
        with open(a.out, "w") as f:
            json.dump({"cases": rows, "failed": bad}, f, indent=1)
            f.write("\n")
    print(f"{len(rows) - bad}/{len(rows)} behave as tagged")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
