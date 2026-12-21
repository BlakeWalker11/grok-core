"""Durable monitoring alerts and the owner-only daily summary outbox."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
import sqlite3
import time
from decimal import Decimal as D

import boss


def connect():
    return sqlite3.connect(boss.DB_NAME,timeout=15)


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS boss_outbox(
            event_key TEXT PRIMARY KEY, message TEXT NOT NULL,
            created_at INTEGER NOT NULL, sent_at INTEGER,
            attempts INTEGER NOT NULL DEFAULT 0, last_attempt_at INTEGER,
            last_error TEXT
        )
    """)


def _exists(conn,table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is not None


def _enqueue(conn,key,message,now):
    return conn.execute("INSERT OR IGNORE INTO boss_outbox(event_key,message,created_at) VALUES(?,?,?)",
                        (key,message,now)).rowcount


def collect(now=None):
    now=int(time.time()) if now is None else now
    dt=datetime.fromtimestamp(now,timezone.utc)
    added=0
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        initialize(conn)
        boss._initialize(conn)
        veto,reason,updated=conn.execute("SELECT veto,reason,updated_at FROM boss_state WHERE id=1").fetchone()
        if veto and reason in ("Operator kill","Telegram owner kill"):
            added+=_enqueue(conn,"kill:"+str(updated)+":"+reason,
                            "Grok Core: operator veto is enabled. Monitoring only; no real positions.",now)
        hour=now//3600
        if _exists(conn,"core_stage_status"):
            failures=conn.execute("SELECT stage FROM core_stage_status WHERE successful=0 ORDER BY stage").fetchall()
            for (stage,) in failures:
                # Per-stage hourly throttle; only known stage labels.
                if stage in ("SCOUT","GUARD","WHALE","PULSE","SKEPTIC","SNIPER","BANKER","BOSS"):
                    added+=_enqueue(conn,f"failure:{stage}:{hour}",f"Grok Core: {stage} encountered an error. Review monitoring logs.",now)
        if _exists(conn,"guard_results"):
            blocked=conn.execute("SELECT COUNT(*) FROM guard_results WHERE passed=0 AND unixepoch(checked_at) BETWEEN ? AND ?",
                                 (hour*3600,now)).fetchone()[0]
            if blocked:
                added+=_enqueue(conn,f"guard-block:{hour}",f"Grok Core: GUARD rejected {blocked} candidate check(s) so far this hour. Unknown evidence remains blocked.",now)
        if _exists(conn,"paper_runtime") and _exists(conn,"paper_events"):
            status=conn.execute("SELECT last_error FROM paper_runtime WHERE id=1").fetchone()
            if status and status[0]:
                added+=_enqueue(conn,f"paper-error:{hour}","Grok Core: strict paper poll failed. Review logs; no live trading.",now)
            # Only runtime-ledger events, never standalone replay fixtures.
            rows=conn.execute("""
                SELECT e.id,e.event,e.token,e.amount,e.price,e.reason,e.realized_pnl
                FROM paper_events e
                LEFT JOIN boss_outbox b ON b.event_key='paper-event:'||e.id
                WHERE b.event_key IS NULL AND e.event IN
                   ('PAPER_FILL','PAPER_EXIT','DAILY_KILL','DAILY_GAP_KILL','STAGE_CHANGE','VAULT_RESERVE')
                ORDER BY e.id LIMIT 25
            """).fetchall()
            for ident,event,token,amount,price,reason,pnl in rows:
                msg="Grok Core · STRICT PAPER ONLY (virtual USD)\n"+event
                if token:
                    msg+="\nMint: "+str(token)[:64]
                if amount is not None:
                    msg+=f"\nAmount: ${D(amount):.2f}"
                if price is not None:
                    msg+=f"\nModeled price: {price}"
                if pnl is not None:
                    msg+=f"\nSimulated realized PnL: ${D(pnl):.2f}"
                msg+="\n"+reason[:250]
                added+=_enqueue(conn,"paper-event:"+str(ident),msg,now)
        if dt.hour*60+dt.minute>=450:
            prior=(dt.date()-timedelta(days=1)).isoformat()
            lo=int(datetime.fromisoformat(prior).replace(tzinfo=timezone.utc).timestamp())
            hi=lo+86400
            snapshots=conn.execute("SELECT COUNT(*) FROM token_snapshots WHERE unixepoch(scanned_at)>=? AND unixepoch(scanned_at)<?",(lo,hi)).fetchone()[0] if _exists(conn,"token_snapshots") else 0
            results=conn.execute("SELECT COUNT(*),COALESCE(SUM(passed),0) FROM guard_results WHERE unixepoch(checked_at)>=? AND unixepoch(checked_at)<?",(lo,hi)).fetchone() if _exists(conn,"guard_results") else (0,0)
            added+=_enqueue(conn,"ledger:"+prior,
                            f"Grok Core monitoring ledger · {prior} UTC\nSnapshots: {snapshots}\n"
                            f"GUARD evaluations: {results[0]} (stored pass flags: {results[1]})\n"
                            "No live orders or real PnL. Wallet qualification remains unverified.",now)
            if _exists(conn,"paper_observed_days"):
                day=conn.execute("SELECT quality,realized_pnl FROM paper_observed_days WHERE day_key=?",(prior,)).fetchone()
                if day:
                    summary=conn.execute("""
                        SELECT start_equity,end_equity FROM paper_days WHERE day_key=?
                    """,(prior,)).fetchone()
                    detail=(f"\nObserved opening equity: ${D(summary[0]):.2f}\nObserved closing equity: ${D(summary[1]):.2f}"
                            if summary else "\nNo reliable day-boundary portfolio valuation")
                    added+=_enqueue(conn,"paper-ledger:"+prior,
                        f"Grok Core strict paper · {prior} UTC\nCoverage: {day[0]}\nSimulated realized PnL: ${D(day[1]):.2f}"+detail+
                        "\nVirtual money only. No real transfers.",now)
    return added


def flush(send,now=None,limit=5):
    """Single worker, bounded retries; API success then DB mark (at-least-once).
    Never persist credential-bearing exceptions. Ambiguous network failures may
    repeat a notification, but never repeat a trading action.
    """
    now=int(time.time()) if now is None else now
    if not 1<=limit<=20:
        raise ValueError("Invalid alert limit")
    with closing(connect()) as conn,conn:
        initialize(conn)
        pending=conn.execute("""
            SELECT event_key,message FROM boss_outbox
            WHERE sent_at IS NULL AND attempts<5 AND (last_attempt_at IS NULL OR last_attempt_at<=?)
            ORDER BY created_at,event_key LIMIT ?
        """,(now-60,limit)).fetchall()
    sent=0
    for key,message in pending:
        error=None
        try:
            send(message)
        except Exception as exc:
            error=type(exc).__name__
        with closing(connect()) as conn,conn:
            conn.execute("""
                UPDATE boss_outbox SET attempts=attempts+1,last_attempt_at=?,last_error=?,sent_at=?
                WHERE event_key=? AND sent_at IS NULL
            """,(now,error,now if error is None else None,key))
        sent+=int(error is None)
    return sent
