"""Private local setup for paper monitoring. Run on your own computer, not in chat.

No wallet keys, live orders, or cloud provisioning. No secrets in logs.
Only missing variables are written to the existing local .env.
"""
import getpass
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

import telegram_control as tg

ENV_PATH=Path(__file__).with_name(".env")
TOKEN_PATTERN=re.compile(r"[0-9]+:[A-Za-z0-9_-]+")
KEY_PATTERN=re.compile(r"[A-Za-z0-9_-]{8,128}")


def private_owner(updates,challenge,started,now):
    """Find exactly one private, recent, non-forwarded reply to a unique challenge."""
    if not isinstance(updates,list):
        raise ValueError("Invalid Telegram update response")
    matched=set()
    for update in updates:
        if not isinstance(update,dict):
            continue
        message=update.get("message")
        if not isinstance(message,dict) or message.get("text")!=challenge:
            continue
        sender,chat=message.get("from"),message.get("chat")
        if not isinstance(sender,dict) or not isinstance(chat,dict):
            continue
        uid=sender.get("id")
        date=message.get("date")
        if (type(uid) is int and 0<uid<2**52 and chat.get("id")==uid
                and type(chat.get("id")) is int and chat.get("type")=="private"
                and sender.get("is_bot") is False and message.get("forward_origin") is None
                and message.get("sender_chat") is None and type(date) is int
                and started<=date<=now):
            matched.add(uid)
    if len(matched)>1:
        raise RuntimeError("Multiple private chats replied; start again")
    return next(iter(matched),None)


def identify_owner(token,timeout=180):
    settings=tg.Settings(token,0)
    me=tg.api(settings,"getMe",{})
    if not isinstance(me,dict) or me.get("is_bot") is not True:
        raise RuntimeError("Bot identity could not be verified")
    webhook=tg.api(settings,"getWebhookInfo",{})
    if not isinstance(webhook,dict) or webhook.get("url")!="":
        raise RuntimeError("Bot has a webhook; setup will not change it")
    challenge="cardi-"+secrets.token_hex(12)
    started=int(time.time())
    deadline=time.monotonic()+timeout
    print("Open your own Telegram bot's private chat and send exactly this one-time code:")
    print(challenge,flush=True)
    while time.monotonic()<deadline:
        updates=tg.api(settings,"getUpdates",{"timeout":5,"limit":100,"allowed_updates":["message"]})
        owner=private_owner(updates,challenge,started,int(time.time()))
        if owner is not None:
            return owner
        time.sleep(1)
    raise TimeoutError("No matching private message received; ensure other bot polling is stopped")


def _read(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError("Refusing unsafe environment-file path")
    return path.read_bytes() if path.exists() else None


def write_missing(path,original,additions):
    """Preserve existing bytes and refuse changed configuration. No secret output."""
    if not additions:
        return
    for key,value in additions.items():
        if key not in ("HELIUS_API_KEY","TELEGRAM_BOT_TOKEN","TELEGRAM_OWNER_ID"):
            raise ValueError("Unsupported configuration key")
        if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_:-]+",value):
            raise ValueError("Invalid configuration value")
    # File is private on POSIX; Windows uses the directory's inherited ACL.
    fd,temp=tempfile.mkstemp(prefix=".env-setup-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            data=original or b""
            f.write(data)
            if data and not data.endswith(b"\n"):
                f.write(b"\n")
            for key,value in additions.items():
                f.write((key+"="+value+"\n").encode("ascii"))
            f.flush()
            os.fsync(f.fileno())
        if _read(path)!=original:
            raise RuntimeError("Environment file changed; no values written")
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def main():
    from dotenv import dotenv_values
    path=ENV_PATH
    print("Grok Core private paper setup. Stop any running CORE or bot poller first.")
    print("Never enter a wallet key or share these credentials in ChatGPT.")
    if os.name=="nt":
        print("Use a private Windows user folder; .env inherits its access permissions.")
    original=_read(path)
    local=dotenv_values(path) if original is not None else {}
    values={k:os.getenv(k) or local.get(k) for k in
            ("HELIUS_API_KEY","TELEGRAM_BOT_TOKEN","TELEGRAM_OWNER_ID")}
    additions={}
    for key,pattern,label in (("HELIUS_API_KEY",KEY_PATTERN,"Helius API key"),
                             ("TELEGRAM_BOT_TOKEN",TOKEN_PATTERN,"BotFather bot token")):
        if not values[key]:
            values[key]=getpass.getpass(label+" (hidden): ").strip()
            additions[key]=values[key]
        if not pattern.fullmatch(values[key]):
            raise ValueError("Invalid configured "+label+"; correct it privately")
    # Never silently replace an existing authorized owner.
    if values["TELEGRAM_OWNER_ID"]:
        if (not re.fullmatch(r"[0-9]+",values["TELEGRAM_OWNER_ID"]) or
                not 0<int(values["TELEGRAM_OWNER_ID"])<2**52):
            raise ValueError("Invalid existing Telegram owner ID")
    else:
        additions["TELEGRAM_OWNER_ID"]=str(identify_owner(values["TELEGRAM_BOT_TOKEN"]))
    # Do not write credentials until the bot and the selected private chat are confirmed.
    settings=tg.Settings(values["TELEGRAM_BOT_TOKEN"],int(values["TELEGRAM_OWNER_ID"] or additions["TELEGRAM_OWNER_ID"]))
    bot=tg.api(settings,"getMe",{})
    webhook=tg.api(settings,"getWebhookInfo",{})
    chat=tg.api(settings,"getChat",{"chat_id":settings.owner_id})
    if (bot.get("is_bot") is not True or webhook.get("url")!="" or chat.get("type")!="private"
            or chat.get("id")!=settings.owner_id):
        raise RuntimeError("Telegram setup verification failed")
    write_missing(path,original,additions)
    print("Telegram verified; credentials saved locally. No wallet needed.")
    print("Verify RPC and Telegram connectivity: python main.py --preflight")
    print("Then: python main.py --paper --telegram")


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nSetup cancelled.")
        raise SystemExit(1)
    except Exception as exc:
        # Request exceptions may contain credential-bearing URLs.
        print("Setup could not finish:",type(exc).__name__)
        raise SystemExit(1)
