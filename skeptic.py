"""Persistent reasons why any candidate cannot proceed."""
from contextlib import closing
import sqlite3
import database

QUESTIONS = (
    ("beneficiaries", "Who benefits from a new buyer entering?"),
    ("existing_holders", "Who is already in the token and how concentrated are they?"),
    ("top3_exit", "Can liquidity absorb top-three holders selling?"),
    ("funding_links", "Are key wallets funded by the same source or linked to rugs?"),
    ("exit_evidence", "Is the exit executable and the price/depth evidence current?"),
)


def objections(evidence):
    """Each question needs affirmative data-backed closure, not a guess."""
    return [question for key,question in QUESTIONS
            if not isinstance(evidence.get(key),dict)
            or evidence[key].get("closed") is not True
            or not evidence[key].get("source")]


def main():
    """The current code has no verified evidence provider to close these objections."""
    with closing(sqlite3.connect(database.DB_NAME)) as conn,conn:
        rows=conn.execute("SELECT snapshot_id FROM core_candidates WHERE state='REVIEW'").fetchall()
        open_items=objections({})
        for (snapshot_id,) in rows:
            conn.execute("""
                UPDATE core_candidates SET state='BLOCKED',reason=?,updated_at=CURRENT_TIMESTAMP
                WHERE snapshot_id=? AND state='REVIEW'
            """,("SKEPTIC: "+"; ".join(open_items),snapshot_id))
    return {"reviewed":len(rows),"blocked":len(rows),"reason":"Unanswered evidence checks"}
