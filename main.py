"""Grok Core: read-only research runtime and operator commands."""
import argparse
import json
import threading
import os
import paper_runtime
from contextlib import closing
import sqlite3

import database
import scout
import guard
import whale_monitor
import pulse
import skeptic
import sniper
import banker
import boss
import telegram_control
import market_context


def initialize():
    database.initialize_database()
    whale_monitor.initialize()
    boss.main()


def record_stage(stage, success, error=None):
    with closing(sqlite3.connect(database.DB_NAME)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS core_stage_status (
                stage TEXT PRIMARY KEY, successful INTEGER NOT NULL,
                checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, error TEXT
            )
        """)
        conn.execute("""
            INSERT INTO core_stage_status(stage,successful,error) VALUES (?,?,?)
            ON CONFLICT(stage) DO UPDATE SET successful=excluded.successful,
                error=excluded.error,checked_at=CURRENT_TIMESTAMP
        """,(stage,int(success),error))


def run_cycle(discover=False,sample_pools=False,observe_market=False,pulse_x=False,owner_scan=False,launch_audit=False):
    results = {}
    if observe_market:
        market_context.observe()
    for name, handler in (
        ("SCOUT", lambda: scout.main(sample_pools=sample_pools)), ("GUARD", lambda: guard.main(owner_scan=owner_scan,launch_audit=launch_audit)),
        ("WHALE", lambda: whale_monitor.run_cycle(discover=discover)),
        ("PULSE",lambda: pulse.main(enable_x=pulse_x)),("SKEPTIC",skeptic.main),
        ("SNIPER",sniper.main),("BANKER",banker.main),("BOSS",boss.main),
    ):
        print(f"[CORE] Starting {name}")
        try:
            value = handler()
            record_stage(name, True)
            results[name] = {"ok":True,"result":value}
        except Exception as exc:
            kind = type(exc).__name__
            record_stage(name, False, kind)
            results[name] = {"ok":False,"error":kind}
            print(f"[CORE] {name} error: {kind}")
    return results


def status():
    with closing(sqlite3.connect(database.DB_NAME)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            stages = [dict(r) for r in conn.execute("SELECT * FROM core_stage_status ORDER BY stage")]
        except sqlite3.OperationalError:
            stages = []
        snapshots = conn.execute("SELECT COUNT(*) FROM token_snapshots").fetchone()[0]
        guard_count = conn.execute("SELECT COUNT(*) FROM guard_results").fetchone()[0]
        candidates=dict(conn.execute("SELECT state,COUNT(*) FROM core_candidates GROUP BY state"))
    return {"mode":"MONITOR_ONLY","live_trading":False,"stages":stages,
            "token_snapshots":snapshots,"guard_results":guard_count,"candidates":candidates,
            "whale":whale_monitor.status(),"boss":boss.main(),"market":market_context.status(),"paper":paper_runtime.report()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--once", action="store_true", help="Run one cycle and exit")
    actions.add_argument("--kill",action="store_true",help="Persist local execution veto")
    actions.add_argument("--preflight",action="store_true",help="Read-only RPC and Telegram connection checks (uses configured credentials locally)")
    actions.add_argument("--readiness", action="store_true", help="Read-only monitoring readiness and live blockers")
    actions.add_argument("--paper-report",action="store_true",help="Read strict virtual performance without contacting markets")
    actions.add_argument("--status", action="store_true", help="Show database status without RPC")
    actions.add_argument("--watch", metavar="PUBLIC_ADDRESS", help="Add an unverified watchlist wallet")
    actions.add_argument("--unwatch", metavar="PUBLIC_ADDRESS", help="Disable a watched wallet")
    actions.add_argument("--retry", metavar="PUBLIC_ADDRESS", help="Reset exhausted wallet RPC retries")
    actions.add_argument("--wallet-report", metavar="PUBLIC_ADDRESS", help="Show partial SOL PnL and coverage")
    actions.add_argument("--candidate-report", metavar="PUBLIC_MINT", help="Show saved GUARD evidence for the latest candidate")
    parser.add_argument("--discover",action="store_true",help="Opt in to bounded public wallet sampling")
    parser.add_argument("--interval",type=int,default=60)
    parser.add_argument("--telegram",action="store_true",help="Enable owner-only Telegram monitoring controls")
    parser.add_argument("--sample-pools",action="store_true",help="Sample recent PumpSwap creation transactions (bounded extra RPC)")
    parser.add_argument("--owner-scan",action="store_true",help="Opt in to one bounded classic SPL account scan per cycle")
    parser.add_argument("--launch-audit",action="store_true",help="Opt in to one bounded finalized developer-origin audit per cycle")
    parser.add_argument("--paper",action="store_true",help="Opt in to automated strict paper monitoring (virtual USD only)")
    parser.add_argument("--market",action="store_true",help="Record a read-only SOL/USDC market observation")
    parser.add_argument("--pulse-x",action="store_true",help="Opt in to X API sampling; API quota or fees may apply")
    args = parser.parse_args(argv)
    if args.interval < 10:
        parser.error("interval must be at least 10 seconds")
    if args.preflight:
        import preflight
        print(json.dumps(preflight.run(),indent=2))
        return
    if args.readiness:
        import readiness
        print(json.dumps(readiness.snapshot(),indent=2))
        return
    if args.paper_report:
        print(json.dumps(paper_runtime.report(),indent=2))
        return
    paper_enabled=args.paper or os.getenv("GROK_CORE_PAPER")=="1"
    initialize()
    if args.kill:
        boss.set_veto(True,"Operator kill")
        result=boss.main()
    elif args.status:
        result = status()
    elif args.watch:
        result = {"watch_added":whale_monitor.watch(args.watch),"qualified":False}
    elif args.unwatch:
        result = {"watch_disabled":whale_monitor.unwatch(args.unwatch)}
    elif args.retry:
        result = {"reset":whale_monitor.reset_retries(args.retry)}
    elif args.wallet_report:
        result = whale_monitor.wallet_report(args.wallet_report)
    elif args.candidate_report:
        result = database.candidate_report(args.candidate_report)
    elif args.once:
        result = run_cycle(args.discover,args.sample_pools,args.market,args.pulse_x,args.owner_scan,args.launch_audit or os.getenv('GROK_CORE_LAUNCH_AUDIT')=='1')
        if paper_enabled:
            result["PAPER"]=paper_runtime.tick()
    else:
        print("[CORE] Monitoring only: no orders or wallet signatures")
        shutdown, restart_requested = threading.Event(), threading.Event()
        worker = None
        paper_worker=None
        try:
            if paper_enabled:
                paper_worker=paper_runtime.start(shutdown)
                print("[PAPER] Strict virtual ledger enabled; no real trading")
            if args.telegram:
                worker=telegram_control.start(shutdown,restart_requested)
                if worker is None:
                    print("[BOSS] Telegram requested but credentials not configured")
            while not restart_requested.is_set():
                print(json.dumps(run_cycle(args.discover,args.sample_pools,args.market,args.pulse_x,args.owner_scan,args.launch_audit or os.getenv('GROK_CORE_LAUNCH_AUDIT')=='1'), default=str))
                restart_requested.wait(args.interval)
        except KeyboardInterrupt:
            print("[CORE] Stopped")
        finally:
            shutdown.set()
            if paper_worker:
                paper_worker.join(timeout=25)
            if worker:
                worker.join(timeout=1)
                boss.channel_status("telegram","STOPPED")
        if restart_requested.is_set():
            print("[CORE] Owner requested restart; monitoring only")
            raise SystemExit(75)
        return
    print(json.dumps(result, indent=2,default=str))


if __name__ == "__main__":
    main()
