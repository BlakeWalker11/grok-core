"""Read-only social-attention evidence. No configured feed means unknown."""
def summarize_mentions(posts, now):
    """Filter supplied public feed records. Return evidence, not an invented score.

    Each record must provide account ID, account creation epoch, post epoch and text.
    Missing age/time data is excluded. A normalization/calibration rule still needs
    to be defined and tested before these counts can become a 0–1 PULSE score.
    """
    seen_text=set()
    accounts=set()
    count=0
    for p in posts:
        try:
            text=" ".join(p["text"].casefold().split())
            valid=(now-60<=p["posted_at"]<=now and
                   p["created_at"]<=now-30*86400 and bool(p["account"]) and bool(text))
        except (KeyError,TypeError,AttributeError):
            continue
        if not valid or text in seen_text:
            continue
        seen_text.add(text)
        accounts.add(p["account"])
        count+=1
    return {"mentions_1m":count,"distinct_accounts":len(accounts),"score":None,
            "reason":"Normalization and verified feed not configured"}


def main(enable_x=False):
    if enable_x:
        return x_observe()
    return {"score":None,"status":"UNKNOWN","reason":"No verified attention feed configured"}


def _timestamp(value):
    from datetime import datetime
    stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Timestamp timezone missing")
    return stamp.timestamp()


def parse_x_response(body,address,now):
    """Only exact mint mentions, not ambiguous ticker matches. No raw posts saved."""
    import re
    if not isinstance(body,dict) or body.get("errors"):
        raise ValueError("Incomplete X response")
    users={str(u["id"]):u for u in (body.get("includes") or {}).get("users",[]) if isinstance(u,dict) and "id" in u}
    rows=[]
    boundary=re.compile(r"(?<![A-Za-z0-9])"+re.escape(address)+r"(?![A-Za-z0-9])")
    for post in body.get("data") or []:
        try:
            author=str(post["author_id"])
            user=users[author]
            text=post["text"]
            if not isinstance(text,str) or not boundary.search(text):
                continue
            if any(ref.get("type")=="retweeted" for ref in post.get("referenced_tweets",[])):
                continue
            rows.append({"account":author,"text":text,"posted_at":_timestamp(post["created_at"]),
                         "created_at":_timestamp(user["created_at"])})
        except (KeyError,TypeError,ValueError,AttributeError):
            continue
    report=summarize_mentions(rows,now)
    report["source"]="X recent search; exact public mint mention sample"
    report["truncated"]=bool((body.get("meta") or {}).get("next_token"))
    report["score"]=None
    report["reason"]="Sampled mentions; scoring normalization and holder growth not certified"
    return report


def fetch_x(address,token):
    import json
    from urllib.parse import urlencode
    from urllib.request import Request,urlopen
    from solana_codec import is_pubkey
    if not is_pubkey(address):
        raise ValueError("Invalid mint")
    params={"query":f'"{address}" -is:retweet',"max_results":10,
            "tweet.fields":"author_id,created_at,referenced_tweets",
            "expansions":"author_id","user.fields":"created_at"}
    req=Request("https://api.x.com/2/tweets/search/recent?"+urlencode(params),
                headers={"Authorization":"Bearer "+token,"User-Agent":"GrokCore/0.3"})
    with urlopen(req,timeout=15) as res:
        raw=res.read(1_000_001)
    if len(raw)>1_000_000:
        raise RuntimeError("X response exceeds limit")
    return json.loads(raw)


def x_observe(max_tokens=3):
    import os
    import time
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    import database
    from solana_codec import is_pubkey
    if not 1<=max_tokens<=5:
        raise ValueError("Invalid X sample size")
    path=Path(__file__).with_name(".env")
    if path.is_file():
        from dotenv import load_dotenv
        load_dotenv(path)
    token=os.getenv("X_BEARER_TOKEN")
    if not token:
        return {"status":"NOT_CONFIGURED","score":None,"reason":"X token not configured"}
    with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pulse_samples(
                mint TEXT NOT NULL,observed_at INTEGER NOT NULL,mentions INTEGER,
                distinct_accounts INTEGER,truncated INTEGER,status TEXT NOT NULL,
                PRIMARY KEY(mint,observed_at)
            )
        """)
        rows=conn.execute("""
            SELECT address FROM token_snapshots
            WHERE scanned_at>=datetime('now','-5 minutes')
            GROUP BY address ORDER BY MAX(id) DESC LIMIT ?
        """,(max_tokens,)).fetchall()
    reports=[]
    for (address,) in rows:
        if not is_pubkey(address):
            continue
        try:
            value=parse_x_response(fetch_x(address,token),address,int(time.time()))
            status="SAMPLED"
        except Exception as exc:
            value={"mentions_1m":None,"distinct_accounts":None,"truncated":None,"score":None,
                   "reason":"X request unavailable: "+type(exc).__name__}
            status="UNKNOWN"
        with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
            conn.execute("INSERT OR REPLACE INTO pulse_samples VALUES(?,?,?,?,?,?)",
                         (address,int(time.time()),value["mentions_1m"],value["distinct_accounts"],
                          value["truncated"],status))
        reports.append({"mint":address,"status":status,**value})
    return {"status":"SAMPLED" if reports else "NO_CANDIDATES","score":None,"samples":reports}
