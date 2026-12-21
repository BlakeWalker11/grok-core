"""Paper ledger and simulation engine; no RPC, wallet, keys, orders or transfers.

The caller supplies hypothetical quotes, explicitly simulated policy evidence,
and timestamps. This is a reproducible test harness, not a live trading adapter.
"""
import sqlite3
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
from datetime import datetime, timezone, timedelta
import risk
import stages
from decision import evaluate_entry

from configuration import db_path

DB_NAME = db_path()

def connect():
    conn=sqlite3.connect(DB_NAME,timeout=15)
    conn.row_factory=sqlite3.Row
    return conn

def initialize():
    with closing(connect()) as conn,conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS paper_accounts(
            id INTEGER PRIMARY KEY CHECK(id=1), cash TEXT NOT NULL, stage INTEGER NOT NULL,
            killed INTEGER NOT NULL DEFAULT 0, paused_until INTEGER NOT NULL DEFAULT 0,
            daily_start TEXT NOT NULL, realized_today TEXT NOT NULL DEFAULT '0',
            loss_streak INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS paper_positions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL,
            entry TEXT NOT NULL, original_qty TEXT NOT NULL, remaining_qty TEXT NOT NULL,
            stop TEXT NOT NULL, tier INTEGER NOT NULL DEFAULT 0, high TEXT NOT NULL,
            realized TEXT NOT NULL DEFAULT '0', opened_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS paper_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL,
            token TEXT, amount TEXT, price TEXT, reason TEXT NOT NULL, at INTEGER NOT NULL
        );
        """)
        changes = {
            "paper_accounts": {
                "day_key": "TEXT", "clock_at": "INTEGER",
                "fee_bps": "TEXT NOT NULL DEFAULT '0'",
                "trailing_pct": "TEXT",
                "vault_reserved": "TEXT NOT NULL DEFAULT '0'",
                "last_equity": "TEXT",
            },
            "paper_positions": {"cost_per_unit": "TEXT", "pair_address":"TEXT"},
            "paper_events": {"position_id":"INTEGER", "quantity":"TEXT", "fee":"TEXT", "realized_pnl":"TEXT"},
        }
        for table, cols in changes.items():
            present={r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            for name, declaration in cols.items():
                if name not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS paper_days(
                day_key TEXT PRIMARY KEY, start_equity TEXT NOT NULL,
                end_equity TEXT NOT NULL, realized_pnl TEXT NOT NULL,
                ended_at INTEGER NOT NULL, vault_due TEXT NOT NULL,
                vault_reserved_at INTEGER
            )
        """)

def _event(conn,event,reason,now,token=None,amount=None,price=None,*,position_id=None,quantity=None,fee=None,realized_pnl=None):
    conn.execute("""INSERT INTO paper_events(event,token,amount,price,reason,at,position_id,quantity,fee,realized_pnl)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                 (event,token,None if amount is None else str(amount),
                  None if price is None else str(price),reason,now,position_id,
                  None if quantity is None else str(quantity),
                  None if fee is None else str(fee),None if realized_pnl is None else str(realized_pnl)))

def seed(balance, fee_bps=0, trailing_pct=None):
    balance=D(str(balance))
    fee=D(str(fee_bps))
    trail=None if trailing_pct is None else D(str(trailing_pct))
    if not fee.is_finite() or not 0<=fee<10000:
        raise ValueError("Invalid hypothetical fee basis points")
    if trail is not None and (not trail.is_finite() or not 0<trail<1):
        raise ValueError("Invalid hypothetical trailing distance")
    if not balance.is_finite() or balance<100:
        raise ValueError("Paper starting balance must be at least 100 simulated dollars")
    initialize()
    with closing(connect()) as conn,conn:
        return conn.execute("""
            INSERT INTO paper_accounts(id,cash,stage,daily_start,fee_bps,trailing_pct,last_equity) VALUES(1,?,?,?,?,?,?)
            ON CONFLICT(id) DO NOTHING
        """,(str(balance),1,str(balance),str(fee),None if trail is None else str(trail),str(balance))).rowcount==1

def _account(conn):
    a=conn.execute("SELECT * FROM paper_accounts WHERE id=1").fetchone()
    if a is None:
        raise RuntimeError("Paper account not initialized")
    return a

def _number(value):
    n=D(str(value))
    if not n.is_finite() or n<=0:
        raise ValueError("Expected positive finite quote")
    return n

def _open(conn):
    return [r for r in conn.execute("SELECT * FROM paper_positions")
            if D(r["remaining_qty"])>0]

def _equity(conn,marks):
    a=_account(conn)
    amount=D(a["cash"])
    for pos in _open(conn):
        if pos["token"] not in marks:
            return None
        amount+=D(pos["remaining_qty"])*_number(marks[pos["token"]])*(1-_fee_rate(a))
    return amount

def _day(now):
    if type(now) is not int or now<0:
        raise ValueError("Expected integer UTC timestamp")
    return datetime.fromtimestamp(now,timezone.utc).date().isoformat()

def _clock(conn,now,*,boundary=False):
    a=_account(conn)
    day=_day(now)
    if a["clock_at"] is not None and now<a["clock_at"]:
        raise ValueError("Paper timestamps cannot go backwards")
    current=a["day_key"]
    if current is not None and day!=current and not boundary:
        raise ValueError("Close the previous UTC paper day before processing the next day")
    conn.execute("UPDATE paper_accounts SET day_key=COALESCE(day_key,?),clock_at=? WHERE id=1",(day,now))

def _fee_rate(a):
    return D(a["fee_bps"])/10000

def _update_stage(conn,equity,now,allow_up=False):
    a=_account(conn)
    current=a["stage"]
    green=0
    if allow_up and current in stages.STAGES and current+1 in stages.STAGES:
        rows=conn.execute("SELECT * FROM paper_days ORDER BY day_key DESC LIMIT 3").fetchall()
        expected=datetime.fromtimestamp(now,timezone.utc).date()-timedelta(days=1)
        for r in rows:
            if (r["day_key"]!=expected.isoformat() or D(r["end_equity"])<=D(r["start_equity"])
                    or D(r["end_equity"])<stages.STAGES[current+1].minimum_equity):
                break
            green+=1
            expected-=timedelta(days=1)
    stage=stages.update_stage(current,equity,green)
    if stage!=current:
        conn.execute("UPDATE paper_accounts SET stage=? WHERE id=1",(stage,))
        _event(conn,"STAGE_CHANGE",f"Stage {current} -> {stage}",now,amount=equity)
    return stage

def _enforce_daily_limit(conn,marks,now):
    equity=_equity(conn,marks)
    if equity is None:
        return False
    a=_account(conn)
    conn.execute("UPDATE paper_accounts SET last_equity=? WHERE id=1",(str(equity),))
    _update_stage(conn,equity,now)
    if equity<=D(a["daily_start"])*(1-risk.DAILY_LOSS_LIMIT):
        if not a["killed"]:
            _event(conn,"DAILY_KILL","Marked daily loss limit breached",now,amount=equity)
        conn.execute("UPDATE paper_accounts SET killed=1 WHERE id=1")
        return True
    return bool(a["killed"])

def enter(token,*,reference_price,fill_price,delay_seconds,liquidity,marks,now,policy):
    """Offline fixture entry. Runtime uses the same ledger inside its transaction."""
    initialize()
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        return enter_in_transaction(conn,token,reference_price=reference_price,fill_price=fill_price,
            delay_seconds=delay_seconds,liquidity=liquidity,marks=marks,now=now,policy=policy)

def enter_in_transaction(conn,token,*,reference_price,fill_price,delay_seconds,liquidity,
                         marks,now,policy,pair_address=None,exit_mark=None):
    """Shared simulation engine; caller holds an immediate SQLite transaction."""
    reference,fill=_number(reference_price),_number(fill_price)
    _clock(conn,now)
    a=_account(conn)
    if _enforce_daily_limit(conn,marks,now):
        _apply_marks(conn,marks,now,"STAND_DOWN")
    a=_account(conn)
    actual=dict(policy)
    actual["killed"]=bool(a["killed"]) or bool(actual.get("killed"))
    actual["paused"]=a["paused_until"]>now or bool(actual.get("paused"))
    verdict=evaluate_entry(**actual)
    reason=None
    equity=_equity(conn,marks)
    if not verdict.allowed:
        reason=verdict.reason
    elif equity is None:
        reason="Unknown mark for open position"
    elif not 0<=delay_seconds<=risk.ORDER_TIMEOUT_SECONDS:
        reason="Simulated fill timed out"
    elif abs(fill-reference)/reference>risk.MAX_SLIPPAGE:
        reason="Simulated slippage exceeded"
    elif any(p["token"]==token for p in _open(conn)):
        reason="Existing position; no adding"
    else:
        stage=_update_stage(conn,equity,now)
        size=stages.max_position(stage,equity,D(a["cash"]),liquidity,len(_open(conn)),policy["mode"])
        if size<=0:
            reason="Stage or capacity limit"
    if reason:
        _event(conn,"SKIP",reason,now,token)
        return False
    fee_rate=_fee_rate(a)
    notional=size/(1+fee_rate)
    qty=notional/fill
    cost_per_unit=size/qty
    stop=fill*(1-risk.STOP_LOSS)
    position=conn.execute("""
        INSERT INTO paper_positions(token,entry,original_qty,remaining_qty,stop,high,opened_at,cost_per_unit,pair_address)
        VALUES(?,?,?,?,?,?,?,?,?)
    """,(token,str(fill),str(qty),str(qty),str(stop),str(fill),now,str(cost_per_unit),pair_address))
    conn.execute("UPDATE paper_accounts SET cash=? WHERE id=1",(str(D(a["cash"])-size),))
    _event(conn,"PAPER_FILL",verdict.reason,now,token,size,fill,position_id=position.lastrowid,
           quantity=qty,fee=size-notional)
    current_marks={**marks,token:fill if exit_mark is None else _number(exit_mark)}
    if _enforce_daily_limit(conn,current_marks,now):
        _apply_marks(conn,current_marks,now,"STAND_DOWN")
    return True

def _sell(conn,pos,qty,price,now,reason):
    a=_account(conn)
    qty=min(qty,D(pos["remaining_qty"]))
    if qty<=0:
        return
    proceeds=qty*price*(1-_fee_rate(a))
    basis=D(pos["cost_per_unit"] or pos["entry"])
    pnl=proceeds-qty*basis
    remaining=D(pos["remaining_qty"])-qty
    realized=D(pos["realized"])+pnl
    conn.execute("UPDATE paper_positions SET remaining_qty=?,realized=? WHERE id=?",
                 (str(remaining),str(realized),pos["id"]))
    loss_streak=a["loss_streak"]
    pause=a["paused_until"]
    if remaining==0:
        loss_streak=loss_streak+1 if realized<0 else 0
        if loss_streak>=risk.LOSS_STREAK_LIMIT:
            pause=max(pause,now+risk.PAUSE_SECONDS)
    daily=D(a["realized_today"])+pnl
    killed=bool(a["killed"]) or daily<=-D(a["daily_start"])*risk.DAILY_LOSS_LIMIT
    conn.execute("""
        UPDATE paper_accounts SET cash=?,realized_today=?,loss_streak=?,paused_until=?,killed=? WHERE id=1
    """,(str(D(a["cash"])+proceeds),str(daily),loss_streak,pause,int(killed)))
    _event(conn,"PAPER_EXIT",reason,now,pos["token"],proceeds,price,
           position_id=pos["id"],quantity=qty,fee=qty*price-proceeds,realized_pnl=pnl)
    if remaining==0 and realized<0:
        _event(conn,"PAPER_LOSS","Closed simulated position",now,pos["token"],-realized)


def _apply_marks(conn,marks,now,mode):
    for pos in _open(conn):
        if pos["token"] not in marks:
            continue
        price=_number(marks[pos["token"]])
        entry=D(pos["entry"])
        stop=D(pos["stop"])
        high=max(D(pos["high"]),price)
        a=_account(conn)
        if mode=="STAND_DOWN":
            stop=max(stop,entry*(1-risk.TIGHT_STOP))
        if a["killed"] or price<=stop:
            _sell(conn,pos,D(pos["remaining_qty"]),price,now,"Kill or stop at observed quote")
            continue
        tier=pos["tier"]
        while tier<len(risk.TAKE_PROFIT_TIERS) and price>=entry*(1+risk.TAKE_PROFIT_TIERS[tier]):
            qty=D(pos["remaining_qty"]) if tier==2 else D(pos["original_qty"])/3
            _sell(conn,pos,qty,price,now,f"Take profit tier {tier+1}")
            tier+=1
            pos=conn.execute("SELECT * FROM paper_positions WHERE id=?",(pos["id"],)).fetchone()
        if tier>=1:
            stop=max(stop,entry)
            # Optional distance explicitly supplied by a simulation scenario.
            if a["trailing_pct"] is not None:
                stop=max(stop,high*(1-D(a["trailing_pct"])))
        conn.execute("UPDATE paper_positions SET tier=?,stop=?,high=? WHERE id=?",
                     (tier,str(stop),str(high),pos["id"]))

def mark_all(marks,now,mode="ARMED"):
    """Apply one explicit quote snapshot. Never manufacture missing exit prices."""
    if mode not in ("ARMED","CAREFUL","STAND_DOWN"):
        raise ValueError("Unknown market mode")
    initialize()
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        _clock(conn,now)
        _enforce_daily_limit(conn,marks,now)
        _apply_marks(conn,marks,now,mode)
        if _enforce_daily_limit(conn,marks,now):
            _apply_marks(conn,marks,now,"STAND_DOWN")
        unknown=[p["token"] for p in _open(conn) if p["token"] not in marks]
        if _account(conn)["killed"]:
            for token in unknown:
                _event(conn,"UNPRICED","No simulated exit quote",now,token)
        return unknown

def mark(token,price,now,mode="ARMED"):
    """Replay a single quote. Account-wide equity needs a complete mark snapshot."""
    return mark_all({token:price},now,mode)

def close_day(marks,now,mode="ARMED"):
    """Close exactly at UTC midnight using explicitly supplied boundary marks.
    Consecutive-day continuity and all open-position marks are required.
    """
    if mode not in ("ARMED","CAREFUL","STAND_DOWN"):
        raise ValueError("Invalid market mode")
    if type(now) is not int or now<=0 or now%86400:
        raise ValueError("Day close requires an exact UTC midnight timestamp")
    initialize()
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        a=_account(conn)
        previous=_day(now-1)
        if conn.execute("SELECT 1 FROM paper_days WHERE day_key=?",(previous,)).fetchone():
            return False
        if a["day_key"]!=previous:
            raise ValueError("Missing preceding paper day; cannot invent daily history")
        _clock(conn,now,boundary=True)
        equity=_equity(conn,marks)
        if equity is None:
            raise ValueError("Missing day-close quote")
        _enforce_daily_limit(conn,marks,now)
        _apply_marks(conn,marks,now,mode)
        equity=_equity(conn,marks)
        a=_account(conn)
        if _enforce_daily_limit(conn,marks,now):
            _apply_marks(conn,marks,now,"STAND_DOWN")
            equity=_equity(conn,marks)
            a=_account(conn)
        realized=D(a["realized_today"])
        # Equity change includes open marks; reserve is only from closed, realized profit.
        # Allocation is simulated, not a transfer.
        vault_due=max(D(0),realized)*risk.VAULT_SHARE
        conn.execute("INSERT INTO paper_days VALUES(?,?,?,?,?,?,NULL)",
                     (previous,a["daily_start"],str(equity),str(realized),now,str(vault_due)))
        conn.execute("UPDATE paper_accounts SET day_key=?,daily_start=?,realized_today='0',last_equity=? WHERE id=1",
                     (_day(now),str(equity),str(equity)))
        _update_stage(conn,equity,now,allow_up=True)
        _event(conn,"DAY_CLOSE",previous,now,amount=realized)
        return True

def reserve_vault(now,marks):
    """Reserve simulated prior-day profit, never transfer funds."""
    initialize()
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        return reserve_in_transaction(conn,now,marks)

def reserve_in_transaction(conn,now,marks):
    """Apply scheduled virtual allocation within the caller's transaction."""
    _clock(conn,now)
    if now%86400<7*3600:
        return D(0)
    due=conn.execute("SELECT * FROM paper_days WHERE vault_reserved_at IS NULL AND ended_at<=? ORDER BY day_key",(now-7*3600,)).fetchall()
    reserved=D(0)
    for r in due:
        a=_account(conn)
        amount=D(r["vault_due"])
        if (D(a["cash"])<amount or (amount>0 and D(a["daily_start"])<=amount)
                or _equity(conn,marks) is None):
            break
        conn.execute("UPDATE paper_accounts SET cash=?,vault_reserved=?,daily_start=?,last_equity=? WHERE id=1",
                     (str(D(a["cash"])-amount),str(D(a["vault_reserved"])+amount),
                      str(D(a["daily_start"])-amount),str(_equity(conn,marks)-amount)))
        conn.execute("UPDATE paper_days SET vault_reserved_at=? WHERE day_key=?",(now,r["day_key"]))
        _event(conn,"VAULT_RESERVE","Simulated allocation only: "+r["day_key"],now,amount=amount)
        reserved+=amount
    _enforce_daily_limit(conn,marks,now)
    if _account(conn)["killed"]:
        _apply_marks(conn,marks,now,"STAND_DOWN")
    return reserved

def report(marks=None):
    """Read-only account report. Equity is unknown if supplied marks are incomplete."""
    initialize()
    with closing(connect()) as conn:
        a=dict(_account(conn))
        positions=[dict(p) for p in _open(conn)]
        days=[dict(r) for r in conn.execute("SELECT * FROM paper_days ORDER BY day_key")]
        events=[dict(r) for r in conn.execute("SELECT * FROM paper_events ORDER BY id")]
        equity=_equity(conn,marks or {})
        return {"mode":"HYPOTHETICAL_PAPER_ONLY","account":a,"open_positions":positions,
                "days":days,"events":events,"marked_equity":None if equity is None else str(equity),
                "live_trading":False}

def kill(marks,now,reason="Operator kill"):
    """Persistent simulated kill; positions without a quote stay open and flagged."""
    initialize()
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        _clock(conn,now)
        _account(conn)
        conn.execute("UPDATE paper_accounts SET killed=1 WHERE id=1")
        _event(conn,"KILL",reason,now)
        unknown=[]
        for pos in _open(conn):
            if pos["token"] not in marks:
                unknown.append(pos["token"])
                _event(conn,"UNPRICED","Cannot simulate market exit without a quote",now,pos["token"])
                continue
            _sell(conn,pos,D(pos["remaining_qty"]),_number(marks[pos["token"]]),now,"Simulated liquidation")
        return unknown
