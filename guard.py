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


def main():
    print("[GUARD] Running security checks...")
    with sqlite3.connect(DB_NAME) as conn:
        tokens = conn.execute("""
            SELECT DISTINCT address, symbol
            FROM token_snapshots
            LIMIT 120
        """).fetchall()

    for address, symbol in tokens:
        print("-" * 45)
        print("Token:", symbol)

        risks = check_authorities(address)
        risks.extend(check_holders(address))

        if risks:
            print("[GUARD] REJECTED:", ", ".join(risks))
        else:
            print("[GUARD] Authority checks passed")

        time.sleep(1)


if __name__ == "__main__":
    main()