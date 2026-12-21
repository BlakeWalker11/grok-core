from database import save_token
import json
import math
from urllib.request import urlopen, Request

BASE_URL = "https://api.dexscreener.com"

def fetch_json(url):
    request = Request(
        url, headers={"User-Agent": "GrokCore/0.2"}
    )
    with urlopen(request, timeout=15) as response:
        return json.load(response)

def discover_tokens():
    tokens = fetch_json(
        BASE_URL + "/token-profiles/latest/v1"
    )
    return list(dict.fromkeys(
        token["tokenAddress"]
        for token in tokens
        if token.get("chainId") == "solana"
        and token.get("tokenAddress")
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

def main():
    print("[SCOUT] Scanning Solana tokens...")

    addresses = discover_tokens()[:30]

    if not addresses:
        print("No tokens found.")
        return

    pairs = fetch_json(
        BASE_URL + "/tokens/v1/solana/"
        + ",".join(addresses)
    )

    for address in addresses:
        matches = [
            p for p in pairs
            if p.get("baseToken", {}).get("address") == address
        ]

        if not matches:
            continue

        pair = max(matches, key=lambda p:
            (p.get("liquidity") or {}).get("usd") or 0
        )

        token = pair.get("baseToken", {})
        liquidity = (pair.get("liquidity") or {}).get("usd")
        volume = (pair.get("volume") or {}).get("h24")
        market_cap = pair.get("marketCap")
        trades = (pair.get("txns") or {}).get("m5") or {}
        ratio=flow_ratio(pair)
        if ratio is None or ratio<3:
            continue
        pair["_flow_ratio"]=ratio

        if not pair.get("priceUsd"):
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
if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("[SCOUT] Error:", error)
