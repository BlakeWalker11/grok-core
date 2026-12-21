import sqlite3
from contextlib import closing
from pathlib import Path
from guard import rpc_request
DB_NAME = Path(__file__).with_name("core.sqlite")


def initialize_whale():
    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_wallets (
                address TEXT PRIMARY KEY,
                realized_pnl_30d REAL,
                verified_at TEXT,
                active INTEGER DEFAULT 0
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_buys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                wallet_address TEXT NOT NULL,
                token_address TEXT NOT NULL,
                signature TEXT NOT NULL,
                bought_at TEXT NOT NULL,
                UNIQUE(wallet_address, token_address, signature)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_clusters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_address TEXT NOT NULL,
                wallet_count INTEGER NOT NULL,
                detected_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

    print("[WHALE] Database initialized successfully.")
def get_token_changes(transaction, wallet_address):
    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return {}

    changes = {}

    for balance in meta.get("preTokenBalances", []):
        if balance.get("owner") != wallet_address:
            continue

        mint = balance["mint"]
        amount = int(balance["uiTokenAmount"]["amount"])
        changes[mint] = changes.get(mint, 0) - amount

    for balance in meta.get("postTokenBalances", []):
        if balance.get("owner") != wallet_address:
            continue

        mint = balance["mint"]
        amount = int(balance["uiTokenAmount"]["amount"])
        changes[mint] = changes.get(mint, 0) + amount

    return {
        mint: amount
        for mint, amount in changes.items()
        if amount != 0
    }
QUOTE_TOKENS = {
    "So11111111111111111111111111111111111111112",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
}


def detect_possible_buys(transaction, wallet_address):
    changes = get_token_changes(transaction, wallet_address)

    spent_quote = any(
        changes.get(mint, 0) < 0
        for mint in QUOTE_TOKENS
    )

    if not spent_quote and get_native_sol_spent(transaction, wallet_address) == 0:
     return []

    return [
        mint
        for mint, amount in changes.items()
        if amount > 0 and mint not in QUOTE_TOKENS
        ]

def get_native_sol_spent(transaction, wallet_address):
    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return 0

    message = transaction.get("transaction", {}).get("message", {})
    accounts = message.get("accountKeys", [])

    for i, account in enumerate(accounts):
        address = account.get("pubkey") if isinstance(account, dict) else account

        if address != wallet_address:
            continue

        before = meta.get("preBalances", [])
        after = meta.get("postBalances", [])

        if i >= len(before) or i >= len(after):
            return 0

        spent = before[i] - after[i]

        if i == 0:
            spent -= meta.get("fee", 0)

        return max(0, spent)

    return 0
def get_transaction_programs(transaction):
    programs = set()

    message = transaction.get("transaction", {}).get("message", {})
    meta = transaction.get("meta") or {}

    for instruction in message.get("instructions", []):
        program = instruction.get("programId")
        if program:
            programs.add(program)

    for group in meta.get("innerInstructions") or []:
        for instruction in group.get("instructions", []):
            program = instruction.get("programId")
            if program:
                programs.add(program)

    return programs
SWAP_PROGRAMS = {
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "Jupiter",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "PumpSwap",
}


def get_swap_programs(transaction):
    programs = get_transaction_programs(transaction)

    return [
        SWAP_PROGRAMS[program]
        for program in sorted(programs)
        if program in SWAP_PROGRAMS
    ]
def has_pumpswap_buy(transaction):
    import base58
    import hashlib

    program_id = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"

    buy_discriminators = {
        hashlib.sha256(b"global:buy").digest()[:8],
        hashlib.sha256(b"global:buy_exact_quote_in").digest()[:8],
    }

    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return False

    message = transaction.get("transaction", {}).get("message", {})
    instructions = list(message.get("instructions", []))

    for group in meta.get("innerInstructions") or []:
        instructions.extend(group.get("instructions", []))

    for instruction in instructions:
        if instruction.get("programId") != program_id:
            continue

        try:
            data = base58.b58decode(instruction.get("data", ""))

            if data[:8] in buy_discriminators:
                return True

        except (ValueError, TypeError):
            continue

    return False
def detect_pumpswap_candidates(transaction, wallet_address):
    import base58
    import hashlib

    if not has_pumpswap_buy(transaction):
        return []

    candidates = set(
        detect_possible_buys(transaction, wallet_address)
    )

    message = transaction.get("transaction", {}).get("message", {})
    meta = transaction.get("meta") or {}
    instructions = list(message.get("instructions", []))

    for group in meta.get("innerInstructions") or []:
        instructions.extend(group.get("instructions", []))

    buy_ids = {
        hashlib.sha256(b"global:buy").digest()[:8],
        hashlib.sha256(b"global:buy_exact_quote_in").digest()[:8],
    }

    verified = set()

    for instruction in instructions:
        if instruction.get("programId") != "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA":
            continue

        accounts = instruction.get("accounts", [])

        if len(accounts) < 5:
            continue

        try:
            data = base58.b58decode(instruction.get("data", ""))
        except (ValueError, TypeError):
            continue

        if data[:8] not in buy_ids:
            continue

        if accounts[1] != wallet_address:
            continue

        if accounts[4] not in QUOTE_TOKENS:
            continue

        if accounts[3] in candidates:
            verified.add(accounts[3])

    return sorted(verified)
def save_whale_buy(wallet_address, token_address, signature, bought_at):
    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        cursor = conn.execute(
            """
            INSERT INTO whale_buys
            (wallet_address, token_address, signature, bought_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(wallet_address, token_address, signature)
            DO NOTHING
            """,
            (wallet_address, token_address, signature, bought_at)
        )
        return cursor.rowcount == 1
def process_whale_transaction(transaction, wallet_address, signature):
    from datetime import datetime, timezone

    block_time = transaction.get("blockTime")

    if block_time is None:
        return 0

    bought_at = datetime.fromtimestamp(
        block_time, tz=timezone.utc
    ).isoformat()

    candidates = detect_pumpswap_candidates(
        transaction, wallet_address
    )

    saved = 0

    for token_address in candidates:
        if save_whale_buy(
            wallet_address,
            token_address,
            signature,
            bought_at
        ):
            saved += 1

    return saved
def main():
    initialize_whale()
    print("[WHALE] Waiting for verified wallet data.")


if __name__ == "__main__":
    main()
