from database import save_token
from solana_codec import is_pubkey
import pool_sample
import market_context
import json
import math
from urllib.request import urlopen, Request

BASE_URL = "https://api.dexscreener.com"

def fetch_json(url):
    request = Request(
        url, headers={"User-Agent": "GrokCore/0.2"}
    )
    with urlopen(request, timeout=15) as response:
        raw=response.read(4_000_001)
        if len(raw)>4_000_000:
            raise ValueError("Market response exceeds limit")
        return json.loads(raw)

def discover_tokens():
    tokens = fetch_json(
        BASE_URL + "/token-profiles/latest/v1"
    )
    return list(dict.fromkeys(
        token["tokenAddress"]
        for token in tokens
        if token.get("chainId") == "solana"
        and is_pubkey(token.get("tokenAddress"))
    ))

def flow_ratio(pair):
    """USD volume in the last 5m / mean 5m volume in the last hour.
    A missing or zero denominator is unknown, never a fabricated infinite spike.
    Liquidity-add detection needs actual reserve-change evidence; USD fluctuation is not proof.
    """
    volume = pair.get("volume") or {}
    try:
        recent, hour = float(volume["m5"]), float(volume["h1"])
    except (KeyError,TypeError,ValueError):
        return None
    if not math.isfinite(recent) or not math.isfinite(hour) or not 0<=recent<=hour or hour<=0:
        return None
    return 12*recent/hour

def liquidity_value(pair):
    try:
        v=float((pair.get("liquidity") or {}).get("usd"))
        return v if math.isfinite(v) and v>=0 else -1
    except (TypeError,ValueError):
        return -1


def main(sample_pools=False):
    print("[SCOUT] Scanning Solana tokens...")

    sampled=None
    sampled_pools={}
    if sample_pools:
        try:
            sampled=pool_sample.scan()
        except Exception as exc:
            sampled={"status":"UNKNOWN","error":type(exc).__name__,"complete_stream":False}
        sampled_pools=pool_sample.recent()
    addresses=list(dict.fromkeys(
        [base for base,quote in sampled_pools.values() if base not in market_context.QUOTE_MINTS]
        + discover_tokens()
    ))[:30]

    if not addresses:
        print("No tokens found.")
        return {"queued":0,"pool_sample":sampled}

    pairs = fetch_json(
        BASE_URL + "/tokens/v1/solana/"
        + ",".join(addresses)
    )

    queued=0
    for address in addresses:
        matches = [
            p for p in pairs
            if isinstance(p,dict) and p.get("chainId")=="solana" and (p.get("baseToken") or {}).get("address") == address
        ]

        if not matches:
            continue

        verified_matches=[p for p in matches if p.get("dexId")=="pumpswap"
            and p.get("pairAddress") in sampled_pools
            and sampled_pools[p["pairAddress"]]==(address,(p.get("quoteToken") or {}).get("address"))]
        if verified_matches:
            matches=verified_matches
        pair = max(matches,key=liquidity_value)

        token = pair.get("baseToken", {})
        liquidity = (pair.get("liquidity") or {}).get("usd")
        volume = (pair.get("volume") or {}).get("h24")
        market_cap = pair.get("marketCap")
        trades = (pair.get("txns") or {}).get("m5") or {}
        ratio=flow_ratio(pair)
        if ratio is None or ratio<3:
            continue
        pair["_flow_ratio"]=ratio

        try:
            price=float(pair.get("priceUsd"))
        except (TypeError,ValueError):
            continue
        if not math.isfinite(price) or price<=0 or liquidity_value(pair)<0:
            continue
        print("-" * 45)
        print("Token:", token.get("name"))
        print("Symbol:", token.get("symbol"))
        print("Price USD:", pair.get("priceUsd"))
        print("Market Cap USD:", market_cap)
        print("Liquidity USD:", liquidity)
        print("24h Volume USD:", volume)
        print("5m Buys:", trades.get("buys"))
        print("5m Sells:", trades.get("sells"))
        print("URL:", pair.get("url"))
        save_token(pair)
        queued+=1
    return {"queued":queued,"pool_sample":sampled}
if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("[SCOUT] Error:", error)
