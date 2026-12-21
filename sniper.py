"""Research entry verdicts, not order submission."""
from contextlib import closing
import sqlite3
import json

import database
import boss
import market_context
import skeptic
from paper import enter as simulate_entry


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entry_assessments(
            snapshot_id INTEGER PRIMARY KEY REFERENCES token_snapshots(id),
            checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            allowed INTEGER NOT NULL CHECK(allowed=0),
            blockers TEXT NOT NULL
        )
    """)


def main():
    """Store an explicit no-order verdict for every recent latest candidate."""
    veto=boss.main()["veto"]
    mode=market_context.status()["mode"]
    with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
        initialize(conn)
        rows=conn.execute("""
            SELECT t.id,t.address,t.pair_address,c.state
            FROM token_snapshots t JOIN core_candidates c ON t.id=c.snapshot_id
            WHERE t.id IN (SELECT MAX(id) FROM token_snapshots GROUP BY address)
              AND t.scanned_at>=datetime('now','-10 minutes')
            ORDER BY t.id DESC LIMIT 120
        """).fetchall()
        for snapshot,address,pair,state in rows:
            reasons=["No live execution adapter","Conviction inputs unavailable",
                     "No qualified WHALE evidence","PULSE score unavailable"]
            if veto:
                reasons.append("BOSS veto active")
            if mode=="STAND_DOWN":
                reasons.append("Market stand-down")
            if not database.is_guard_approved(address,pair):
                reasons.append("GUARD approval absent, blocked, or stale")
            reasons+=["SKEPTIC: "+q for q in skeptic.objections({})]
            conn.execute("""
                INSERT INTO entry_assessments(snapshot_id,allowed,blockers) VALUES(?,0,?)
                ON CONFLICT(snapshot_id) DO UPDATE SET blockers=excluded.blockers,checked_at=CURRENT_TIMESTAMP
            """,(snapshot,json.dumps(reasons)))
    return {"mode":"MONITOR_ONLY","assessed":len(rows),"allowed":0,
            "reason":"No live transaction submission; strict paper runtime is opt-in"}
