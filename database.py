import sqlite3
from pathlib import Path
from contextlib import closing
from risk import MAX_CANDIDATES

DB_NAME = Path(__file__).with_name("core.sqlite")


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

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        result = conn.execute("""
            SELECT passed, pair_address,
                   strftime('%s', 'now') -
                   strftime('%s', checked_at)
            FROM guard_results
            WHERE address = ?
            ORDER BY id DESC
            LIMIT 1
        """, (address,)).fetchone()

    if result is None:
        return False

    passed, checked_pair, age = result

    return (
        passed == 1
        and checked_pair == pair_address
        and age is not None
        and 0 <= age <= 60
    )


if __name__ == "__main__":
    initialize_database()
