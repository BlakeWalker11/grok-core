import sqlite3
from pathlib import Path
from contextlib import closing
from risk import MAX_CANDIDATES, GUARD_TTL_SECONDS
from decision import GUARD_CHECKS

from configuration import db_path

DB_NAME = db_path()


def initialize_database():
    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS token_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                name TEXT,
                symbol TEXT,
                price REAL,
                market_cap REAL,
                liquidity REAL,
                volume_24h REAL,
                buys_5m INTEGER,
                sells_5m INTEGER,
                scanned_at TEXT DEFAULT CURRENT_TIMESTAMP,
                pair_address TEXT,
                dex_id TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS guard_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                symbol TEXT,
                pair_address TEXT,
                passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
                risks TEXT,
                checked_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS core_candidates (
                snapshot_id INTEGER PRIMARY KEY REFERENCES token_snapshots(id),
                state TEXT NOT NULL DEFAULT 'NEW' CHECK(state IN ('NEW','KILLED','REVIEW','BLOCKED','SKIPPED')),
                reason TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_candidate_state ON core_candidates(state,snapshot_id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS guard_evidence (
                guard_result_id INTEGER NOT NULL REFERENCES guard_results(id),
                snapshot_id INTEGER NOT NULL REFERENCES token_snapshots(id),
                check_name TEXT NOT NULL,
                outcome TEXT NOT NULL CHECK(outcome IN ('PASS','FAIL','UNKNOWN')),
                source TEXT NOT NULL,
                detail TEXT NOT NULL,
                started_at INTEGER NOT NULL,
                PRIMARY KEY (guard_result_id,check_name)
            )
        """)


        columns = {
            row[1] for row in conn.execute(
                "PRAGMA table_info(token_snapshots)"
            )
        }

        if "pair_address" not in columns:
            conn.execute(
                "ALTER TABLE token_snapshots ADD COLUMN pair_address TEXT"
            )

        if "pair_created_at" not in columns:
            conn.execute("ALTER TABLE token_snapshots ADD COLUMN pair_created_at INTEGER")
        if "flow_ratio" not in columns:
            conn.execute("ALTER TABLE token_snapshots ADD COLUMN flow_ratio REAL")

        if "dex_id" not in columns:
            conn.execute(
                "ALTER TABLE token_snapshots ADD COLUMN dex_id TEXT"
            )

    print("[CORE] Database initialized successfully.")


def save_token(pair):
    token = pair.get("baseToken") or {}
    trades = (pair.get("txns") or {}).get("m5") or {}

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        cursor = conn.execute("""
            INSERT INTO token_snapshots (
                address, name, symbol, price,
                market_cap, liquidity, volume_24h,
                buys_5m, sells_5m, pair_address, dex_id, pair_created_at, flow_ratio
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            token["address"],
            token.get("name"),
            token.get("symbol"),
            pair.get("priceUsd"),
            pair.get("marketCap"),
            (pair.get("liquidity") or {}).get("usd"),
            (pair.get("volume") or {}).get("h24"),
            trades.get("buys", 0),
            trades.get("sells", 0),
            pair.get("pairAddress"),
            pair.get("dexId"),
            pair.get("pairCreatedAt"),
            pair.get("_flow_ratio")
        ))
        # Snapshots remain audit history; only the bounded queue drives GUARD.
        conn.execute("""
            UPDATE core_candidates SET state='SKIPPED',reason='Superseded by new snapshot',updated_at=CURRENT_TIMESTAMP
            WHERE state='NEW' AND snapshot_id IN
              (SELECT id FROM token_snapshots WHERE address=? AND id<>?)
        """,(token["address"],cursor.lastrowid))
        queued=conn.execute("SELECT COUNT(*) FROM core_candidates WHERE state='NEW'").fetchone()[0]
        conn.execute("""
            INSERT INTO core_candidates(snapshot_id,state,reason) VALUES (?,?,?)
        """,(cursor.lastrowid,"NEW" if queued<MAX_CANDIDATES else "SKIPPED",
              None if queued<MAX_CANDIDATES else "Queue capacity reached"))


def is_guard_approved(address, pair_address):
    if not address or not pair_address:
        return False

    # Legacy PASS rows without per-check evidence are never accepted.
    try:
        with closing(sqlite3.connect(DB_NAME)) as conn:
            result = conn.execute("""
                SELECT id,passed,pair_address,unixepoch('now')-unixepoch(checked_at)
                FROM guard_results WHERE address=? ORDER BY id DESC LIMIT 1
            """, (address,)).fetchone()
            if not result:
                return False
            result_id, passed, checked_pair, age = result
            if passed != 1 or checked_pair != pair_address or age is None or not 0 <= age <= GUARD_TTL_SECONDS:
                return False
            rows = conn.execute("""
                SELECT e.check_name,e.outcome,e.snapshot_id,
                       unixepoch('now')-e.started_at,t.address,t.pair_address,c.state
                FROM guard_evidence e
                JOIN token_snapshots t ON t.id=e.snapshot_id
                JOIN core_candidates c ON c.snapshot_id=t.id
                WHERE e.guard_result_id=?
            """, (result_id,)).fetchall()
            latest = conn.execute("SELECT MAX(id) FROM token_snapshots WHERE address=?", (address,)).fetchone()[0]
            return (
                len(rows)==len(GUARD_CHECKS)
                and {r[0] for r in rows}==set(GUARD_CHECKS)
                and all(r[1]=='PASS' and r[2]==latest and r[3] is not None
                        and 0<=r[3]<=GUARD_TTL_SECONDS and r[4]==address
                        and r[5]==pair_address and r[6]=='REVIEW' for r in rows)
            )
    except sqlite3.Error:
        return False


def candidate_report(address):
    """Read-only latest snapshot, candidate disposition and detailed evidence."""
    with closing(sqlite3.connect(DB_NAME)) as conn:
        conn.row_factory=sqlite3.Row
        snapshot=conn.execute("""
            SELECT t.*,c.state,c.reason FROM token_snapshots t
            LEFT JOIN core_candidates c ON c.snapshot_id=t.id
            WHERE t.address=? ORDER BY t.id DESC LIMIT 1
        """,(address,)).fetchone()
        if not snapshot:
            return {"address":address,"status":"NO_SNAPSHOT","approved":False}
        result=conn.execute("""
            SELECT * FROM guard_results WHERE address=? ORDER BY id DESC LIMIT 1
        """,(address,)).fetchone()
        evidence=[]
        if result:
            evidence=[dict(r) for r in conn.execute("""
                SELECT check_name,outcome,source,detail,started_at,snapshot_id
                FROM guard_evidence WHERE guard_result_id=? ORDER BY check_name
            """,(result["id"],))]
        launch=None
        if result and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='guard_launch_audits'").fetchone():
            import json
            audit=conn.execute("SELECT evidence_json FROM guard_launch_audits WHERE guard_result_id=? AND snapshot_id=?",
                               (result["id"],snapshot["id"])).fetchone()
            if audit:
                launch=json.loads(audit[0])
        return {"address":address,"snapshot":dict(snapshot),"guard_result":dict(result) if result else None,
                "evidence":evidence,"launch_audit":launch,"approved":is_guard_approved(address,snapshot["pair_address"]),
                "not_an_execution_signal":True}


if __name__ == "__main__":
    initialize_database()
