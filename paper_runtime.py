"""Strict automated paper monitoring with observed quotes and a virtual ledger.

No credentials, signing, swaps or transfers. No hypothetical approval override.
The production policy intentionally remains fail-closed where providers are
missing. Offline tests may inject fixtures; these are never loaded by the CLI.
"""
from contextlib import closing
from decimal import Decimal as D, InvalidOperation
from datetime import datetime, timezone, timedelta
import json
import sqlite3
import threading
import time

import database
import paper
import decision
import risk
import scout
import market_context
import skeptic
from solana_codec import is_pubkey

DEFAULT_BALANCE=D("100")
DEFAULT_FEE_BPS=D("100")
DEFAULT_SLIPPAGE_BPS=D("50")
INTERVAL=20
MAX_QUOTE_AGE=45
MAX_CANDIDATES_PER_TICK=15
QUOTE_SOURCE="DexScreener USD pair observation (not executable)"
MODE="STRICT_PAPER_ONLY"


def _connect(readonly=False):
    path=database.DB_NAME
    conn=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5) if readonly else sqlite3.connect(path,timeout=15)
    conn.row_factory=sqlite3.Row
    return conn


def _exists(conn,table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is not None


def _schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_runtime(
            id INTEGER PRIMARY KEY CHECK(id=1), starting_balance TEXT NOT NULL,
            slippage_bps TEXT NOT NULL, enabled_at INTEGER NOT NULL,
            stopped INTEGER NOT NULL DEFAULT 0, last_tick INTEGER,
            last_error TEXT, market_mode TEXT NOT NULL DEFAULT 'STAND_DOWN',
            high_water TEXT, max_drawdown TEXT NOT NULL DEFAULT '0'
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_decisions(
            snapshot_id INTEGER PRIMARY KEY REFERENCES token_snapshots(id),
            token TEXT NOT NULL, pair TEXT, checked_at INTEGER NOT NULL,
            verdict TEXT NOT NULL CHECK(verdict IN ('BLOCKED','FILLED','SKIPPED')),
            blockers TEXT NOT NULL, quote_price TEXT, liquidity TEXT,
            received_at INTEGER, score TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_observations(
            pair TEXT PRIMARY KEY, token TEXT NOT NULL, price TEXT NOT NULL,
            liquidity TEXT NOT NULL, received_at INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_equity_samples(
            observed_at INTEGER PRIMARY KEY, equity TEXT, total_equity TEXT, reason TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_observed_days(
            day_key TEXT PRIMARY KEY, closed_at INTEGER NOT NULL,
            quality TEXT NOT NULL, realized_pnl TEXT NOT NULL,
            last_mark_at INTEGER
        )
    """)


def initialize(now=None):
    """Create one virtual account only. Do not adopt any old replay account."""
    now=int(time.time()) if now is None else now
    if database.DB_NAME!=paper.DB_NAME:
        raise RuntimeError("Paper and monitoring must share the configured ledger")
    paper.initialize()
    with closing(_connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        _schema(conn)
        if conn.execute("SELECT 1 FROM paper_runtime WHERE id=1").fetchone():
            paper._account(conn)
            return False
        if conn.execute("SELECT 1 FROM paper_accounts WHERE id=1").fetchone():
            raise RuntimeError("Existing paper ledger is not a strict runtime account; use a fresh database")
        prior_stop=False
        if _exists(conn,"boss_state"):
            v=conn.execute("SELECT veto,reason FROM boss_state WHERE id=1").fetchone()
            prior_stop=bool(v and v[0] and v[1]!="Default veto: live execution unavailable")
        conn.execute("""
            INSERT INTO paper_accounts(id,cash,stage,daily_start,fee_bps,trailing_pct,last_equity,killed)
            VALUES(1,?,1,?,?,NULL,?,?)
        """,(str(DEFAULT_BALANCE),str(DEFAULT_BALANCE),str(DEFAULT_FEE_BPS),str(DEFAULT_BALANCE),int(prior_stop)))
        conn.execute("""
            INSERT INTO paper_runtime(id,starting_balance,slippage_bps,enabled_at,stopped,high_water)
            VALUES(1,?,?,?,?,?)
        """,(str(DEFAULT_BALANCE),str(DEFAULT_SLIPPAGE_BPS),now,int(prior_stop),str(DEFAULT_BALANCE)))
        paper._event(conn,"PAPER_INITIALIZED","Strict simulation; virtual USD; no transfers",now,amount=DEFAULT_BALANCE)
        return True


def stop_in_transaction(conn,now,reason):
    """Called by local or authenticated Telegram kill within its transaction."""
    if not _exists(conn,"paper_runtime"):
        return False
    changed=conn.execute("UPDATE paper_runtime SET stopped=1 WHERE id=1 AND stopped=0").rowcount
    if _exists(conn,"paper_accounts"):
        conn.execute("UPDATE paper_accounts SET killed=1 WHERE id=1")
        if changed:
            paper._event(conn,"KILL",reason+"; exits await observations",now)
    return bool(changed)


def _decimal(value,*,positive=True):
    if isinstance(value,bool):
        raise ValueError("Boolean not a price")
    n=D(str(value))
    if not n.is_finite() or (n<=0 if positive else n<0) or n.adjusted()>30 or (n and n.adjusted()<-30):
        raise ValueError("Invalid numerical observation")
    return n


def parse_quotes(payload,expected,received_at):
    """Exact base mint, pair, network, DEX and allowed quote mint; no pool substitution."""
    if not isinstance(payload,list):
        return {}
    result={}
    ambiguous=set()
    for pair in payload:
        try:
            key=(pair["baseToken"]["address"],pair["pairAddress"])
            if key not in expected or pair["chainId"]!="solana" or pair["dexId"]!="pumpswap":
                continue
            if pair["quoteToken"]["address"] not in market_context.QUOTE_MINTS:
                continue
            if key in result:
                ambiguous.add(key)
                continue
            result[key]={"price":_decimal(pair["priceUsd"]),
                         "liquidity":_decimal(pair["liquidity"]["usd"]),
                         "received_at":received_at}
        except (KeyError,TypeError,ValueError,InvalidOperation):
            continue
    return {key:value for key,value in result.items() if key not in ambiguous}


def fetch_quotes(expected,fetch=scout.fetch_json,clock=time.time,monotonic=time.monotonic):
    expected={(token,pair) for token,pair in expected
              if is_pubkey(token) and is_pubkey(pair)}
    if not expected:
        return {},0
    mints=sorted({token for token,_ in expected})
    if len(mints)>30:
        raise ValueError("Paper quote batch exceeds 30 mints")
    started=monotonic()
    try:
        payload=fetch(scout.BASE_URL+"/tokens/v1/solana/"+",".join(mints))
        elapsed=max(0,monotonic()-started)
        return parse_quotes(payload,expected,int(clock())),elapsed
    except Exception:
        return {},max(0,monotonic()-started)


def _candidate_rows(conn,now):
    return conn.execute("""
        SELECT t.*,c.state,c.reason FROM token_snapshots t
        JOIN core_candidates c ON c.snapshot_id=t.id
        LEFT JOIN paper_decisions d ON d.snapshot_id=t.id
        WHERE d.snapshot_id IS NULL AND c.state!='NEW'
          AND t.id IN (SELECT MAX(id) FROM token_snapshots GROUP BY address)
          AND unixepoch(t.scanned_at) BETWEEN ? AND ?
        ORDER BY t.id DESC LIMIT ?
    """,(now-600,now,MAX_CANDIDATES_PER_TICK)).fetchall()


def _guard_evidence(conn,candidate,now):
    checks=dict.fromkeys(decision.GUARD_CHECKS)
    row=conn.execute("""SELECT id,passed,pair_address,unixepoch(checked_at) AS checked
                         FROM guard_results WHERE address=? ORDER BY id DESC LIMIT 1""",
                     (candidate["address"],)).fetchone()
    latest=conn.execute("SELECT MAX(id) FROM token_snapshots WHERE address=?",(candidate["address"],)).fetchone()[0]
    if latest!=candidate["id"] or not row or row["pair_address"]!=candidate["pair_address"]:
        return checks,None,False
    evidence=conn.execute("SELECT * FROM guard_evidence WHERE guard_result_id=?",(row["id"],)).fetchall()
    if (row["checked"] is None or not 0<=now-row["checked"]<=risk.GUARD_TTL_SECONDS
            or len(evidence)!=len(checks) or {r["check_name"] for r in evidence}!=set(checks)
            or any(r["snapshot_id"]!=latest or not 0<=now-r["started_at"]<=risk.GUARD_TTL_SECONDS for r in evidence)):
        return checks,None,False
    for r in evidence:
        checks[r["check_name"]]=True if r["outcome"]=="PASS" else False if r["outcome"]=="FAIL" else None
    age=max([now-row["checked"]]+[now-r["started_at"] for r in evidence])
    approved=(row["passed"]==1 and candidate["state"]=="REVIEW" and decision.evaluate_guard(checks)["passed"])
    return checks,age,approved


def _market_mode(conn,market,now):
    # Red days refer only to this virtual ledger; do not infer actual account PnL.
    if "sol_1h_change" not in market or not 0<=now-market.get("observed_at",-1)<=120:
        return "STAND_DOWN"
    try:
        change=D(str(market["sol_1h_change"]))
        if not change.is_finite() or change<-1:
            return "STAND_DOWN"
        expected=datetime.fromtimestamp(now,timezone.utc).date()-timedelta(days=1)
        initialized=datetime.fromtimestamp(conn.execute("SELECT enabled_at FROM paper_runtime WHERE id=1").fetchone()[0],timezone.utc).date()
        red=0
        while expected>=initialized and red<3:
            r=conn.execute("SELECT start_equity,end_equity FROM paper_days WHERE day_key=?",(expected.isoformat(),)).fetchone()
            if not r:
                return "STAND_DOWN"
            if D(r[1])>=D(r[0]):
                break
            red+=1
            expected-=timedelta(days=1)
        return decision.market_mode(change,red)
    except (InvalidOperation,TypeError,ValueError):
        return "STAND_DOWN"


def strict_policy(conn,candidate,now,mode):
    checks,age,approved=_guard_evidence(conn,candidate,now)
    guard=decision.evaluate_guard(checks)
    account=paper._account(conn)
    state=conn.execute("SELECT stopped FROM paper_runtime WHERE id=1").fetchone()
    # These agents expose observations, not certified scores or complete evidence.
    # Do not introduce a user-editable override or treat an unqualified cluster as qualified.
    questions=skeptic.objections({})
    components=dict.fromkeys(risk.WEIGHTS)
    qualified=None
    blockers=[]
    if not approved:
        blockers.append("GUARD has no current, matching, complete approval")
    blockers+=["GUARD failed: "+key for key in guard["failed"]]
    blockers+=["GUARD unknown: "+key for key in guard["unknown"]]
    blockers+=["WHALE qualification and independent 30-day wallet ranking unavailable",
               "PULSE/flow/depth/age score normalization not certified"]
    blockers+=["SKEPTIC: "+q for q in questions]
    if mode=="STAND_DOWN":
        blockers.append("Market or virtual daily-history stand-down")
    if account["killed"] or state["stopped"]:
        blockers.append("Paper kill active")
    if account["paused_until"]>now:
        blockers.append("Paper loss cooldown active")
    return dict(checks=checks,guard_age=age,components=components,qualified_cluster=qualified,
                objections=questions,mode=mode,boss_block=bool(state["stopped"]) or not approved,
                killed=bool(account["killed"]),paused=account["paused_until"]>now),blockers


def _roll_day(conn,marks,now):
    """Close observed days without backdating or inventing a midnight fill.

    A complete observation within 60 seconds on either side of UTC midnight
    establishes an approximate daily ledger. Gaps never count as green days.
    If an open portfolio cannot be valued across a gap, kill it conservatively.
    """
    a=paper._account(conn)
    day=paper._day(now)
    if a["day_key"] in (None,day):
        paper._clock(conn,now)
        return
    last=conn.execute("SELECT * FROM paper_equity_samples ORDER BY observed_at DESC LIMIT 1").fetchone()
    boundary=now-now%86400
    previous=paper._day(boundary-1)
    equity=paper._equity(conn,marks)
    good=(a["day_key"]==previous and last and last["equity"] is not None
          and boundary-60<=last["observed_at"]<boundary and now-boundary<=60 and equity is not None)
    quality="OBSERVED_NEAR_MIDNIGHT" if good else "GAP"
    conn.execute("INSERT INTO paper_observed_days VALUES(?,?,?,?,?)",
                 (a["day_key"],now,quality,a["realized_today"],last["observed_at"] if last else None))
    if good:
        realized=D(a["realized_today"])
        conn.execute("INSERT INTO paper_days VALUES(?,?,?,?,?,?,NULL)",
                     (a["day_key"],a["daily_start"],last["equity"],str(realized),now,str(max(D(0),realized)*risk.VAULT_SHARE)))
    # Apply old-day marked-loss limit before resetting the baseline.
    if equity is not None:
        paper._enforce_daily_limit(conn,marks,now)
    if not good and paper._open(conn):
        conn.execute("UPDATE paper_accounts SET killed=1 WHERE id=1")
        paper._event(conn,"DAILY_GAP_KILL","Midnight observation gap with open position(s)",now)
    paper._clock(conn,now,boundary=True)
    conn.execute("UPDATE paper_accounts SET day_key=?,daily_start=?,realized_today='0' WHERE id=1",
                 (day,str(equity) if equity is not None else a["daily_start"]))
    if good:
        paper._update_stage(conn,equity,now,allow_up=True)
    paper._event(conn,"DAY_CLOSE",quality,now)


def _record_equity(conn,marks,now):
    account=paper._account(conn)
    equity=paper._equity(conn,marks)
    if equity is None:
        conn.execute("INSERT OR REPLACE INTO paper_equity_samples VALUES(?,NULL,NULL,?)",(now,"Missing current mark(s)"))
        return
    total=equity+D(account["vault_reserved"])
    runtime=conn.execute("SELECT high_water,max_drawdown FROM paper_runtime WHERE id=1").fetchone()
    peak=max(D(runtime["high_water"]),total)
    dd=max(D(runtime["max_drawdown"]),(peak-total)/peak if peak>0 else D(0))
    conn.execute("UPDATE paper_runtime SET high_water=?,max_drawdown=? WHERE id=1",(str(peak),str(dd)))
    conn.execute("INSERT OR REPLACE INTO paper_equity_samples VALUES(?,?,?,NULL)",(now,str(equity),str(total)))


def tick(fetch=None,clock=time.time,monotonic=time.monotonic):
    """One bounded polling tick. Network outside transaction; decisions and fills atomic."""
    fetched=fetch or scout.fetch_json
    now=int(clock())
    initialize(now)
    with closing(_connect()) as conn:
        initial=_candidate_rows(conn,now)
        open_positions=paper._open(conn)
        expected={(r["address"],r["pair_address"]) for r in initial}
        expected.update((r["token"],r["pair_address"]) for r in open_positions)
    # Refresh market context independently of potentially slow GUARD cycles.
    market=market_context.observe(fetched)
    quotes_started=monotonic()
    quotes,elapsed=fetch_quotes(expected,fetched,clock,monotonic)
    now=int(clock())
    with closing(_connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        state=conn.execute("SELECT * FROM paper_runtime WHERE id=1").fetchone()
        if state["last_tick"] is not None and now<state["last_tick"]:
            raise ValueError("Paper runtime clock moved backwards")
        slip=D(state["slippage_bps"])/10000
        valid={key:q for key,q in quotes.items() if 0<=now-q["received_at"]<=MAX_QUOTE_AGE}
        for (token,pair),q in valid.items():
            conn.execute("INSERT OR REPLACE INTO paper_observations VALUES(?,?,?,?,?)",
                         (pair,token,str(q["price"]),str(q["liquidity"]),q["received_at"]))
        marks={}
        for pos in paper._open(conn):
            q=valid.get((pos["token"],pos["pair_address"]))
            if q is not None:
                marks[pos["token"]]=q["price"]*(1-slip)
        _roll_day(conn,marks,now)
        mode=_market_mode(conn,market,now)
        if state["stopped"]:
            conn.execute("UPDATE paper_accounts SET killed=1 WHERE id=1")
        paper._enforce_daily_limit(conn,marks,now)
        paper._apply_marks(conn,marks,now,mode)
        if paper._enforce_daily_limit(conn,marks,now):
            paper._apply_marks(conn,marks,now,"STAND_DOWN")
        fills=blocked=0
        initial_ids={r["id"] for r in initial}
        for candidate in _candidate_rows(conn,now):
            if candidate["id"] not in initial_ids:
                continue
            # Do not use a quote from any other pool, even with the same mint.
            q=valid.get((candidate["address"],candidate["pair_address"]))
            policy,reasons=strict_policy(conn,candidate,now,mode)
            verdict=decision.evaluate_entry(**policy)
            # Slippage is an adverse fixed research assumption; API latency
            # cannot be passed off as an actual DEX execution confirmation.
            elapsed_to_decision=max(elapsed,monotonic()-quotes_started)
            if q is None:
                reasons.append("No current exact-pair price/liquidity observation")
            if elapsed_to_decision>risk.ORDER_TIMEOUT_SECONDS:
                reasons.append("Observation-to-decision window exceeded 3s")
            if paper._equity(conn,marks) is None:
                reasons.append("An open virtual position has no current valuation")
            outcome="BLOCKED"
            if not reasons and verdict.allowed and q is not None:
                filled=paper.enter_in_transaction(conn,candidate["address"],
                    reference_price=q["price"],fill_price=q["price"]*(1+slip),
                    delay_seconds=elapsed_to_decision,liquidity=q["liquidity"],
                    marks=marks,now=now,policy=policy,pair_address=candidate["pair_address"],
                    exit_mark=q["price"]*(1-slip))
                outcome="FILLED" if filled else "SKIPPED"
                if filled:
                    marks[candidate["address"]]=q["price"]*(1-slip)
                    fills+=1
                else:
                    reasons.append(conn.execute("SELECT reason FROM paper_events ORDER BY id DESC LIMIT 1").fetchone()[0])
            elif not reasons:
                reasons.append(verdict.reason)
            if outcome!="FILLED":
                blocked+=1
            conn.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (candidate["id"],candidate["address"],candidate["pair_address"],now,outcome,
                          json.dumps(reasons),str(q["price"]) if q else None,str(q["liquidity"]) if q else None,
                          q["received_at"] if q else None,str(verdict.score) if verdict.score is not None else None))
        # The daily reserve, marked equity and decision ledger commit together.
        paper.reserve_in_transaction(conn,now,marks)
        _record_equity(conn,marks,now)
        conn.execute("UPDATE paper_runtime SET last_tick=?,last_error=NULL,market_mode=? WHERE id=1",(now,mode))
    return {"mode":MODE,"fills":fills,"blocked":blocked,"quotes":len(valid),"live_trading":False}


def report(conn=None,now=None):
    """Read-only summary. Never reconstruct missing marks or initialize an account."""
    now=int(time.time()) if now is None else now
    if conn is None:
        if not database.DB_NAME.is_file():
            return {"mode":MODE,"status":"NOT_ENABLED","live_trading":False}
        with closing(_connect(True)) as read:
            return report(read,now)
    previous_factory=conn.row_factory
    conn.row_factory=sqlite3.Row
    try:
        if not _exists(conn,"paper_runtime"):
            return {"mode":MODE,"status":"NOT_ENABLED","live_trading":False}
        state=conn.execute("SELECT * FROM paper_runtime WHERE id=1").fetchone()
        if state is None:
            return {"mode":MODE,"status":"NOT_ENABLED","live_trading":False}
        a=paper._account(conn)
        positions=conn.execute("SELECT * FROM paper_positions").fetchall()
        closed=[p for p in positions if D(p["remaining_qty"])==0]
        wins=sum(D(p["realized"])>0 for p in closed)
        open_positions=[{"mint":p["token"],"pair":p["pair_address"],"quantity":p["remaining_qty"],
                         "entry":p["entry"],"stop":p["stop"],"realized":p["realized"]} for p in positions if D(p["remaining_qty"])>0]
        latest=conn.execute("SELECT * FROM paper_equity_samples ORDER BY observed_at DESC LIMIT 1").fetchone()
        fresh=bool(latest and latest["total_equity"] is not None and not state["last_error"]
                   and 0<=now-latest["observed_at"]<=MAX_QUOTE_AGE)
        total=D(latest["total_equity"]) if fresh else None
        start=D(state["starting_balance"])
        mode=("STOPPED" if state["stopped"] or a["killed"] else "DEGRADED" if state["last_error"]
              else "ACTIVE" if state["last_tick"] is not None and 0<=now-state["last_tick"]<=MAX_QUOTE_AGE else "OFFLINE")
        counts=dict(conn.execute("SELECT verdict,COUNT(*) FROM paper_decisions GROUP BY verdict"))
        blockers={}
        for r in conn.execute("SELECT blockers FROM paper_decisions WHERE checked_at>=? ORDER BY checked_at DESC LIMIT 500",(now-86400,)):
            for reason in json.loads(r[0]):
                blockers[reason]=blockers.get(reason,0)+1
        events=[dict(r) for r in conn.execute("SELECT * FROM paper_events WHERE event IN ('PAPER_FILL','PAPER_EXIT','STAGE_CHANGE','KILL','DAILY_KILL','DAILY_GAP_KILL','VAULT_RESERVE') ORDER BY id DESC LIMIT 25")]
        fees=sum((D(r[0]) for r in conn.execute("SELECT fee FROM paper_events WHERE fee IS NOT NULL")),D(0))
        realized=sum((D(p["realized"]) for p in positions),D(0))
        gaps=conn.execute("SELECT COUNT(*) FROM paper_observed_days WHERE quality='GAP'").fetchone()[0]
        return {"mode":MODE,"status":mode,"live_trading":False,"starting_balance":str(start),
                "cash":a["cash"],"virtual_reserve":a["vault_reserved"],"market_mode":state["market_mode"],
                "last_tick":state["last_tick"],"last_error":state["last_error"],"stage":a["stage"],
                "open_positions":open_positions,"completed_positions":len(closed),"wins":wins,
                "win_rate":str(D(wins)/len(closed)) if closed else None,
                "marked_total_equity":str(total) if total is not None else None,
                "net_simulated_pnl":str(total-start) if total is not None else None,
                "realized_simulated_pnl":str(realized),"modeled_fees":str(fees),
                "max_observed_drawdown":state["max_drawdown"],"daily_gaps":gaps,
                "decisions":counts,"recent_blockers":dict(sorted(blockers.items(),key=lambda x:-x[1])[:10]),
                "recent_events":events,"fee_bps":a["fee_bps"],"slippage_bps":state["slippage_bps"],
                "trailing_pct":a["trailing_pct"],"quote_source":QUOTE_SOURCE,
                "qualification_complete":False}
    finally:
        conn.row_factory=previous_factory


def start(shutdown):
    initialize()
    def worker():
        while not shutdown.is_set():
            try:
                tick()
            except Exception as exc:
                print("[PAPER] Tick failed:",type(exc).__name__)
                try:
                    with closing(_connect()) as conn,conn:
                        conn.execute("UPDATE paper_runtime SET last_error=? WHERE id=1",(type(exc).__name__,))
                except sqlite3.Error:
                    pass
            shutdown.wait(INTERVAL)
    thread=threading.Thread(target=worker,name="strict-paper",daemon=True)
    thread.start()
    return thread
