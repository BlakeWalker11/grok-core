"""Persistent local operator veto. No wallet or exchange credentials."""
from contextlib import closing
from pathlib import Path
import sqlite3

from configuration import db_path

DB_NAME = db_path()

def set_veto(enabled,reason):
    with closing(sqlite3.connect(DB_NAME)) as conn,conn:
        _initialize(conn)
        conn.execute("""
            UPDATE boss_state SET veto=?,reason=?,updated_at=CURRENT_TIMESTAMP WHERE id=1
        """,(int(bool(enabled)),reason))
        if enabled:
            import time
            from paper_runtime import stop_in_transaction
            stop_in_transaction(conn,int(time.time()),reason)

def _initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS boss_state(
            id INTEGER PRIMARY KEY CHECK(id=1),veto INTEGER NOT NULL DEFAULT 1,
            reason TEXT NOT NULL,updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS boss_channel_status(
            channel TEXT PRIMARY KEY,state TEXT NOT NULL,checked_at INTEGER NOT NULL
        )
    """)
    conn.execute("""
        INSERT INTO boss_state(id,reason) VALUES(1,'Default veto: live execution unavailable')
        ON CONFLICT(id) DO NOTHING
    """)

def channel_status(channel,state):
    with closing(sqlite3.connect(DB_NAME,timeout=15)) as conn,conn:
        _initialize(conn)
        conn.execute("""
            INSERT INTO boss_channel_status(channel,state,checked_at) VALUES(?,?,unixepoch('now'))
            ON CONFLICT(channel) DO UPDATE SET state=excluded.state,checked_at=excluded.checked_at
        """,(channel,state))


def main():
    with closing(sqlite3.connect(DB_NAME)) as conn,conn:
        _initialize(conn)
        conn.row_factory=sqlite3.Row
        row=dict(conn.execute("SELECT veto,reason,updated_at FROM boss_state WHERE id=1").fetchone())
        channel=conn.execute("SELECT state,unixepoch('now')-checked_at FROM boss_channel_status WHERE channel='telegram'").fetchone()
    state=channel[0] if channel and 0<=channel[1]<=90 else "NOT_RUNNING"
    return {**row,"live_enabled":False,"telegram":state}
