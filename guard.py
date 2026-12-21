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

def rpc_request(payload, *, deadline=None):
    allowed_read_methods = {
        "getSlot", "getAccountInfo", "getMultipleAccounts", "getBalance",
        "getTokenSupply", "getTokenLargestAccounts", "getTokenAccountsByOwner",
        "getSignaturesForAddress", "getTransaction", "getBlock", "getBlockTime",
        "getProgramAccounts",
    }
    if not isinstance(payload, dict) or payload.get("method") not in allowed_read_methods:
        raise ValueError("Only approved read-only RPC methods are supported")
    large_scan=payload["method"]=="getProgramAccounts"
    if large_scan:
        from holder_evidence import request_for_mint, MAX_RESPONSE_BYTES
        try:
            mint=payload["params"][1]["filters"][1]["memcmp"]["bytes"]
            if payload != request_for_mint(mint):
                raise ValueError()
        except (KeyError, IndexError, TypeError, ValueError):
            raise ValueError("Only the bounded classic SPL mint scan is supported") from None
    # Load credentials only when contacting mainnet; imports and offline tests need none.
    import requests
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).with_name(".env"))
    api_key = os.getenv("HELIUS_API_KEY")
    if not api_key:
        raise RuntimeError("Missing Helius API key")
    rpc_url = f"https://mainnet.helius-rpc.com/?api-key={api_key}"
    if deadline is not None:
        # One bounded read for launch diagnostics; no retry can silently extend its budget.
        import json
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError("Launch evidence budget exhausted")
        timeout=min(remaining,3)
        with requests.post(rpc_url,json=payload,timeout=(timeout,timeout),stream=True) as response:
            response.raise_for_status()
            chunks=bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                if len(chunks)+len(chunk)>4_000_000 or time.monotonic()>deadline:
                    raise RuntimeError("Launch evidence response exceeded bound")
                chunks.extend(chunk)
            if time.monotonic()>deadline:
                raise TimeoutError("Launch evidence budget exhausted")
            class BoundedResponse:
                def json(self):
                    return json.loads(chunks)
            return BoundedResponse()
    for attempt in range(1 if large_scan else 5):
        try:
            if large_scan:
                import json
                with requests.post(rpc_url,json=payload,timeout=(5,15),stream=True) as response:
                    response.raise_for_status()
                    chunks=bytearray()
                    start=time.monotonic()
                    for chunk in response.iter_content(chunk_size=65536):
                        if len(chunks)+len(chunk)>MAX_RESPONSE_BYTES or time.monotonic()-start>25:
                            raise RuntimeError("Owner scan response exceeded bound")
                        chunks.extend(chunk)
                    class ScanResponse:
                        def json(self):
                            return json.loads(chunks)
                    return ScanResponse()
            response = requests.post(rpc_url, json=payload, timeout=15)

            if response.status_code in (429, 500, 502, 503, 504):
                print("[GUARD] Temporary RPC error:", response.status_code)
            else:
                response.raise_for_status()
                return response

        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as error:
            print("[GUARD] RPC error:", type(error).__name__)

        if not large_scan and attempt < 4:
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



def build_evidence(authorities, holders, pool, created, liquidity, now, owner_evidence=None, chain_created=None, launch=None):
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
    if owner_evidence is not None and checks["top10_lt_25pct"] is not False:
        outcome, detail=owner_evidence
        record("top10_lt_25pct",outcome,"Finalized SPL owner aggregation",detail)
    record("lp_locked_30d",None,"PumpSwap account / LP diagnostics",
           "LP burn is not a dated lock certificate" if not pool else "Pool diagnostics failed")
    if not pool and type(created) is int and 0<created<=now*1000:
        record("pool_gt_90s",(now*1000-created)>90000,"DexScreener pair creation timestamp","Snapshot-based pool age")
    if not pool and type(chain_created) is int and 0<chain_created<=now:
        record("pool_gt_90s",now-chain_created>90,"On-chain sampled pool creation","Verified creation instruction matches pool and mint")
    if not pool and type(liquidity) in (int,float) and math.isfinite(liquidity) and liquidity>=0:
        record("stage_liquidity",liquidity>=float(STAGES[1].minimum_liquidity),
               "DexScreener USD liquidity","Stage 1 snapshot threshold")
    if launch is not None:
        for key in ("dev_wallet_gt_14d","dev_lt_5pct"):
            if key in launch["checks"]:
                value,source,detail=launch["checks"][key]
                record(key,value,source,detail)
            else:
                record(key,None,"Finalized launch evidence",launch["reason"])
    return checks,evidence

def creation_time(pool_address,address):
    try:
        with closing(sqlite3.connect(DB_NAME)) as conn:
            row=conn.execute("""
                SELECT block_time FROM pool_creation_observations
                WHERE pool=? AND (base_mint=? OR quote_mint=?)
            """,(pool_address,address,address)).fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def main(owner_scan=False,launch_audit=False):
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

    scan_available=owner_scan
    launch_available=launch_audit
    for address, symbol, pool_address, dex_id, created, liquidity, snapshot_id in tokens:
        print("-" * 45)
        print("Token:", symbol)

        started_at = int(time.time())
        authorities = check_authorities(address)
        holders = check_holders(address)
        pool = check_pool(pool_address, dex_id, address)

        owner_evidence=None
        if scan_available and not authorities and not holders and not pool:
            from holder_evidence import scan
            scan_available=False
            owner_evidence=scan(address,rpc_request)
        launch=None
        if launch_available and not authorities and not holders and not pool:
            import launch_evidence
            launch_available=False
            deadline=time.monotonic()+12
            launch=launch_evidence.assess(address,lambda payload: rpc_request(payload,deadline=deadline))
        checks,evidence = build_evidence(authorities,holders,pool,created,liquidity,time.time(),
                                         owner_evidence,creation_time(pool_address,address),launch)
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
            if launch is not None:
                import json
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS guard_launch_audits(
                        guard_result_id INTEGER PRIMARY KEY REFERENCES guard_results(id),
                        snapshot_id INTEGER NOT NULL REFERENCES token_snapshots(id),
                        evidence_json TEXT NOT NULL
                    )
                """)
                conn.execute("INSERT INTO guard_launch_audits VALUES(?,?,?)",
                             (result.lastrowid,snapshot_id,json.dumps(launch)))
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
