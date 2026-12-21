import sqlite3
from pathlib import Path

DB_NAME = Path(__file__).with_name("core.sqlite")


def initialize_database():
    with sqlite3.connect(DB_NAME) as conn:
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

        columns = {
            row[1] for row in conn.execute(
                "PRAGMA table_info(token_snapshots)"
            )
        }

        if "pair_address" not in columns:
            conn.execute(
                "ALTER TABLE token_snapshots ADD COLUMN pair_address TEXT"
            )

        if "dex_id" not in columns:
            conn.execute(
                "ALTER TABLE token_snapshots ADD COLUMN dex_id TEXT"
            )

    print("[CORE] Database initialized successfully.")


def save_token(pair):
    token = pair.get("baseToken") or {}
    trades = (pair.get("txns") or {}).get("m5") or {}

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            INSERT INTO token_snapshots (
                address, name, symbol, price,
                market_cap, liquidity, volume_24h,
                buys_5m, sells_5m, pair_address, dex_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            pair.get("dexId")
        ))


def is_guard_approved(address, pair_address):
    if not address or not pair_address:
        return False

    with sqlite3.connect(DB_NAME) as conn:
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
