#!/usr/bin/env python3
"""Load -> dedupe -> match -> score -> route -> sync. Safe to run as often as you like."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path

import psycopg

import crm as writers
from crm import dry_run
from crm.salesforce import AuthError

HERE = Path(__file__).parent
DSN = os.environ.get("DATABASE_URL", "postgresql://demo:demo@localhost:5432/routing")
STEPS = ["02_dedupe.sql", "03_match.sql", "04_score.sql", "05_route.sql"]
LOCK = 727001

LOADS = {
    "reps": ["rep_id", "name", "territory", "segment", "active"],
    "accounts": ["account_id", "name", "domain", "alt_domains", "employees", "region", "industry", "owner_id"],
    "leads": ["lead_id", "email", "first_name", "last_name", "company", "title", "region", "employees", "source", "created_at"],
}


def load(cur, data_dir):
    for table, cols in LOADS.items():
        with open(Path(data_dir) / f"{table}.csv", newline="") as fh:
            rows = [[(r[c] if c == "alt_domains" else r[c] or None) for c in cols] for r in csv.DictReader(fh)]
        sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[1:])
        cur.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                        f"ON CONFLICT ({cols[0]}) DO UPDATE SET {sets}", rows)


def payloads(cur):
    cur.execute("""
        SELECT l.lead_id, l.email_key, l.first_name, l.last_name, l.company, r.owner_id, r.queue, r.reason, s.score, s.why
        FROM lead_route r JOIN leads l USING (lead_id) JOIN lead_score s USING (lead_id) ORDER BY l.lead_id""")
    for lead_id, email, first, last, company, owner, queue, reason, score, why in cur.fetchall():
        yield lead_id, {"email": email, "firstname": first or "", "lastname": last or "", "company": company or "",
                        "lead_owner": owner or "", "lead_queue": queue, "lead_score": str(score),
                        "lead_why": f"{why} | {reason}"}


def sync(cur, crm):
    cur.execute("SELECT lead_id, payload_hash FROM crm_sync WHERE target = %s", (crm.NAME,))
    known = dict(cur.fetchall())
    pending = []
    for lead_id, p in payloads(cur):
        h = hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()
        if known.get(lead_id) != h:
            pending.append((lead_id, h, p))
    confirmed = crm.upsert([p for _, _, p in pending]) if pending else set()
    errors = getattr(crm, "errors", {})
    written = failed = 0
    for lead_id, h, p in pending:
        ok = p["email"] in confirmed
        written, failed = written + ok, failed + (not ok)
        cur.execute("INSERT INTO audit_log (lead_id, action, detail) VALUES (%s, %s, %s)",
                    (lead_id, f"{crm.NAME}:{'update' if lead_id in known else 'create'}" if ok else f"{crm.NAME}:failed",
                     json.dumps(p if ok else {**p, "error": errors.get(p["email"], "not confirmed")})))
        if ok:
            cur.execute("""INSERT INTO crm_sync (lead_id, target, payload_hash) VALUES (%s, %s, %s)
                           ON CONFLICT (lead_id, target) DO UPDATE SET payload_hash = EXCLUDED.payload_hash, synced_at = now()""",
                        (lead_id, crm.NAME, h))
    return written, failed


def run(conn, data_dir=HERE / "data", crm=dry_run):
    # Session lock, so it covers the CRM write too and not only the SQL.
    if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
        raise SystemExit("another run is in progress")
    conn.commit()
    try:
        return _run(conn, data_dir, crm)
    finally:
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
        conn.commit()


def _run(conn, data_dir, crm):
    with conn.transaction(), conn.cursor() as cur:
        cur.execute((HERE / "sql/01_schema.sql").read_text())
        load(cur, data_dir)
        for step in STEPS:
            cur.execute((HERE / "sql" / step).read_text())
    # Separate transaction: a CRM failure must not roll back routing.
    with conn.transaction(), conn.cursor() as cur:
        written, failed = sync(cur, crm)
    with conn.cursor() as cur:
        cur.execute("""SELECT count(*), count(*) FILTER (WHERE invalid_reason IS NOT NULL), count(*) FILTER (WHERE duplicate_of IS NOT NULL) FROM leads""")
        total, bad, dupes = cur.fetchone()
        cur.execute("SELECT method, count(*) FROM lead_match GROUP BY 1 ORDER BY 1")
        match = dict(cur.fetchall())
        cur.execute("SELECT queue, count(*) FROM lead_route GROUP BY 1 ORDER BY 1")
        queues = dict(cur.fetchall())
        cur.execute("SELECT owner_id, count(*) FROM lead_route WHERE owner_id IS NOT NULL GROUP BY 1 ORDER BY 1")
        owners = dict(cur.fetchall())
    conn.commit()
    return {"leads": total, "bad_email": bad, "duplicates": dupes, "match": match, "queues": queues,
            "owners": owners, "crm_written": written, "crm_failed": failed}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--crm", choices=writers.CHOICES, help="default: $CRM, else dry-run")
    ap.add_argument("--data", default=str(HERE / "data"))
    a = ap.parse_args()
    with psycopg.connect(DSN) as conn:
        try:
            result = run(conn, a.data, writers.get(a.crm))
        except AuthError as e:
            raise SystemExit(f"salesforce: {e}. Routing was saved; nothing was sent.") from None
        for k, v in result.items():
            print(f"{k:<12} {v}")


if __name__ == "__main__":
    main()
