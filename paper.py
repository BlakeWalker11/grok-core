"""Offline paper simulator; no RPC, wallet, keys, orders or transfers.

The caller supplies hypothetical quotes, explicitly simulated policy evidence,
and timestamps. This is a reproducible test harness, not a live trading adapter.
"""
import sqlite3
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
import risk
import stages
from decision import evaluate_entry

DB_NAME=Path(__file__).with_name("core.sqlite")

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

def _event(conn,event,reason,now,token=None,amount=None,price=None):
    conn.execute("INSERT INTO paper_events(event,token,amount,price,reason,at) VALUES(?,?,?,?,?,?)",
                 (event,token,None if amount is None else str(amount),
                  None if price is None else str(price),reason,now))

def seed(balance):
    balance=D(str(balance))
    if not balance.is_finite() or balance<100:
        raise ValueError("Paper starting balance must be at least 100 simulated dollars")
    initialize()
    with closing(connect()) as conn,conn:
        return conn.execute("""
            INSERT INTO paper_accounts(id,cash,stage,daily_start) VALUES(1,?,?,?)
            ON CONFLICT(id) DO NOTHING
        """,(str(balance),1,str(balance))).rowcount==1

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
        amount+=D(pos["remaining_qty"])*_number(marks[pos["token"]])
    return amount

def enter(token,*,reference_price,fill_price,delay_seconds,liquidity,marks,now,policy):
    """Only accepts a simulation; entry and stop are committed atomically."""
    initialize()
    reference,fill=_number(reference_price),_number(fill_price)
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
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
        elif equity<=D(a["daily_start"])*(1-risk.DAILY_LOSS_LIMIT):
            conn.execute("UPDATE paper_accounts SET killed=1 WHERE id=1")
            reason="Daily loss limit"
        elif not 0<=delay_seconds<=risk.ORDER_TIMEOUT_SECONDS:
            reason="Simulated fill timed out"
        elif abs(fill-reference)/reference>risk.MAX_SLIPPAGE:
            reason="Simulated slippage exceeded"
        elif any(p["token"]==token for p in _open(conn)):
            reason="Existing position; no adding"
        else:
            stage=stages.update_stage(a["stage"],equity,0)
            conn.execute("UPDATE paper_accounts SET stage=? WHERE id=1",(stage,))
            size=stages.max_position(stage,equity,D(a["cash"]),liquidity,len(_open(conn)),policy["mode"])
            if size<=0:
                reason="Stage or capacity limit"
        if reason:
            _event(conn,"SKIP",reason,now,token)
            return False
        qty=size/fill
        stop=fill*(1-risk.STOP_LOSS)
        conn.execute("""
            INSERT INTO paper_positions(token,entry,original_qty,remaining_qty,stop,high,opened_at)
            VALUES(?,?,?,?,?,?,?)
        """,(token,str(fill),str(qty),str(qty),str(stop),str(fill),now))
        conn.execute("UPDATE paper_accounts SET cash=? WHERE id=1",(str(D(a["cash"])-size),))
        _event(conn,"PAPER_FILL",verdict.reason,now,token,size,fill)
        return True

def _sell(conn,pos,qty,price,now,reason):
    a=_account(conn)
    qty=min(qty,D(pos["remaining_qty"]))
    if qty<=0:
        return
    proceeds=qty*price
    pnl=qty*(price-D(pos["entry"]))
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
    _event(conn,"PAPER_EXIT",reason,now,pos["token"],proceeds,price)

def mark(token,price,now,mode="ARMED"):
    """Replay a quote. Gaps execute at observed quote, not an imaginary stop price."""
    price=_number(price)
    initialize()
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        for pos in _open(conn):
            if pos["token"]!=token:
                continue
            entry=D(pos["entry"])
            stop=D(pos["stop"])
            high=max(D(pos["high"]),price)
            if mode=="STAND_DOWN":
                stop=max(stop,entry*(1-risk.TIGHT_STOP))
            if _account(conn)["killed"] or price<=stop:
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
                # The blueprint does not define a trailing distance. Do not invent one.
            conn.execute("UPDATE paper_positions SET tier=?,stop=?,high=? WHERE id=?",
                         (tier,str(stop),str(high),pos["id"]))

def kill(marks,now,reason="Operator kill"):
    """Persistent simulated kill; positions without a quote stay open and flagged."""
    initialize()
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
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
