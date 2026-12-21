"""Read-only connection probes. No messages, polling cursor changes or orders."""
import time
import guard
import telegram_control as tg
import readiness


def check_helius():
    try:
        r=guard.rpc_request({"jsonrpc":"2.0","id":1,"method":"getSlot",
                             "params":[{"commitment":"finalized"}]},
                             deadline=time.monotonic()+5).json()
        if isinstance(r,dict) and "error" not in r and type(r.get("result")) is int and r["result"]>0:
            return {"status":"PASS","finalized_slot":r["result"]}
        return {"status":"FAIL","reason":"No valid finalized slot"}
    except Exception as exc:
        return {"status":"FAIL","reason":type(exc).__name__}


def check_telegram():
    try:
        settings=tg.load_settings()
        if not settings:
            return {"status":"NOT_CONFIGURED"}
        bot=tg.api(settings,"getMe",{})
        if not isinstance(bot,dict) or bot.get("is_bot") is not True or type(bot.get("id")) is not int:
            return {"status":"FAIL","reason":"Invalid bot identity"}
        webhook=tg.api(settings,"getWebhookInfo",{})
        if not isinstance(webhook,dict) or webhook.get("url")!="":
            return {"status":"FAIL","reason":"Bot webhook configured or unknown; polling not verified"}
        chat=tg.api(settings,"getChat",{"chat_id":settings.owner_id})
        if not isinstance(chat,dict) or chat.get("type")!="private" or chat.get("id")!=settings.owner_id:
            return {"status":"FAIL","reason":"Configured private chat not verified"}
        return {"status":"PASS","reason":"Bot credentials, polling compatibility and configured private chat verified"}
    except Exception as exc:
        return {"status":"FAIL","reason":type(exc).__name__}


def run():
    try:
        config=readiness.configure_status()
    except Exception as exc:
        return {"configuration":{"status":"FAIL","reason":type(exc).__name__},"live_trading":False}
    helius=check_helius() if config["helius_configured"] else {"status":"NOT_CONFIGURED"}
    # Check partial/malformed Telegram configuration via load_settings, too.
    telegram=check_telegram()
    return {"mode":"PAPER_ONLY","live_trading":False,"config":config,
            "helius":helius,"telegram":telegram,
            "connection_ready":helius["status"]==telegram["status"]=="PASS",
            "strategy_ready":False,
            "reason":"Connection success does not certify strategy inputs or end-to-end operation"}
