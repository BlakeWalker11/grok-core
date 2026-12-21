import sqlite3
import requests
import time
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

DB_NAME = Path(__file__).with_name("core.sqlite")

API_KEY = os.getenv("HELIUS_API_KEY")

if not API_KEY:
    raise RuntimeError("Missing Helius API key")

RPC_URL = f"https://mainnet.helius-rpc.com/?api-key={API_KEY}"

def rpc_request(payload):
    for attempt in range(5):
        response = requests.post(
            RPC_URL, json=payload, timeout=15
        )

        if response.status_code == 429:
            wait = 2 ** attempt
            print(f"[GUARD] Rate limited. Waiting {wait}s")
            time.sleep(wait)
            continue

        response.raise_for_status()
        return response

    raise RuntimeError("RPC retry limit exceeded")
def check_authorities(address):
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getAccountInfo",
        "params": [
            address,
            {"encoding": "jsonParsed"}
        ]
    }

    try:
        response = rpc_request(payload)
        response.raise_for_status()
        result = response.json()

        account = result["result"]["value"]
        parsed = account["data"]["parsed"]

        if parsed["type"] != "mint":
            return ["Not a valid token mint"]

        info = parsed["info"]
        risks = []

        if info["mintAuthority"] is not None:
            risks.append("Mint authority active")

        if info["freezeAuthority"] is not None:
            risks.append("Freeze authority active")

        return risks

    except Exception:
        return ["Blockchain verification failed"]

def check_holders(address):
    try:
        def rpc(method):
            response = rpc_request({
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": [address]
            })
            return response.json()["result"]["value"]

        supply = int(rpc("getTokenSupply")["amount"])
        holders = rpc("getTokenLargestAccounts")

        if supply <= 0 or not holders:
            return ["Ownership verification failed"]

        largest = int(holders[0]["amount"])
        top10 = sum(int(h["amount"]) for h in holders[:10])

        largest_pct = largest / supply * 100
        top10_pct = top10 / supply * 100

        print(f"Largest account: {largest_pct:.2f}%")
        print(f"Top 10 accounts: {top10_pct:.2f}%")

        risks = []

        if largest_pct > 15:
            risks.append("Large account concentration")

        if top10_pct > 50:
            risks.append("High top 10 concentration")

        return risks

    except Exception as error:
        print("[GUARD] Ownership error:", type(error).__name__)
        return ["Ownership verification failed"]




def check_pool(pool_address, dex_id):
    if not pool_address:
        return ["Missing liquidity pool address"]

    if dex_id != "pumpswap":
        return ["Unsupported DEX"]

    try:
        response = rpc_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [
                pool_address,
                {"encoding": "base64"}
            ]
        })

        account = response.json()["result"]["value"]

        if not account:
            return ["Liquidity pool does not exist"]

        pumpswap_program = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"

        if account.get("owner") != pumpswap_program:
            return ["Invalid pool program owner"]

        print("[GUARD] PumpSwap ownership verified")

        import base64
        import hashlib

        raw_data = base64.b64decode(account["data"][0])
        expected = hashlib.sha256(b"account:Pool").digest()[:8]

        if raw_data[:8] != expected:
            return ["Invalid PumpSwap pool account type"]

        print("[GUARD] Pool account type verified")

        return ["Liquidity lock not yet verified"]

    except Exception:
        return ["Pool verification failed"]


def main():
    print("[GUARD] Running security checks...")

    with sqlite3.connect(DB_NAME) as conn:
        tokens = conn.execute("""
        SELECT address, symbol, pair_address, dex_id
            FROM token_snapshots
            WHERE id IN (
                SELECT MAX(id)
                FROM token_snapshots
                GROUP BY address
            )
            ORDER BY id DESC
            LIMIT 120
        """).fetchall()

    for address, symbol, pool_address, dex_id in tokens:
        print("-" * 45)
        print("Token:", symbol)

        risks = check_authorities(address)
        risks.extend(check_holders(address))
        risks.extend(check_pool(pool_address, dex_id))

        if risks:
            print("[GUARD] REJECTED:", ", ".join(risks))
        else:
            print("[GUARD] Current security checks passed")

        time.sleep(1)


if __name__ == "__main__":
    main()