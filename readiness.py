"""Credential-presence and database readiness, without secrets or network."""
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import database


def configure_status():
    path=Path(__file__).with_name(".env")
    if path.is_file():
        from dotenv import dotenv_values
        local=dotenv_values(path)
    else:
        local={}
    def present(key):
        return bool((os.getenv(key,local.get(key) or "")).strip())
    owner=os.getenv("TELEGRAM_OWNER_ID",local.get("TELEGRAM_OWNER_ID") or "")
    telegram=present("TELEGRAM_BOT_TOKEN") and owner.isdecimal() and int(owner)>0
    return {"helius_configured":present("HELIUS_API_KEY"),
            "telegram_configured":telegram,"x_configured":present("X_BEARER_TOKEN")}


def snapshot():
    """Read only. Starting the dashboard cannot initialize or mutate a database."""
    r={"mode":"MONITOR_ONLY","live_trading":False,"qualification_available":False,
       "config":configure_status(),"db_available":False,"stages":[],"candidates":[],
       "counts":{},"queue":{},"veto":True,"telegram":"NOT_RUNNING", "market":"STAND_DOWN",
       "live_blockers":["Unverified hard GUARD checks","Wallet-wide PnL and rug-link evidence incomplete",
                        "Uncalibrated conviction inputs","No live order or funds adapter",
                        "No verified production deployment or end-to-end live break tests"]}
    import paper_runtime
    r["paper"]=paper_runtime.report()
    if not database.DB_NAME.is_file():
        return r
    try:
        uri=database.DB_NAME.resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri,uri=True,timeout=2)) as conn:
            conn.row_factory=sqlite3.Row
            def rows(query):
                try:
                    return [dict(row) for row in conn.execute(query)]
                except sqlite3.OperationalError:
                    return []
            def count(table):
                v=rows("SELECT COUNT(*) AS n FROM "+table)
                return v[0]["n"] if v else 0
            r["db_available"]=True
            r["counts"]={"snapshots":count("token_snapshots"),"guard_results":count("guard_results"),
                         "watched_wallets":count("whale_watchlist"),"analyzed_trades":count("whale_trades")}
            r["stages"]=rows("SELECT stage,successful,checked_at,error FROM core_stage_status ORDER BY stage")
            r["queue"]={v["status"]:v["n"] for v in rows("SELECT status,COUNT(*) n FROM whale_transaction_queue GROUP BY status")}
            r["candidates"]=rows("""
                SELECT t.id,t.symbol,t.address,t.pair_address,t.liquidity,t.scanned_at,c.state,c.reason,
                       a.blockers AS entry_blockers,a.checked_at AS assessed_at
                FROM token_snapshots t JOIN core_candidates c ON t.id=c.snapshot_id
                LEFT JOIN entry_assessments a ON a.snapshot_id=t.id
                WHERE t.id IN (SELECT MAX(id) FROM token_snapshots GROUP BY address)
                ORDER BY t.id DESC LIMIT 20
            """)
            if not r["candidates"]:
                r["candidates"]=rows("""
                    SELECT t.id,t.symbol,t.address,t.pair_address,t.liquidity,t.scanned_at,c.state,c.reason
                    FROM token_snapshots t JOIN core_candidates c ON t.id=c.snapshot_id
                    WHERE t.id IN (SELECT MAX(id) FROM token_snapshots GROUP BY address)
                    ORDER BY t.id DESC LIMIT 20
                """)
            state=rows("SELECT veto FROM boss_state WHERE id=1")
            if state:
                r["veto"]=bool(state[0]["veto"])
            channel=rows("SELECT state FROM boss_channel_status WHERE channel='telegram' AND unixepoch('now')-checked_at BETWEEN 0 AND 90")
            if channel:
                r["telegram"]=channel[0]["state"]
    except sqlite3.Error:
        r["db_available"]=False
    return r
