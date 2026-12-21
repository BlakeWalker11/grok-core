import sqlite3
import requests
import time
from pathlib import Path

DB_NAME = Path(__file__).with_name("core.sqlite")
RPC_URL = "https://api.mainnet-beta.solana.com"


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
        response = requests.post(
            RPC_URL, json=payload, timeout=15
        )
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

        if risks:
            print("[GUARD] REJECTED:", ", ".join(risks))
        else:
            print("[GUARD] Authority checks passed")

        time.sleep(1)


if __name__ == "__main__":
    main()