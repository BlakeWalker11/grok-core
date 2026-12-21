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
                scanned_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

    print("[CORE] Database initialized successfully.")

if __name__ == "__main__":
    initialize_database()
def save_token(pair):
    token = pair.get("baseToken") or {}
    trades = (pair.get("txns") or {}).get("m5") or {}

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            INSERT INTO token_snapshots (
                address, name, symbol, price,
                market_cap, liquidity, volume_24h,
                buys_5m, sells_5m
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            token["address"],
            token.get("name"),
            token.get("symbol"),
            pair.get("priceUsd"),
            pair.get("marketCap"),
            (pair.get("liquidity") or {}).get("usd"),
            (pair.get("volume") or {}).get("h24"),
            trades.get("buys", 0),
            trades.get("sells", 0)
        ))
