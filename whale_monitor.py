"""Bounded, resumable watchlist monitoring. Observations are not verified whales."""
from contextlib import closing
import sqlite3
from datetime import datetime, timezone
import whale
from solana_codec import is_pubkey

MAX_WATCHED = 60
WINDOW_SECONDS = 600


def connect():
    conn = sqlite3.connect(whale.DB_NAME, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def initialize():
    whale.initialize_transaction_queue()
    whale.initialize_wallet_scan_state()
    whale.initialize_trade_history()
    with closing(connect()) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_watchlist (
                address TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                source TEXT NOT NULL,
                added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_checked INTEGER,
                last_error TEXT,
                head TEXT,
                sync_head TEXT,
                sync_before TEXT,
                gap_detected INTEGER NOT NULL DEFAULT 0 CHECK(gap_detected IN (0,1))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS whale_observations (
                token_address TEXT PRIMARY KEY,
                wallet_count INTEGER NOT NULL CHECK(wallet_count >= 3),
                latest_buy_at TEXT NOT NULL,
                observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)


def watch(address, source="manual"):
    if not is_pubkey(address):
        raise ValueError("Expected a valid Solana public wallet address")
    if source not in ("manual", "sample"):
        raise ValueError("Unknown watchlist source")
    initialize()
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("SELECT enabled FROM whale_watchlist WHERE address=?", (address,)).fetchone()
        if current and current["enabled"]:
            return False
        count = conn.execute("SELECT COUNT(*) FROM whale_watchlist WHERE enabled=1").fetchone()[0]
        if count >= MAX_WATCHED:
            raise ValueError("Watchlist is full")
        conn.execute("""
            INSERT INTO whale_watchlist(address, source) VALUES (?, ?)
            ON CONFLICT(address) DO UPDATE SET enabled=1, source=excluded.source
        """, (address, source))
        return True


def unwatch(address):
    initialize()
    with closing(connect()) as conn, conn:
        return conn.execute("UPDATE whale_watchlist SET enabled=0 WHERE address=? AND enabled=1", (address,)).rowcount == 1


def reset_retries(address):
    """Explicit operator retry, keeping stored trades and completed rows intact."""
    initialize()
    with closing(connect()) as conn, conn:
        return conn.execute("""
            UPDATE whale_transaction_queue
            SET status='PENDING', attempts=0, last_error=NULL,
                last_attempt_at=NULL, processed_at=NULL
            WHERE wallet_address=? AND (status='MISSING' OR (status='PENDING' AND attempts>=3))
        """, (address,)).rowcount


def _row(address):
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM whale_watchlist WHERE address=? AND enabled=1", (address,)).fetchone()
    if row is None:
        raise ValueError("Wallet is not enabled")
    return dict(row)


def _check_page(page, before):
    if not isinstance(page, list):
        raise ValueError("Invalid signature page")
    seen = set()
    previous_slot = None
    for item in page:
        sig, slot = item["signature"], item["slot"]
        if not isinstance(sig, str) or not sig or sig == before or sig in seen:
            raise ValueError("Invalid signature page cursor")
        if type(slot) is not int or slot < 0 or (previous_slot is not None and slot > previous_slot):
            raise ValueError("Invalid signature page order")
        seen.add(sig)
        previous_slot = slot


def sync_recent(address, max_pages=2, page_size=20):
    """Queue new signatures, advancing the head only after finding the old head.

    A gap is never silently skipped. Unfinished pagination persists across restarts.
    First poll establishes the initial head; the historical scanner independently
    covers earlier signatures.
    """
    if not 1 <= max_pages <= 20 or not 1 <= page_size <= 1000:
        raise ValueError("Invalid sync limits")
    initialize()
    added, pages = 0, 0
    for _ in range(max_pages):
        state = _row(address)
        if state["gap_detected"]:
            return {"added": added, "pages": pages, "complete": False, "gap": True}
        before = state["sync_before"]
        page = whale.fetch_wallet_signatures(address, before=before, limit=page_size)
        _check_page(page, before)
        pages += 1
        head = state["head"]
        target = state["sync_head"] or (page[0]["signature"] if page else None)

        if head is None:  # First observation, with no prior high-water mark.
            entries = page
            done = True
            gap = False
        else:
            entries = []
            done = False
            for item in page:
                if item["signature"] == head:
                    done = True
                    break
                entries.append(item)
            gap = not page and not done

        with closing(connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actual = conn.execute("SELECT head,sync_head,sync_before,gap_detected,enabled FROM whale_watchlist WHERE address=?", (address,)).fetchone()
            if not actual or not actual["enabled"] or any(actual[k] != state[k] for k in ("head","sync_head","sync_before","gap_detected")):
                raise RuntimeError("Concurrent wallet checkpoint change")
            for item in entries:
                added += conn.execute("""
                    INSERT INTO whale_transaction_queue(wallet_address,signature,slot,block_time,transaction_index)
                    VALUES (?,?,?,?,?)
                    ON CONFLICT(wallet_address,signature) DO NOTHING
                """, (address,item["signature"],item["slot"],item.get("blockTime"),item.get("transactionIndex"))).rowcount
            if done:
                conn.execute("""
                    UPDATE whale_watchlist SET head=?,sync_head=NULL,sync_before=NULL
                    WHERE address=?
                """, (target or head,address))
            elif gap:
                conn.execute("UPDATE whale_watchlist SET gap_detected=1 WHERE address=?", (address,))
            else:
                conn.execute("""
                    UPDATE whale_watchlist SET sync_head=?,sync_before=? WHERE address=?
                """, (target,page[-1]["signature"],address))
        if done or gap:
            return {"added": added, "pages": pages, "complete": done, "gap": gap}
    return {"added": added, "pages": pages, "complete": False, "gap": False}


def refresh_observations():
    """Current, distinct *watchlist* buyers. Never count unverified wallets as qualified."""
    initialize()
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM whale_observations")
        rows = conn.execute("""
            SELECT t.token_address, COUNT(DISTINCT t.wallet_address) AS wallet_count,
                   MAX(t.traded_at) AS latest_buy_at
            FROM whale_trades t
            JOIN whale_watchlist w ON w.address=t.wallet_address AND w.enabled=1
            JOIN whale_transaction_queue q ON q.wallet_address=t.wallet_address
                 AND q.signature=t.signature AND q.status='SAVED'
            WHERE t.side='BUY'
              AND unixepoch(t.traded_at) BETWEEN unixepoch('now')-? AND unixepoch('now')
            GROUP BY t.token_address
            HAVING COUNT(DISTINCT t.wallet_address)>=3
        """, (WINDOW_SECONDS,)).fetchall()
        for row in rows:
            conn.execute("""
                INSERT INTO whale_observations(token_address,wallet_count,latest_buy_at)
                VALUES (?,?,?)
            """, tuple(row))
        return [dict(row) for row in rows]


def discover_sample(max_wallets=2, signature_limit=5):
    """Sample direct, validated PumpSwap buys from one recent observed pool.

    This is discovery only, not a ranking or a profitability claim. No wallet
    is added to the qualified-whale table.
    """
    if not 1 <= max_wallets <= 10 or not 1 <= signature_limit <= 20:
        raise ValueError("Invalid discovery limits")
    initialize()
    with closing(connect()) as conn:
        pair = conn.execute("""
            SELECT pair_address FROM token_snapshots
            WHERE dex_id='pumpswap' AND pair_address IS NOT NULL
              AND scanned_at>=datetime('now','-5 minutes')
            ORDER BY id DESC LIMIT 1
        """).fetchone()
        count = conn.execute("SELECT COUNT(*) FROM whale_watchlist WHERE enabled=1").fetchone()[0]
    if not pair or count >= MAX_WATCHED:
        return 0
    added = 0
    for item in whale.fetch_wallet_signatures(pair[0], limit=signature_limit):
        if item.get("err") is not None:
            continue
        transaction = whale.fetch_wallet_transaction(item["signature"])
        if not whale.verify_transaction_identity(transaction, item):
            continue
        message = transaction.get("transaction", {}).get("message", {})
        for inst in message.get("instructions", []):
            accounts = inst.get("accounts", [])
            if (inst.get("programId") != "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
                    or len(accounts) < 9 or accounts[0] != pair[0]):
                continue
            address = accounts[1]
            if not is_pubkey(address):
                continue
            status, trade = whale.classify_wallet_transaction(transaction, address)
            if status == "SAVED" and trade["side"] == "BUY":
                # Do not re-enable wallets that an operator has disabled.
                with closing(connect()) as conn:
                    exists = conn.execute("SELECT 1 FROM whale_watchlist WHERE address=?", (address,)).fetchone()
                if not exists and watch(address, "sample"):
                    added += 1
                    if added >= min(max_wallets, MAX_WATCHED-count):
                        return added
    return added


def run_cycle(max_wallets=2, page_size=20, transaction_limit=10, discover=False):
    """Round-robin bounded workload, isolated wallet failures."""
    if not 1 <= max_wallets <= MAX_WATCHED:
        raise ValueError("Invalid wallet cycle limit")
    initialize()
    sampled = discover_sample() if discover else 0
    with closing(connect()) as conn:
        wallets = conn.execute("""
            SELECT address FROM whale_watchlist WHERE enabled=1
            ORDER BY COALESCE(last_checked,0),address LIMIT ?
        """, (max_wallets,)).fetchall()
    reports = []
    for row in wallets:
        address = row[0]
        error = None
        try:
            recent = sync_recent(address, max_pages=1, page_size=page_size)
            history = whale.scan_wallet_history(address, max_pages=1, page_size=page_size)
            batch = whale.process_wallet_queue(address, limit=transaction_limit, cooldown_seconds=60)
            reports.append({"address": address, "recent": recent, "history": history, "queue": batch})
        except Exception as exc:
            error = type(exc).__name__  # Never persist API URLs, keys, or exception payloads.
            reports.append({"address":address,"error":error})
        finally:
            with closing(connect()) as conn, conn:
                conn.execute("UPDATE whale_watchlist SET last_checked=unixepoch('now'),last_error=? WHERE address=?", (error,address))
    return {"sampled":sampled, "wallets":reports, "observations":refresh_observations(),
            "qualified_whales":0, "qualification":"not implemented; incomplete wallet PnL cannot qualify"}


def wallet_report(address):
    initialize()
    with closing(connect()) as conn:
        counts = dict(conn.execute("""
            SELECT status,COUNT(*) FROM whale_transaction_queue WHERE wallet_address=? GROUP BY status
        """, (address,)).fetchall())
        ambiguous = conn.execute("""
            SELECT COUNT(*) FROM (
                SELECT q.slot,t.token_address
                FROM whale_trades t LEFT JOIN whale_transaction_queue q
                ON t.wallet_address=q.wallet_address AND t.signature=q.signature
                WHERE t.wallet_address=? GROUP BY q.slot,t.token_address
                HAVING COUNT(*)>1 AND (q.slot IS NULL OR COUNT(q.transaction_index)<COUNT(*)
                    OR COUNT(DISTINCT q.transaction_index)<COUNT(*))
            )
        """, (address,)).fetchone()[0]
    # A SOL-only partial estimate is not complete lifetime or dollar PnL.
    result = whale.calculate_wallet_pnl_30d(address) if not ambiguous else None
    return {"wallet":address,"queue":counts,"ambiguous_same_slot_groups":ambiguous,
            "partial_sol_pnl":result,"history_complete":False,"qualified":False,
            "note":"Unsupported transactions, missing cost basis, non-SOL trades and other fees may make PnL incomplete."}


def status():
    initialize()
    with closing(connect()) as conn:
        wallets = [dict(row) for row in conn.execute("""
            SELECT address,enabled,source,last_checked,last_error,gap_detected,
                   sync_before IS NOT NULL AS catching_up FROM whale_watchlist ORDER BY address
        """)]
        counts = dict(conn.execute("SELECT status, COUNT(*) FROM whale_transaction_queue GROUP BY status"))
        observations = [dict(r) for r in conn.execute("""
            SELECT * FROM whale_observations
            WHERE unixepoch(latest_buy_at) BETWEEN unixepoch('now')-? AND unixepoch('now')
        """,(WINDOW_SECONDS,))]
    return {"wallets":wallets,"queue":counts,"observations":observations,
            "qualified_whales":0,"live_trading":False}


def main():
    return run_cycle()
