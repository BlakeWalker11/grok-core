"""Read-only SOL market observation; not an execution quote.

DEX Screener token-pair endpoint: https://docs.dexscreener.com/api/reference
"""
from decimal import Decimal, InvalidOperation
from contextlib import closing
import sqlite3
import time
import database

SOL="So11111111111111111111111111111111111111112"
USDC="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
QUOTE_MINTS={SOL,USDC}
URL="https://api.dexscreener.com/tokens/v1/solana/"+SOL


def parse(pairs):
    matches=[]
    for pair in pairs if isinstance(pairs,list) else []:
        try:
            if (pair["chainId"]!="solana" or pair["baseToken"]["address"]!=SOL
                    or pair["quoteToken"]["address"]!=USDC or not pair["pairAddress"]):
                continue
            depth=Decimal(str(pair["liquidity"]["usd"]))
            price=Decimal(str(pair["priceUsd"]))
            change=Decimal(str(pair["priceChange"]["h1"]))/100
            if all(x.is_finite() for x in (price,depth,change)) and price>0 and depth>0 and change>=-1:
                matches.append((depth,price,change,pair["pairAddress"]))
        except (InvalidOperation,KeyError,TypeError,ValueError):
            continue
    if not matches:
        return None
    depth,price,change,addr=max(matches,key=lambda x:x[0])
    return {"pair":addr,"price_usd":str(price),"liquidity_usd":str(depth),"sol_1h_change":str(change)}


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS market_observations(
            observed_at INTEGER PRIMARY KEY,pair TEXT,price_usd TEXT,
            liquidity_usd TEXT,sol_1h_change TEXT,status TEXT NOT NULL
        )
    """)


def observe(fetch=None):
    if fetch is None:
        from scout import fetch_json
        fetch=fetch_json
    try:
        value=parse(fetch(URL))
    except Exception:
        value=None
    with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
        initialize(conn)
        val=value or {}
        conn.execute("INSERT OR REPLACE INTO market_observations VALUES(?,?,?,?,?,?)",
                     (int(time.time()),val.get("pair"),val.get("price_usd"),val.get("liquidity_usd"),
                      val.get("sol_1h_change"),"OBSERVED" if value else "UNKNOWN"))
    return status()


def status(now=None):
    now=int(time.time()) if now is None else now
    with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
        initialize(conn)
        conn.row_factory=sqlite3.Row
        row=conn.execute("SELECT * FROM market_observations ORDER BY observed_at DESC LIMIT 1").fetchone()
    if not row or row["status"]!="OBSERVED" or not 0<=now-row["observed_at"]<=120:
        return {"status":"UNKNOWN","mode":"STAND_DOWN","reason":"SOL market evidence absent or stale"}
    # SOL alone is insufficient: account red-day evidence is also required.
    return {**dict(row),"mode":"STAND_DOWN","reason":"No verified trading-account red-day evidence"}
