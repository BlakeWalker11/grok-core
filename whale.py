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

    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return []

    candidates = set(
        detect_possible_buys(transaction, wallet_address)
    )

    message = transaction.get("transaction", {}).get("message", {})
    instructions = list(message.get("instructions", []))

    for group in meta.get("innerInstructions") or []:
        instructions.extend(group.get("instructions", []))

    buy_ids = {
        hashlib.sha256(b"global:buy").digest()[:8],
        hashlib.sha256(b"global:buy_exact_quote_in").digest()[:8],
    }

    sell_id = hashlib.sha256(b"global:sell").digest()[:8]

    verified = set()

    for instruction in instructions:
        if instruction.get("programId") != "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA":
            continue

        accounts = instruction.get("accounts", [])

        if len(accounts) < 5:
            continue

        if accounts[1] != wallet_address:
            continue

        try:
            data = base58.b58decode(instruction.get("data", ""))
        except (ValueError, TypeError):
            continue

        discriminator = data[:8]
        base_mint = accounts[3]
        quote_mint = accounts[4]

        if discriminator in buy_ids:
            if quote_mint in QUOTE_TOKENS:
                if base_mint in candidates:
                    verified.add(base_mint)

        elif discriminator == sell_id:
            if base_mint in QUOTE_TOKENS:
                if quote_mint in candidates:
                    verified.add(quote_mint)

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
def initialize_trade_history():
    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                wallet_address TEXT NOT NULL,
                token_address TEXT NOT NULL,
                signature TEXT NOT NULL,
                side TEXT NOT NULL CHECK(side IN ('BUY', 'SELL')),
                token_amount_raw TEXT NOT NULL,
                token_decimals INTEGER NOT NULL,
                quote_mint TEXT NOT NULL,
                quote_amount_raw TEXT NOT NULL,
                quote_decimals INTEGER NOT NULL,
                fee_lamports INTEGER NOT NULL DEFAULT 0,
                traded_at TEXT NOT NULL,
                UNIQUE(wallet_address, token_address, signature, side)
            )
        """)
def get_detailed_token_changes(transaction, wallet_address):
    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return {}

    changes = {}

    for direction, balances in [
        (-1, meta.get("preTokenBalances", [])),
        (1, meta.get("postTokenBalances", []))
    ]:
        for balance in balances:
            if balance.get("owner") != wallet_address:
                continue

            mint = balance["mint"]
            token = balance["uiTokenAmount"]

            if mint not in changes:
                changes[mint] = {
                    "amount": 0,
                    "decimals": token["decimals"]
                }

            changes[mint]["amount"] += (
                direction * int(token["amount"])
            )

    return {
        mint: data
        for mint, data in changes.items()
        if data["amount"] != 0
    }
def get_quote_transfers(transaction, wallet_address, quote_account, quote_mint):
    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return 0

    total = 0

    for group in meta.get("innerInstructions") or []:
        for instruction in group.get("instructions", []):
            parsed = instruction.get("parsed") or {}

            if parsed.get("type") != "transferChecked":
                continue

            info = parsed.get("info", {})

            if info.get("mint") != quote_mint:
                continue

            if info.get("source") != quote_account:
                continue

            if info.get("authority") != wallet_address:
                continue

            total += int(info["tokenAmount"]["amount"])

    return total
def get_quote_received(transaction, quote_account, quote_mint):
    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return 0

    total = 0

    for group in meta.get("innerInstructions") or []:
        for instruction in group.get("instructions", []):
            parsed = instruction.get("parsed") or {}

            if parsed.get("type") != "transferChecked":
                continue

            info = parsed.get("info", {})

            if info.get("mint") != quote_mint:
                continue

            if info.get("destination") != quote_account:
                continue

            total += int(info["tokenAmount"]["amount"])

    return total
def classify_pumpswap_trade(base_mint, quote_mint, instruction_name):
    if instruction_name not in ("buy", "buy_exact_quote_in", "sell"):
        return None

    is_buy = instruction_name != "sell"

    if quote_mint in QUOTE_TOKENS and base_mint not in QUOTE_TOKENS:
        return {
            "side": "BUY" if is_buy else "SELL",
            "token_mint": base_mint,
            "payment_mint": quote_mint,
            "token_account_index": 5,
            "payment_account_index": 6
        }

    if base_mint in QUOTE_TOKENS and quote_mint not in QUOTE_TOKENS:
        return {
            "side": "SELL" if is_buy else "BUY",
            "token_mint": quote_mint,
            "payment_mint": base_mint,
            "token_account_index": 6,
            "payment_account_index": 5
        }

    return None
def get_pumpswap_trades(transaction, wallet_address):
    import base58
    import hashlib

    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return []

    program_id = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"

    discriminators = {
        hashlib.sha256(("global:" + name).encode()).digest()[:8]: name
        for name in ("buy", "buy_exact_quote_in", "sell")
    }

    message = transaction.get("transaction", {}).get("message", {})
    instructions = list(message.get("instructions", []))

    for group in meta.get("innerInstructions") or []:
        instructions.extend(group.get("instructions", []))

    trades = []

    for instruction in instructions:
        if instruction.get("programId") != program_id:
            continue

        accounts = instruction.get("accounts", [])

        if len(accounts) < 9 or accounts[1] != wallet_address:
            continue

        try:
            data = base58.b58decode(instruction.get("data", ""))
        except (ValueError, TypeError):
            continue

        name = discriminators.get(data[:8])

        if name is None:
            continue

        trade = classify_pumpswap_trade(
            accounts[3], accounts[4], name
        )

        if trade is None:
            continue

        trade["wallet"] = wallet_address
        trade["pool"] = accounts[0]
        trade["instruction"] = name
        trade["token_account"] = accounts[trade["token_account_index"]]
        trade["payment_account"] = accounts[trade["payment_account_index"]]

        trades.append(trade)

    return trades
def extract_trade_amounts(transaction, wallet_address):
    trades = get_pumpswap_trades(transaction, wallet_address)

    if len(trades) != 1:
        return None

    trade = trades[0]

    changes = get_detailed_token_changes(
        transaction, wallet_address
    )

    token = changes.get(trade["token_mint"])

    if token is None:
        return None

    if trade["side"] == "BUY":
        if token["amount"] <= 0:
            return None

        payment = get_quote_transfers(
            transaction,
            wallet_address,
            trade["payment_account"],
            trade["payment_mint"]
        )

    else:
        if token["amount"] >= 0:
            return None

        payment = get_quote_received(
            transaction,
            trade["payment_account"],
            trade["payment_mint"]
        )

    if payment <= 0:
        return None

    trade["token_amount_raw"] = abs(token["amount"])
    trade["token_decimals"] = token["decimals"]
    trade["quote_amount_raw"] = payment
    trade["quote_decimals"] = (
        9 if trade["payment_mint"] ==
        "So11111111111111111111111111111111111111112"
        else 6
    )

    return trade
def get_wallet_network_fee(transaction, wallet_address):
    meta = transaction.get("meta") or {}

    message = transaction.get("transaction", {}).get("message", {})
    accounts = message.get("accountKeys", [])

    if not accounts:
        return 0

    payer = accounts[0]

    if isinstance(payer, dict):
        payer = payer.get("pubkey")

    if payer != wallet_address:
        return 0

    return int(meta.get("fee", 0))
def get_account_transfers(transaction, account, mint):
    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return None

    incoming = 0
    outgoing = 0

    message = transaction.get("transaction", {}).get("message", {})
    instructions = list(message.get("instructions", []))

    for group in meta.get("innerInstructions") or []:
        instructions.extend(group.get("instructions", []))

    for instruction in instructions:
        if instruction.get("programId") not in (
            "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
            "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
        ):
            continue

        parsed = instruction.get("parsed") or {}
        info = parsed.get("info", {})

        source = info.get("source")
        destination = info.get("destination")

        if account not in (source, destination):
            continue

        if parsed.get("type") == "transfer":
            return None

        if parsed.get("type") != "transferChecked":
            continue

        if info.get("mint") != mint:
            return None

        amount = int(info["tokenAmount"]["amount"])

        if source == account:
            outgoing += amount

        if destination == account:
            incoming += amount

    return {
        "incoming": incoming,
        "outgoing": outgoing,
        "net": incoming - outgoing
    }
def validate_trade_amounts(transaction, trade):
    if trade is None:
        return False

    token = get_account_transfers(
        transaction,
        trade["token_account"],
        trade["token_mint"]
    )

    payment = get_account_transfers(
        transaction,
        trade["payment_account"],
        trade["payment_mint"]
    )

    if token is None or payment is None:
        return False

    token_amount = trade["token_amount_raw"]
    quote_amount = trade["quote_amount_raw"]

    if token_amount <= 0 or quote_amount <= 0:
        return False

    if trade["side"] == "BUY":
        return (
            token["incoming"] == token_amount
            and token["outgoing"] == 0
            and payment["outgoing"] == quote_amount
            and payment["incoming"] == 0
        )

    if trade["side"] == "SELL":
        return (
            token["outgoing"] == token_amount
            and token["incoming"] == 0
            and payment["incoming"] == quote_amount
            and payment["outgoing"] == 0
        )

    return False
def get_isolated_swap_instructions(transaction, wallet_address):
    import base58

    program_id = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
    event_authority = "GS4CU59F31iL7aR2Q8zVS8DRrcRnXX1yjQ66TqNVQnaR"

    swap_ids = {
        "66063d1201daebea",
        "c62e1552b4d9e870",
        "33e685a4017f83ad"
    }

    meta = transaction.get("meta") or {}

    if meta.get("err") is not None:
        return None

    message = transaction.get("transaction", {}).get("message", {})
    outer = message.get("instructions", [])
    groups = meta.get("innerInstructions") or []

    matches = []

    for index, instruction in enumerate(outer):
        if instruction.get("programId") != program_id:
            continue

        accounts = instruction.get("accounts", [])

        if len(accounts) < 9:
            return None

        try:
            data = base58.b58decode(instruction.get("data", ""))
        except (ValueError, TypeError):
            return None

        if data[:8].hex() not in swap_ids:
            return None

        if accounts[1] == wallet_address:
            matches.append(index)

    if len(matches) != 1:
        return None

    target_index = matches[0]
    isolated = None

    for group in groups:
        instructions = group.get("instructions", [])

        for instruction in instructions:
            if instruction.get("programId") != program_id:
                continue

            try:
                data = base58.b58decode(instruction.get("data", ""))
            except (ValueError, TypeError):
                return None

            if data[:8].hex() != "e445a52e51cb9a1d":
                return None

            if instruction.get("accounts") != [event_authority]:
                return None

        if group.get("index") == target_index:
            isolated = instructions

    return isolated
def validate_isolated_trade(transaction, trade):
    if trade is None:
        return False

    if not validate_trade_amounts(transaction, trade):
        return False

    instructions = get_isolated_swap_instructions(
        transaction,
        trade["wallet"]
    )

    if not instructions:
        return False

    isolated_transaction = {
        "meta": {
            "err": None,
            "innerInstructions": [
                {"instructions": instructions}
            ]
        },
        "transaction": {
            "message": {
                "instructions": []
            }
        }
    }

    return validate_trade_amounts(
        isolated_transaction,
        trade
    )
def save_whale_trade(transaction, wallet_address, signature):
    from datetime import datetime, timezone

    trade = extract_trade_amounts(
        transaction,
        wallet_address
    )

    if not validate_isolated_trade(transaction, trade):
        return False

    block_time = transaction.get("blockTime")

    if block_time is None:
        return False

    traded_at = datetime.fromtimestamp(
        block_time,
        tz=timezone.utc
    ).isoformat()

    fee = get_wallet_network_fee(
        transaction,
        wallet_address
    )

    initialize_trade_history()

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        cursor = conn.execute("""
            INSERT INTO whale_trades (
                wallet_address,
                token_address,
                signature,
                side,
                token_amount_raw,
                token_decimals,
                quote_mint,
                quote_amount_raw,
                quote_decimals,
                fee_lamports,
                traded_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(
                wallet_address,
                token_address,
                signature,
                side
            ) DO NOTHING
        """, (
            wallet_address,
            trade["token_mint"],
            signature,
            trade["side"],
            str(trade["token_amount_raw"]),
            trade["token_decimals"],
            trade["payment_mint"],
            str(trade["quote_amount_raw"]),
            trade["quote_decimals"],
            fee,
            traded_at
        ))

        return cursor.rowcount == 1
def consume_fifo_lots(lots, quantity):
    from fractions import Fraction

    quantity = int(quantity)

    if quantity <= 0:
        return None

    available = sum(lot["quantity"] for lot in lots)

    if available < quantity:
        return None

    remaining = quantity
    total_cost = Fraction(0)

    while remaining > 0:
        lot = lots[0]

        used = min(remaining, lot["quantity"])

        cost = (
            Fraction(lot["cost"])
            * used
            / lot["quantity"]
        )

        total_cost += cost

        lot["quantity"] -= used
        lot["cost"] -= cost

        remaining -= used

        if lot["quantity"] == 0:
            lots.pop(0)

    return total_cost
def apply_sol_trade(lots, trade):
    from fractions import Fraction

    sol_mint = "So11111111111111111111111111111111111111112"

    if trade["quote_mint"] != sol_mint:
        return None

    if trade["quote_decimals"] != 9:
        return None

    quantity = int(trade["token_amount_raw"])
    payment = int(trade["quote_amount_raw"])
    fee = int(trade["fee_lamports"])

    if quantity <= 0 or payment <= 0 or fee < 0:
        return None

    if trade["side"] == "BUY":
        lots.append({
            "quantity": quantity,
            "cost": Fraction(payment + fee)
        })

        return {
            "side": "BUY",
            "realized_pnl": Fraction(0)
        }

    if trade["side"] == "SELL":
        cost = consume_fifo_lots(lots, quantity)

        if cost is None:
            return None

        profit = Fraction(payment - fee) - cost

        return {
            "side": "SELL",
            "cost_basis": cost,
            "realized_pnl": profit
        }

    return None
def load_wallet_trades(wallet_address):
    initialize_trade_history()

    with closing(sqlite3.connect(DB_NAME)) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT *
            FROM whale_trades
            WHERE wallet_address = ?
            ORDER BY traded_at ASC, id ASC
        """, (wallet_address,)).fetchall()

        return [dict(row) for row in rows]
def calculate_wallet_pnl(wallet_address):
    from fractions import Fraction

    trades = load_wallet_trades(wallet_address)

    inventories = {}
    blocked_tokens = set()

    total_pnl = Fraction(0)
    winning_sales = 0
    losing_sales = 0
    completed_sales = 0
    skipped_trades = 0

    for trade in trades:
        token = trade["token_address"]

        if token in blocked_tokens:
            skipped_trades += 1
            continue

        lots = inventories.setdefault(token, [])

        result = apply_sol_trade(lots, trade)

        if result is None:
            blocked_tokens.add(token)
            skipped_trades += 1
            continue

        if result["side"] == "SELL":
            profit = result["realized_pnl"]

            total_pnl += profit
            completed_sales += 1

            if profit > 0:
                winning_sales += 1
            elif profit < 0:
                losing_sales += 1

    return {
        "wallet": wallet_address,
        "realized_pnl_lamports": total_pnl,
        "realized_pnl_sol": float(total_pnl / 1000000000),
        "completed_sales": completed_sales,
        "winning_sales": winning_sales,
        "losing_sales": losing_sales,
        "skipped_trades": skipped_trades,
        "blocked_tokens": sorted(blocked_tokens),
        "history_complete": False
    }
def get_pnl_window(days=30):
    from datetime import datetime, timezone, timedelta

    if days <= 0:
        raise ValueError("Days must be positive")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)

    return cutoff, now
def calculate_wallet_pnl_30d(wallet_address):
    from datetime import datetime
    from fractions import Fraction

    cutoff, now = get_pnl_window(30)

    trades = load_wallet_trades(wallet_address)

    inventories = {}
    blocked_tokens = set()

    total_pnl = Fraction(0)
    winning_sales = 0
    losing_sales = 0
    completed_sales = 0
    skipped_trades = 0

    for trade in trades:
        traded_at = datetime.fromisoformat(trade["traded_at"])

        if traded_at > now:
            continue

        token = trade["token_address"]

        if token in blocked_tokens:
            skipped_trades += 1
            continue

        lots = inventories.setdefault(token, [])

        result = apply_sol_trade(lots, trade)

        if result is None:
            blocked_tokens.add(token)
            skipped_trades += 1
            continue

        if traded_at < cutoff:
            continue

        if result["side"] == "SELL":
            profit = result["realized_pnl"]

            total_pnl += profit
            completed_sales += 1

            if profit > 0:
                winning_sales += 1
            elif profit < 0:
                losing_sales += 1

    return {
        "wallet": wallet_address,
        "window_days": 30,
        "window_start": cutoff.isoformat(),
        "window_end": now.isoformat(),
        "realized_pnl_lamports": total_pnl,
        "realized_pnl_sol": float(total_pnl / 1000000000),
        "completed_sales": completed_sales,
        "winning_sales": winning_sales,
        "losing_sales": losing_sales,
        "skipped_trades": skipped_trades,
        "blocked_tokens": sorted(blocked_tokens),
        "history_complete": False
    }
def main():
    initialize_whale()
    print("[WHALE] Waiting for verified wallet data.")


if __name__ == "__main__":
    main()
