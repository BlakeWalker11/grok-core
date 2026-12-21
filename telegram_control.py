"""Optional owner-only Telegram control for the monitoring service.

No wallet access. No command (including restart) can enable live trading.
Telegram Bot API: https://core.telegram.org/bots/api
"""
from contextlib import closing
from dataclasses import dataclass, field
from decimal import Decimal as D
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import urllib.request

import boss
import notifications


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    owner_id: int


def load_settings():
    env_path = Path(__file__).with_name(".env")
    if env_path.is_file():
        from dotenv import load_dotenv
        load_dotenv(env_path)
    token, owner = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_OWNER_ID")
    if not token and not owner:
        return None
    if not token or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("Invalid Telegram configuration")
    if not owner or not owner.isascii() or not owner.isdecimal() or not 0 < int(owner) < 2**52:
        raise ValueError("Invalid Telegram owner configuration")
    return Settings(token,int(owner))


def api(settings, method, payload):
    if method not in ("getUpdates", "sendMessage", "getMe", "getChat", "getWebhookInfo"):
        raise ValueError("Unsupported Telegram method")
    # The token is never included in stored errors, replies or stdout.
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{settings.token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type":"application/json"},method="POST"
    )
    with urllib.request.urlopen(req,timeout=25) as res:
        raw=res.read(1_000_001)
    if len(raw)>1_000_000:
        raise RuntimeError("Telegram response too large")
    body=json.loads(raw)
    if not isinstance(body,dict) or body.get("ok") is not True or "result" not in body:
        raise RuntimeError("Telegram request unsuccessful")
    return body["result"]


def connect():
    return sqlite3.connect(boss.DB_NAME, timeout=15)


def initialize(conn):
    boss._initialize(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS telegram_cursor (
            id INTEGER PRIMARY KEY CHECK(id=1), next_offset INTEGER,
            last_update_at INTEGER
        )
    """)
    conn.execute("INSERT INTO telegram_cursor(id) VALUES(1) ON CONFLICT(id) DO NOTHING")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS telegram_commands (
            update_id INTEGER PRIMARY KEY, action TEXT NOT NULL,
            accepted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


def next_offset():
    with closing(connect()) as conn,conn:
        initialize(conn)
        offset,last=conn.execute("SELECT next_offset,last_update_at FROM telegram_cursor WHERE id=1").fetchone()
        # Telegram may pick a new starting update ID after a week of inactivity.
        if last is None or not 0<=int(time.time())-last<6*86400:
            return None
        return offset


def authorized_action(update, owner_id):
    message=update.get("message")
    if not isinstance(message,dict):
        return None
    sender, chat=message.get("from"),message.get("chat")
    if not isinstance(sender,dict) or not isinstance(chat,dict):
        return None
    if (type(sender.get("id")) is not int or sender["id"]!=owner_id
            or type(chat.get("id")) is not int or chat["id"]!=owner_id
            or chat.get("type")!="private" or sender.get("is_bot") is not False
            or message.get("sender_chat") is not None or message.get("forward_origin") is not None):
        return None
    command=message.get("text")
    if command not in ("/kill","restart","/restart","/status","/paper"):
        return None
    timestamp=message.get("date")
    if type(timestamp) is not int or not 0<=int(time.time())-timestamp<=300:
        return None
    return {"/kill":"kill","/status":"status","/paper":"paper"}.get(command,"restart")


def apply_update(update, owner_id):
    """Apply and acknowledge a command atomically. Unauthorized updates are silent."""
    uid=update.get("update_id") if isinstance(update,dict) else None
    if type(uid) is not int or not 0<=uid<2**63-1:
        raise ValueError("Invalid Telegram update")
    action=authorized_action(update,owner_id)
    with closing(connect()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        initialize(conn)
        known=conn.execute("SELECT 1 FROM telegram_commands WHERE update_id=?",(uid,)).fetchone()
        offset,last=conn.execute("SELECT next_offset,last_update_at FROM telegram_cursor WHERE id=1").fetchone()
        now=int(time.time())
        active_epoch=last is not None and 0<=now-last<6*86400
        if known or (active_epoch and offset is not None and uid<offset):
            return None,None
        reply=None
        if action in ("kill","restart"):
            conn.execute("UPDATE boss_state SET veto=1,reason=?,updated_at=CURRENT_TIMESTAMP WHERE id=1",
                         ("Telegram owner kill" if action=="kill" else "Telegram owner restart; veto retained",))
            from paper_runtime import stop_in_transaction
            stop_in_transaction(conn,now,"Telegram "+action)
            reply=("Execution veto enabled. Paper entries stopped; open virtual positions exit on current observations. No live positions exist."
                   if action=="kill" else
                   "Monitoring restart requested. Execution veto remains enabled. "
                   "A running service supervisor can restart the process after the current cycle.")
        elif action in ("status","paper"):
            veto=conn.execute("SELECT veto FROM boss_state WHERE id=1").fetchone()[0]
            from paper_runtime import report
            p=report(conn,now)
            reply=f"Grok Core: no real trades. Execution veto: {'ON' if veto else 'OFF'}.\nStrict paper: {p['status']}."
            if p["status"]!="NOT_ENABLED":
                pnl=p["net_simulated_pnl"]
                equity=p["marked_total_equity"]
                reply+=f"\nVirtual cash: ${D(p['cash']):.2f}\nMarked equity: "+(f"${D(equity):.2f}" if equity is not None else "Unknown/stale")
                reply+="\nNet simulated PnL: "+(f"${D(pnl):.2f}" if pnl is not None else "Unknown/stale")
                reply+=f"\nOpen positions: {len(p['open_positions'])} · Completed: {p['completed_positions']}\nBlocked/skipped decisions: {p['decisions'].get('BLOCKED',0)+p['decisions'].get('SKIPPED',0)}"
                reply+="\nUnverified original strategy checks remain blocked."
        if action:
            conn.execute("INSERT INTO telegram_commands(update_id,action) VALUES(?,?)",(uid,action))
        conn.execute("UPDATE telegram_cursor SET next_offset=?,last_update_at=? WHERE id=1",(uid+1,now))
        return action,reply


def poll_once(settings, restart_requested):
    payload={"timeout":15,"limit":50,"allowed_updates":["message"]}
    offset=next_offset()
    if offset is not None:
        payload["offset"]=offset
    updates=api(settings,"getUpdates",payload)
    if not isinstance(updates,list) or len(updates)>50:
        raise ValueError("Invalid Telegram updates")
    if any(not isinstance(u,dict) or type(u.get("update_id")) is not int for u in updates):
        raise ValueError("Invalid Telegram update")
    for update in sorted(updates,key=lambda u:u["update_id"]):
        action,reply=apply_update(update,settings.owner_id)
        if action=="restart":
            restart_requested.set()
        if reply:
            try:
                api(settings,"sendMessage",{"chat_id":settings.owner_id,"text":reply})
            except Exception as exc:
                print("[BOSS] Telegram reply failed:",type(exc).__name__)
    return len(updates)


def start(shutdown, restart_requested):
    settings=load_settings()
    if settings is None:
        return None
    def worker():
        while not shutdown.is_set() and not restart_requested.is_set():
            try:
                poll_once(settings,restart_requested)
                boss.channel_status("telegram","CONNECTED")
                notifications.collect()
                notifications.flush(lambda message: api(settings,"sendMessage",
                                    {"chat_id":settings.owner_id,"text":message}))
                shutdown.wait(1)
            except Exception as exc:
                print("[BOSS] Telegram poll failed:",type(exc).__name__)
                try:
                    boss.channel_status("telegram","ERROR")
                except sqlite3.Error:
                    pass
                shutdown.wait(5)
    boss.channel_status("telegram","STARTING")
    thread=threading.Thread(target=worker,name="telegram-control",daemon=True)
    thread.start()
    return thread
