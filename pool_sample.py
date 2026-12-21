"""Bounded read-only PumpSwap creation sampling, not a complete pool stream.

Instruction discriminator/account order checked against the public Pump AMM IDL:
https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump_amm.json
"""
from contextlib import closing
import sqlite3
import time
import database
import whale
from solana_codec import b58decode,is_pubkey

PROGRAM="pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
DISCRIMINATOR=bytes((233,146,209,142,207,104,64,188))


def extract_pool_creations(tx):
    if not isinstance(tx,dict) or not isinstance(tx.get("meta"),dict) or "err" not in tx["meta"] or tx["meta"]["err"] is not None:
        return []
    message=(tx.get("transaction") or {}).get("message") or {}
    groups=tx["meta"].get("innerInstructions") or []
    inst=(message.get("instructions") or [])+[i for g in groups for i in g.get("instructions",[])]
    found={}
    for i in inst:
        if not isinstance(i,dict) or i.get("programId")!=PROGRAM:
            continue
        try:
            if not isinstance(i.get("data"),str) or not 1<=len(i["data"])<=512:
                continue
            data=b58decode(i["data"])
            accounts=i["accounts"]
        except (ValueError,TypeError,KeyError):
            continue
        if len(data)<26 or data[:8]!=DISCRIMINATOR or not isinstance(accounts,list) or len(accounts)<12:
            continue
        pool,creator,base,quote=accounts[0],accounts[2],accounts[3],accounts[4]
        if not all(is_pubkey(a) for a in (pool,creator,base,quote)) or base==quote:
            continue
        found[pool]={"pool":pool,"creator":creator,"base":base,"quote":quote}
    return list(found.values())


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pool_creation_observations(
            pool TEXT PRIMARY KEY,creator TEXT NOT NULL,base_mint TEXT NOT NULL,quote_mint TEXT NOT NULL,
            signature TEXT NOT NULL,slot INTEGER NOT NULL,block_time INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pool_sample_signatures(
            signature TEXT PRIMARY KEY,checked_at INTEGER NOT NULL
        )
    """)


def scan(limit=10, now=None):
    if type(limit) is not int or not 1<=limit<=20:
        raise ValueError("Pool sample limit must be 1 to 20")
    now=int(time.time()) if now is None else now
    with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
        initialize(conn)
        conn.execute("DELETE FROM pool_sample_signatures WHERE checked_at<?",(now-86400,))
    signatures=whale.fetch_wallet_signatures(PROGRAM,limit=limit)
    if not isinstance(signatures,list) or len(signatures)>limit:
        raise ValueError("Invalid pool signature sample")
    observed=0
    unavailable=0
    for row in signatures:
        signature=row.get("signature")
        if not signature or row.get("err") is not None:
            continue
        with closing(sqlite3.connect(database.DB_NAME)) as conn:
            if conn.execute("SELECT 1 FROM pool_sample_signatures WHERE signature=?",(signature,)).fetchone():
                continue
        tx=whale.fetch_wallet_transaction(signature)
        if not whale.verify_transaction_identity(tx,row):
            unavailable+=1
            continue
        block=tx.get("blockTime")
        if type(block) is not int or not 0<=now-block<=1800:
            unavailable+=1
            continue
        with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
            for item in extract_pool_creations(tx):
                observed+=conn.execute("""
                    INSERT INTO pool_creation_observations VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(pool) DO NOTHING
                """,(item["pool"],item["creator"],item["base"],item["quote"],signature,row["slot"],block)).rowcount
            conn.execute("INSERT OR IGNORE INTO pool_sample_signatures VALUES(?,?)",(signature,now))
    return {"new_pool_observations":observed,"unavailable":unavailable,"sample_size":len(signatures),
            "complete_stream":False}


def recent(now=None,limit=15):
    now=int(time.time()) if now is None else now
    if not 1<=limit<=30:
        raise ValueError("Invalid pool lookup limit")
    with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
        initialize(conn)
        return {pool:(base,quote) for pool,base,quote in conn.execute("""
            SELECT pool,base_mint,quote_mint FROM pool_creation_observations
            WHERE block_time BETWEEN ? AND ? ORDER BY block_time DESC LIMIT ?
        """,(now-900,now,limit))}
