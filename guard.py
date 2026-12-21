import sqlite3
import math
import time
import os
from pathlib import Path
from contextlib import closing
from decision import GUARD_CHECKS, evaluate_guard
from stages import STAGES
from risk import GUARD_TTL_SECONDS

from configuration import db_path

DB_NAME = db_path()

def rpc_request(payload):
    allowed_read_methods = {
        "getSlot", "getAccountInfo", "getMultipleAccounts", "getBalance",
        "getTokenSupply", "getTokenLargestAccounts", "getTokenAccountsByOwner",
        "getSignaturesForAddress", "getTransaction", "getBlock", "getBlockTime",
    }
    if not isinstance(payload, dict) or payload.get("method") not in allowed_read_methods:
        raise ValueError("Only approved read-only RPC methods are supported")
    # Load credentials only when contacting mainnet; imports and offline tests need none.
    import requests
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).with_name(".env"))
    api_key = os.getenv("HELIUS_API_KEY")
    if not api_key:
        raise RuntimeError("Missing Helius API key")
    rpc_url = f"https://mainnet.helius-rpc.com/?api-key={api_key}"
    for attempt in range(5):
        try:
            response = requests.post(
                rpc_url, json=payload, timeout=15
            )

            if response.status_code in (429, 500, 502, 503, 504):
                print("[GUARD] Temporary RPC error:", response.status_code)
            else:
                response.raise_for_status()
                return response

        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as error:
            print("[GUARD] RPC error:", type(error).__name__)

        if attempt < 4:
            wait = 2 ** attempt
            print(f"[GUARD] Retrying in {wait} seconds...")
            time.sleep(wait)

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

        if account.get("owner") not in (
            "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
            "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
        ):
            return ["Unsupported mint program"]
        if info.get("extensions"):
            risks.append("Mint extensions require additional verification")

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

        amounts = sorted((int(h["amount"]) for h in holders), reverse=True)
        if any(a < 0 for a in amounts) or sum(amounts) > supply:
            return ["Ownership verification failed"]
        largest = amounts[0]
        top10 = sum(amounts[:10])

        largest_pct = largest / supply * 100
        top10_pct = top10 / supply * 100

        print(f"Largest account: {largest_pct:.2f}%")
        print(f"Top 10 accounts: {top10_pct:.2f}%")

        risks = []

        if largest_pct > 15:
            risks.append("Large account concentration")

        if top10_pct >= 25:
            risks.append("High top 10 concentration")

        return risks

    except Exception as error:
        print("[GUARD] Ownership error:", type(error).__name__)
        return ["Ownership verification failed"]




def check_pool(pool_address, dex_id, token_address):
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

        if len(raw_data) < 139:
            return ["Incomplete pool account data"]

        import solana_codec as base58

        base_mint = base58.b58encode(raw_data[43:75]).decode()
        quote_mint = base58.b58encode(raw_data[75:107]).decode()

        if token_address not in (base_mint, quote_mint):
            return ["Pool token address mismatch"]

        print("[GUARD] Pool token address verified")

        lp_mint_bytes = raw_data[107:139]
        if len(raw_data) < 211:
            return ["Incomplete pool vault data"]

        base_vault = base58.b58encode(raw_data[139:171]).decode()
        quote_vault = base58.b58encode(raw_data[171:203]).decode()

        print("[GUARD] Base vault:", base_vault)
        for vault, expected_mint in (
            (base_vault, base_mint),
            (quote_vault, quote_mint)
        ):
            vault_response = rpc_request({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "getAccountInfo",
                "params": [
                    vault,
                    {"encoding": "jsonParsed"}
                ]
            })

            vault_account = vault_response.json()["result"]["value"]

            if not vault_account:
                return ["Liquidity vault missing"]

            info = vault_account["data"]["parsed"]["info"]

            if info["mint"] != expected_mint:
                return ["Vault mint mismatch"]

            if info["owner"] != pool_address:
                return ["Vault ownership mismatch"]

            balance = int(info["tokenAmount"]["amount"])

            if balance <= 0:
                return ["Empty liquidity vault"]

            print("[GUARD] Vault balance:", balance)

        print("[GUARD] Both liquidity vaults verified")
        lp_mint = base58.b58encode(lp_mint_bytes).decode("ascii")

        print("[GUARD] LP mint address:", lp_mint)

        supply_response = rpc_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTokenSupply",
            "params": [lp_mint]
        })

        supply_data = supply_response.json()["result"]["value"]
        lp_supply = int(supply_data["amount"])

        print("[GUARD] LP token supply:", lp_supply)

        if len(raw_data) < 211:
            return ["Incomplete pool supply data"]

        pool_lp_supply = int.from_bytes(
            raw_data[203:211], "little"
        )


        if pool_lp_supply <= 0:
            return ["Invalid internal LP supply"]

        if lp_supply > pool_lp_supply:
            return ["LP supply mismatch"]

        burned_pct = (1 - lp_supply / pool_lp_supply) * 100

        print(f"[GUARD] LP burned: {burned_pct:.2f}%")

        if lp_supply != 0:
            return ["Outstanding LP tokens detected"]

        print("[GUARD] LP burn check passed")
        return []

    except Exception as error:
        print("[GUARD] Pool error:", type(error).__name__)
        return ["Pool verification failed"]



def build_evidence(authorities, holders, pool, created, liquidity, now):
    """Record each configured gate separately. Diagnostics are not proof."""
    checks = dict.fromkeys(GUARD_CHECKS)
    evidence = {k: ("unavailable", "No validated provider for this check") for k in checks}
    def record(key, value, source, detail):
        checks[key] = value
        evidence[key] = (source, detail)
    for key, message in (("mint_revoked", "Mint authority active"), ("freeze_revoked", "Freeze authority active")):
        value = True if not authorities else False if message in authorities else None
        record(key,value,"Solana mint account",message if value is False else
               "Authority revoked" if value is True else "Mint authority could not be verified")
    # Largest token accounts are a lower bound on beneficial-owner concentration.
    # A low account concentration is not enough to prove low wallet concentration.
    record("top10_lt_25pct",False if "High top 10 concentration" in holders else None,
           "Solana largest token accounts",
           "Top-ten token accounts reach 25%" if "High top 10 concentration" in holders
           else "Beneficial-owner aggregation not available")
    record("lp_locked_30d",None,"PumpSwap account / LP diagnostics",
           "LP burn is not a dated lock certificate" if not pool else "Pool diagnostics failed")
    if not pool and type(created) is int and 0<created<=now*1000:
        record("pool_gt_90s",(now*1000-created)>90000,"DexScreener pair creation timestamp","Snapshot-based pool age")
    if not pool and type(liquidity) in (int,float) and math.isfinite(liquidity) and liquidity>=0:
        record("stage_liquidity",liquidity>=float(STAGES[1].minimum_liquidity),
               "DexScreener USD liquidity","Stage 1 snapshot threshold")
    return checks,evidence

def main():
    import database
    database.initialize_database()
    print("[GUARD] Running security checks...")

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.execute("""
            UPDATE core_candidates SET state='SKIPPED',reason='Snapshot expired',updated_at=CURRENT_TIMESTAMP
            WHERE state='NEW' AND snapshot_id IN
              (SELECT id FROM token_snapshots WHERE scanned_at<datetime('now','-5 minutes'))
        """)
        tokens = conn.execute("""
            SELECT t.address,t.symbol,t.pair_address,t.dex_id,t.pair_created_at,t.liquidity,t.id
            FROM core_candidates c JOIN token_snapshots t ON t.id=c.snapshot_id
            WHERE c.state='NEW'
            ORDER BY t.id DESC LIMIT 120
        """).fetchall()

    for address, symbol, pool_address, dex_id, created, liquidity, snapshot_id in tokens:
        print("-" * 45)
        print("Token:", symbol)

        started_at = int(time.time())
        authorities = check_authorities(address)
        holders = check_holders(address)
        pool = check_pool(pool_address, dex_id, address)

        checks,evidence = build_evidence(authorities,holders,pool,created,liquidity,time.time())
        verdict = evaluate_guard(checks)
        risks = authorities + holders + pool
        if not 0 <= time.time()-started_at <= GUARD_TTL_SECONDS:
            risks.append("Verification window expired")
        risks.extend("Failed: "+key for key in verdict["failed"])
        risks.extend("Unknown: "+key for key in verdict["unknown"])

        with closing(sqlite3.connect(DB_NAME)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT state FROM core_candidates WHERE snapshot_id=?", (snapshot_id,)).fetchone()
            if not current or current[0] != "NEW":
                continue
            result = conn.execute("""
                INSERT INTO guard_results (
                    address, symbol, pair_address,
                    passed, risks
                ) VALUES (?, ?, ?, ?, ?)
            """, (
                address,
                symbol,
                pool_address,
                int(verdict["passed"] and not risks),
                ", ".join(risks)
                        ))
            conn.executemany("""
                INSERT INTO guard_evidence(guard_result_id,snapshot_id,check_name,outcome,source,detail,started_at)
                VALUES (?,?,?,?,?,?,?)
            """, [(result.lastrowid,snapshot_id,key,
                    "PASS" if checks[key] is True else "FAIL" if checks[key] is False else "UNKNOWN",
                    *evidence[key],started_at) for key in GUARD_CHECKS])
            conn.execute("""
                UPDATE core_candidates SET state=?,reason=?,updated_at=CURRENT_TIMESTAMP WHERE snapshot_id=?
            """,("KILLED" if risks else "REVIEW",", ".join(risks) if risks else "Guard evidence passed",snapshot_id))

        if risks:
            print("[GUARD] REJECTED:", ", ".join(risks))
        else:
            print("[GUARD] Current security checks passed")

        time.sleep(1)


if __name__ == "__main__":
    main()
