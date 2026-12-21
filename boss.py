"""Persistent local operator veto. No wallet or exchange credentials."""
from contextlib import closing
from pathlib import Path
import sqlite3

DB_NAME=Path(__file__).with_name("core.sqlite")

def set_veto(enabled,reason):
    with closing(sqlite3.connect(DB_NAME)) as conn,conn:
        _initialize(conn)
        conn.execute("""
            UPDATE boss_state SET veto=?,reason=?,updated_at=CURRENT_TIMESTAMP WHERE id=1
        """,(int(bool(enabled)),reason))

def _initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS boss_state(
            id INTEGER PRIMARY KEY CHECK(id=1),veto INTEGER NOT NULL DEFAULT 1,
            reason TEXT NOT NULL,updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        INSERT INTO boss_state(id,reason) VALUES(1,'Default veto: live execution unavailable')
        ON CONFLICT(id) DO NOTHING
    """)

def main():
    with closing(sqlite3.connect(DB_NAME)) as conn,conn:
        _initialize(conn)
        conn.row_factory=sqlite3.Row
        row=dict(conn.execute("SELECT veto,reason,updated_at FROM boss_state WHERE id=1").fetchone())
    return {**row,"live_enabled":False,"telegram":"NOT_CONFIGURED"}
