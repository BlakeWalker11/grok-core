import sqlite3
from contextlib import closing
from pathlib import Path
from guard import rpc_request
from configuration import db_path

DB_NAME = db_path()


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
    import solana_codec as base58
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
    import solana_codec as base58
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
    import solana_codec as base58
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
    import solana_codec as base58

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
    initialize_transaction_queue()

    with closing(sqlite3.connect(DB_NAME)) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT t.*
            FROM whale_trades t
            LEFT JOIN whale_transaction_queue q
              ON q.wallet_address = t.wallet_address AND q.signature = t.signature
            WHERE t.wallet_address = ?
            ORDER BY julianday(t.traded_at), q.slot, q.transaction_index, t.id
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
def fetch_wallet_signatures(wallet_address, before=None, limit=100):
    if not 1 <= limit <= 1000:
        raise ValueError("Limit must be between 1 and 1000")

    options = {
        "limit": limit,
        "commitment": "finalized"
    }

    if before is not None:
        options["before"] = before

    response = rpc_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getSignaturesForAddress",
        "params": [wallet_address, options]
    }).json()

    if "error" in response:
        raise RuntimeError(str(response["error"]))

    result = response.get("result")

    if not isinstance(result, list):
        raise RuntimeError("Invalid signature response")

    return result
def fetch_wallet_transaction(signature):
    response = rpc_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getTransaction",
        "params": [
            signature,
            {
                "encoding": "jsonParsed",
                "commitment": "finalized",
                "maxSupportedTransactionVersion": 1
            }
        ]
    }).json()

    if "error" in response:
        raise RuntimeError(str(response["error"]))

    result = response.get("result")

    if result is None:
        return None

    if not isinstance(result, dict):
        raise RuntimeError("Invalid transaction response")

    return result
def collect_wallet_signatures(
    wallet_address,
    max_pages=3,
    page_size=100
):
    if max_pages <= 0:
        raise ValueError("Max pages must be positive")

    if not 1 <= page_size <= 1000:
        raise ValueError("Invalid page size")

    signatures = []
    seen = set()
    before = None
    pages_fetched = 0
    history_exhausted = False

    for _ in range(max_pages):
        page = fetch_wallet_signatures(
            wallet_address,
            before=before,
            limit=page_size
        )

        pages_fetched += 1

        if not page:
            history_exhausted = True
            break

        for entry in page:
            signature = entry["signature"]

            if signature in seen:
                raise RuntimeError("Duplicate signature detected")

            seen.add(signature)
            signatures.append(entry)

        before = page[-1]["signature"]

    return {
        "wallet": wallet_address,
        "signatures": signatures,
        "signature_count": len(signatures),
        "pages_fetched": pages_fetched,
        "next_cursor": before,
        "history_exhausted": history_exhausted
    }
def initialize_transaction_queue():
    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_transaction_queue (
                wallet_address TEXT NOT NULL,
                signature TEXT NOT NULL,
                slot INTEGER NOT NULL,
                block_time INTEGER,
                status TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK(status IN (
                        'PENDING',
                        'SAVED',
                        'UNSUPPORTED',
                        'FAILED',
                        'MISSING',
                        'NO_TRADE'
                    )),
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                discovered_at TEXT DEFAULT CURRENT_TIMESTAMP,
                processed_at TEXT,
                PRIMARY KEY (wallet_address, signature)
            )
        """)

        columns = {row[1] for row in conn.execute("PRAGMA table_info(whale_transaction_queue)")}
        if "last_attempt_at" not in columns:
            conn.execute("ALTER TABLE whale_transaction_queue ADD COLUMN last_attempt_at INTEGER")
        if "transaction_index" not in columns:
            conn.execute("ALTER TABLE whale_transaction_queue ADD COLUMN transaction_index INTEGER")
        if "wallet_fee_lamports" not in columns:
            conn.execute("ALTER TABLE whale_transaction_queue ADD COLUMN wallet_fee_lamports INTEGER")
        if "verified_block_time" not in columns:
            conn.execute("ALTER TABLE whale_transaction_queue ADD COLUMN verified_block_time INTEGER")


        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_whale_queue_status
            ON whale_transaction_queue (
                wallet_address,
                status,
                slot
            )
        """)
def enqueue_wallet_signatures(wallet_address, signatures):
    initialize_transaction_queue()

    added = 0

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        for entry in signatures:
            cursor = conn.execute("""
                INSERT INTO whale_transaction_queue (
                    wallet_address,
                    signature,
                    slot,
                    block_time,
                    transaction_index,
                    status
                )
                VALUES (?, ?, ?, ?, ?, 'PENDING')
                ON CONFLICT(wallet_address, signature)
                DO NOTHING
            """, (
                wallet_address,
                entry["signature"],
                entry["slot"],
                entry.get("blockTime"),
                entry.get("transactionIndex")
            ))

            added += cursor.rowcount

    return added
def initialize_wallet_scan_state():
    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_scan_state (
                wallet_address TEXT PRIMARY KEY,
                next_cursor TEXT,
                pages_fetched INTEGER NOT NULL DEFAULT 0,
                signatures_discovered INTEGER NOT NULL DEFAULT 0,
                history_exhausted INTEGER NOT NULL DEFAULT 0
                    CHECK(history_exhausted IN (0, 1)),
                newest_signature TEXT,
                oldest_slot INTEGER,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
def load_wallet_scan_state(wallet_address):
    initialize_wallet_scan_state()

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.row_factory = sqlite3.Row

        conn.execute("""
            INSERT INTO whale_scan_state (wallet_address)
            VALUES (?)
            ON CONFLICT(wallet_address) DO NOTHING
        """, (wallet_address,))

        row = conn.execute("""
            SELECT *
            FROM whale_scan_state
            WHERE wallet_address = ?
        """, (wallet_address,)).fetchone()

        return dict(row)
def save_wallet_signature_page(wallet_address, page, expected_cursor):
    initialize_transaction_queue()
    initialize_wallet_scan_state()

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")

        conn.execute("""
            INSERT INTO whale_scan_state (wallet_address)
            VALUES (?)
            ON CONFLICT(wallet_address) DO NOTHING
        """, (wallet_address,))

        state = conn.execute("""
            SELECT *
            FROM whale_scan_state
            WHERE wallet_address = ?
        """, (wallet_address,)).fetchone()

        if state["next_cursor"] != expected_cursor:
            raise RuntimeError("Checkpoint cursor mismatch")

        if state["history_exhausted"]:
            raise RuntimeError("History already exhausted")

        added = 0

        for entry in page:
            cursor = conn.execute("""
                INSERT INTO whale_transaction_queue (
                    wallet_address,
                    signature,
                    slot,
                    block_time,
                    transaction_index
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(wallet_address, signature)
                DO NOTHING
            """, (
                wallet_address,
                entry["signature"],
                entry["slot"],
                entry.get("blockTime"),
                entry.get("transactionIndex")
            ))

            added += cursor.rowcount

        next_cursor = expected_cursor
        newest_signature = state["newest_signature"]
        oldest_slot = state["oldest_slot"]

        if page:
            next_cursor = page[-1]["signature"]

            if next_cursor == expected_cursor:
                raise RuntimeError("Pagination cursor did not advance")

            if newest_signature is None:
                newest_signature = page[0]["signature"]

            oldest_slot = page[-1]["slot"]

        conn.execute("""
            UPDATE whale_scan_state
            SET next_cursor = ?,
                pages_fetched = pages_fetched + 1,
                signatures_discovered = signatures_discovered + ?,
                history_exhausted = ?,
                newest_signature = ?,
                oldest_slot = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE wallet_address = ?
        """, (
            next_cursor,
            added,
            int(not page),
            newest_signature,
            oldest_slot,
            wallet_address
        ))

        return added
def scan_wallet_history(wallet_address, max_pages=3, page_size=100):
    if max_pages <= 0:
        raise ValueError("Max pages must be positive")

    if not 1 <= page_size <= 1000:
        raise ValueError("Invalid page size")

    pages_scanned = 0
    signatures_added = 0

    for _ in range(max_pages):
        state = load_wallet_scan_state(wallet_address)

        if state["history_exhausted"]:
            break

        cursor = state["next_cursor"]

        page = fetch_wallet_signatures(
            wallet_address,
            before=cursor,
            limit=page_size
        )

        seen = set()
        previous_slot = state["oldest_slot"]

        for entry in page:
            signature = entry["signature"]
            slot = entry["slot"]

            if signature in seen or signature == cursor:
                raise RuntimeError("Duplicate signature detected")

            if previous_slot is not None and slot > previous_slot:
                raise RuntimeError("Invalid slot ordering")

            seen.add(signature)
            previous_slot = slot

        added = save_wallet_signature_page(
            wallet_address,
            page,
            cursor
        )

        signatures_added += added
        pages_scanned += 1

        if not page:
            break

    state = load_wallet_scan_state(wallet_address)

    return {
        "wallet": wallet_address,
        "pages_scanned": pages_scanned,
        "signatures_added": signatures_added,
        "total_signatures": state["signatures_discovered"],
        "next_cursor": state["next_cursor"],
        "history_exhausted": bool(state["history_exhausted"])
    }

def load_pending_transactions(wallet_address, limit=20):
    if not 1 <= limit <= 1000:
        raise ValueError("Invalid transaction limit")

    initialize_transaction_queue()

    with closing(sqlite3.connect(DB_NAME)) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT *
            FROM whale_transaction_queue
            WHERE wallet_address = ?
              AND status = 'PENDING'
            ORDER BY slot ASC, signature ASC
            LIMIT ?
        """, (wallet_address, limit)).fetchall()

        return [dict(row) for row in rows]
def transaction_fee_evidence(transaction, wallet_address):
    """Record only the wallet's verified network fee, not deposits or rent."""
    meta = transaction.get("meta") or {}
    keys = transaction.get("transaction", {}).get("message", {}).get("accountKeys") or []
    accounts = [k.get("pubkey") if isinstance(k, dict) else k for k in keys]
    fee, timestamp = meta.get("fee"), transaction.get("blockTime")
    if (not accounts or wallet_address not in accounts or not accounts[0]
            or type(fee) is not int or not 0 <= fee <= 2**63-1
            or type(timestamp) is not int or not 0 < timestamp <= 2**63-1):
        return None, None
    return (fee if accounts[0] == wallet_address else 0), timestamp


def update_transaction_status(
    wallet_address,
    signature,
    status,
    error=None,
    *, wallet_fee=None, verified_block_time=None
):
    valid_statuses = {
        "PENDING",
        "SAVED",
        "UNSUPPORTED",
        "FAILED",
        "MISSING",
        "NO_TRADE"
    }

    if status not in valid_statuses:
        raise ValueError("Invalid transaction status")

    initialize_transaction_queue()

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        cursor = conn.execute("""
            UPDATE whale_transaction_queue
            SET status = ?,
                attempts = attempts + 1,
                last_attempt_at = unixepoch('now'),
                last_error = ?,
                wallet_fee_lamports = ?,
                verified_block_time = ?,
                processed_at = CASE
                    WHEN ? = 'PENDING' THEN NULL
                    ELSE CURRENT_TIMESTAMP
                END
            WHERE wallet_address = ?
              AND signature = ?
              AND status = 'PENDING'
        """, (
            status,
            error,
            wallet_fee,
            verified_block_time,
            status,
            wallet_address,
            signature
        ))

        return cursor.rowcount == 1
def verify_transaction_identity(transaction, queue_entry):
    if not isinstance(transaction, dict):
        return False

    if transaction.get("slot") != queue_entry["slot"]:
        return False

    signatures = transaction.get(
        "transaction", {}
    ).get("signatures", [])

    if not signatures:
        return False

    if signatures[0] != queue_entry["signature"]:
        return False

    if not isinstance(transaction.get("meta"), dict):
        return False

    return True
def classify_wallet_transaction(transaction, wallet_address):
    if transaction is None:
        return "MISSING", None

    meta = transaction.get("meta")

    if not isinstance(meta, dict):
        return "UNSUPPORTED", None

    if "err" not in meta:
        return "UNSUPPORTED", None

    if meta["err"] is not None:
        return "FAILED", None

    trade = extract_trade_amounts(
        transaction, wallet_address
    )

    if trade is not None:
        if validate_isolated_trade(transaction, trade):
            return "SAVED", trade

    if (
        is_administrative_transaction(
            transaction, wallet_address
        )
        and validate_administrative_token_balances(
            transaction
        )
        and validate_administrative_sol_balances(
            transaction
        )
    ):
        return "NO_TRADE", None

    return "UNSUPPORTED", None
def store_queued_trade(transaction, queue_entry, trade):
    from datetime import datetime, timezone

    wallet = queue_entry["wallet_address"]
    signature = queue_entry["signature"]

    if not verify_transaction_identity(transaction, queue_entry):
        return False

    if trade is None or trade["wallet"] != wallet:
        return False

    if trade != extract_trade_amounts(transaction, wallet):
        return False

    if not validate_isolated_trade(transaction, trade):
        return False

    block_time = transaction.get("blockTime")

    if block_time is None:
        return False

    traded_at = datetime.fromtimestamp(
        block_time, timezone.utc
    ).isoformat()

    fee, verified_time = transaction_fee_evidence(transaction, wallet)
    if fee is None or verified_time is None:
        return False

    initialize_trade_history()
    initialize_transaction_queue()

    with closing(sqlite3.connect(DB_NAME)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute("""
            SELECT status, slot
            FROM whale_transaction_queue
            WHERE wallet_address = ?
              AND signature = ?
        """, (wallet, signature)).fetchone()

        if row is None or row[0] != "PENDING":
            return False

        if row[1] != transaction["slot"]:
            return False

        inserted = conn.execute("""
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
            wallet,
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

        if inserted.rowcount != 1:
            existing = conn.execute("""
                SELECT token_amount_raw,token_decimals,quote_mint,quote_amount_raw,
                       quote_decimals,fee_lamports,traded_at
                FROM whale_trades WHERE wallet_address=? AND token_address=?
                  AND signature=? AND side=?
            """,(wallet,trade["token_mint"],signature,trade["side"])).fetchone()
            expected = (str(trade["token_amount_raw"]),trade["token_decimals"],
                        trade["payment_mint"],str(trade["quote_amount_raw"]),
                        trade["quote_decimals"],fee,traded_at)
            if existing != expected:
                return False

        conn.execute("""
            UPDATE whale_transaction_queue
            SET status = 'SAVED',
                attempts = attempts + 1,
                last_attempt_at = unixepoch('now'),
                last_error = NULL,
                wallet_fee_lamports = ?,
                verified_block_time = ?,
                processed_at = CURRENT_TIMESTAMP
            WHERE wallet_address = ?
              AND signature = ?
        """, (fee, verified_time, wallet, signature))

        return True
def process_queued_transaction(queue_entry):
    wallet = queue_entry["wallet_address"]
    signature = queue_entry["signature"]

    try:
        transaction = fetch_wallet_transaction(signature)
    except Exception as exc:
        update_transaction_status(
            wallet,
            signature,
            "PENDING",
            f"RPC request failed: {type(exc).__name__}"
        )
        return "RETRY"

    if transaction is None:
        # An RPC null response can be temporary. Keep it eligible for a bounded retry.
        update_transaction_status(wallet, signature, "PENDING", "Transaction unavailable")
        return "RETRY"

    if not verify_transaction_identity(
        transaction,
        queue_entry
    ):
        update_transaction_status(
            wallet,
            signature,
            "PENDING",
            "Transaction identity mismatch"
        )
        return "RETRY"

    try:
        status, trade = classify_wallet_transaction(transaction, wallet)
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        status, trade = "UNSUPPORTED", None
    if status == "SAVED":
        try:
            stored = store_queued_trade(
                transaction,
                queue_entry,
                trade
            )
        except sqlite3.Error:
            stored = False

        if stored:
            return "SAVED"

        update_transaction_status(
            wallet,
            signature,
            "PENDING",
            "Validated trade could not be stored"
        )
        return "RETRY"

    fee, verified_time = transaction_fee_evidence(transaction, wallet)
    if update_transaction_status(
        wallet,
        signature,
        status,
        wallet_fee=fee, verified_block_time=verified_time
    ):
        return status

    return "NOT_UPDATED"
def process_wallet_queue(
    wallet_address,
    limit=20,
    max_attempts=3,
    cooldown_seconds=0
):
    if cooldown_seconds < 0:
        raise ValueError("Invalid cooldown")
    if max_attempts <= 0:
        raise ValueError("Invalid retry limit")

    initialize_transaction_queue()

    with closing(sqlite3.connect(DB_NAME)) as conn:
        conn.row_factory = sqlite3.Row

        if not 1 <= limit <= 1000:
            raise ValueError("Invalid batch limit")

        rows = conn.execute("""
            SELECT *
            FROM whale_transaction_queue
            WHERE wallet_address = ?
              AND status = 'PENDING'
              AND attempts < ?
              AND (attempts = 0 OR last_attempt_at IS NULL
                   OR unixepoch('now') - last_attempt_at >= ?)
            ORDER BY attempts ASC, slot ASC, signature ASC
            LIMIT ?
        """, (
            wallet_address,
            max_attempts,
            cooldown_seconds,
            limit
        )).fetchall()

        pending = [dict(row) for row in rows]

    results = {}

    for entry in pending:
        outcome = process_queued_transaction(entry)
        results[outcome] = results.get(outcome, 0) + 1

    with closing(sqlite3.connect(DB_NAME)) as conn:
        exhausted = conn.execute("""
            SELECT COUNT(*)
            FROM whale_transaction_queue
            WHERE wallet_address = ?
              AND status = 'PENDING'
              AND attempts >= ?
        """, (
            wallet_address,
            max_attempts
        )).fetchone()[0]

    return {
        "wallet": wallet_address,
        "processed": len(pending),
        "results": results,
        "retry_exhausted": exhausted
    }
def is_administrative_instruction(instruction):
    import solana_codec as base58

    program = instruction.get("programId")

    if program == "ComputeBudget111111111111111111111111111111":
        return True

    if program == "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA":
        try:
            data = base58.b58decode(
                instruction.get("data", "")
            )
        except (ValueError, TypeError):
            return False

        accounts = instruction.get("accounts", [])

        return (
            data.hex() == "f945a4da9667548a"
            and len(accounts) == 4
            and accounts[2] ==
            "GS4CU59F31iL7aR2Q8zVS8DRrcRnXX1yjQ66TqNVQnaR"
            and accounts[3] == program
        )

    if program in (
        "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
    ):
        parsed = instruction.get("parsed") or {}
        info = parsed.get("info") or {}

        return (
            parsed.get("type") == "closeAccount"
            and all(
                info.get(key)
                for key in ("account", "destination", "owner")
            )
        )

    return False
def is_administrative_transaction(transaction, wallet_address):
    import solana_codec as base58

    if not isinstance(transaction, dict):
        return False

    meta = transaction.get("meta")

    if not isinstance(meta, dict):
        return False

    if "err" not in meta or meta["err"] is not None:
        return False

    instructions = (
        transaction.get("transaction", {})
        .get("message", {})
        .get("instructions", [])
    )

    if not instructions:
        return False

    if not all(
        is_administrative_instruction(i)
        for i in instructions
    ):
        return False

    if get_detailed_token_changes(transaction, wallet_address):
        return False

    inner_groups = meta.get("innerInstructions")

    if inner_groups is None:
        return False

    for group in inner_groups:
        for instruction in group.get("instructions", []):
            if instruction.get("programId") != (
                "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
            ):
                return False

            if instruction.get("accounts") != [
                "GS4CU59F31iL7aR2Q8zVS8DRrcRnXX1yjQ66TqNVQnaR"
            ]:
                return False

            try:
                data = base58.b58decode(
                    instruction.get("data", "")
                )
            except (ValueError, TypeError):
                return False

            if data[:8].hex() != "e445a52e51cb9a1d":
                return False

    return True
def validate_administrative_token_balances(transaction):
    meta = transaction.get("meta") or {}

    pre = meta.get("preTokenBalances")
    post = meta.get("postTokenBalances")

    if not isinstance(pre, list):
        return False

    if not isinstance(post, list):
        return False

    def build_balances(entries):
        balances = {}

        for entry in entries:
            index = entry["accountIndex"]
            mint = entry["mint"]
            amount = int(entry["uiTokenAmount"]["amount"])
            decimals = entry["uiTokenAmount"]["decimals"]
            owner = entry.get("owner")

            if index in balances or amount < 0:
                raise ValueError("Invalid token balance")

            balances[index] = (
                mint, owner, decimals, amount
            )

        return balances

    try:
        before = build_balances(pre)
        after = build_balances(post)

        for index in set(before) | set(after):
            old = before.get(index)
            new = after.get(index)

            if old is None:
                if new[3] != 0:
                    return False

            elif new is None:
                if old[3] != 0:
                    return False

            elif old != new:
                return False

    except (KeyError, TypeError, ValueError):
        return False

    return True
def validate_administrative_sol_balances(transaction):
    try:
        meta = transaction["meta"]
        message = transaction["transaction"]["message"]

        keys = [
            k["pubkey"] if isinstance(k, dict) else k
            for k in message["accountKeys"]
        ]

        pre = meta["preBalances"]
        post = meta["postBalances"]
        fee = meta["fee"]

        if not keys or len(set(keys)) != len(keys):
            return False

        if len(keys) != len(pre) or len(keys) != len(post):
            return False

        if type(fee) is not int or fee < 0:
            return False

        if any(
            type(v) is not int or v < 0
            for v in pre + post
        ):
            return False

        before = dict(zip(keys, pre))
        after = dict(zip(keys, post))

        expected = {key: 0 for key in keys}
        expected[keys[0]] -= fee

        closed = set()

        for instruction in message["instructions"]:
            if not is_administrative_instruction(instruction):
                return False

            program = instruction["programId"]

            if program == "ComputeBudget111111111111111111111111111111":
                continue

            if program == "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA":
                destination = instruction["accounts"][0]
                account = instruction["accounts"][1]

            else:
                info = instruction["parsed"]["info"]
                account = info["account"]
                destination = info["destination"]

            if account == destination:
                return False

            if account in closed:
                return False

            if account not in before or destination not in before:
                return False

            if after[account] != 0:
                return False

            amount = before[account]

            if amount <= 0:
                return False

            expected[account] -= amount
            expected[destination] += amount

            closed.add(account)

        if not closed:
            return False

        return all(
            after[key] - before[key] == expected[key]
            for key in keys
        )

    except (KeyError, TypeError, ValueError, IndexError):
        return False
def main():
    import whale_monitor
    whale_monitor.main()


if __name__ == "__main__":
    main()
