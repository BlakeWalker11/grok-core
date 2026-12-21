"""Offline exits; real transfers and private keys are intentionally unsupported."""
from paper import mark as simulate_mark, kill as simulate_kill

def main():
    return {"mode":"PAPER_ONLY","reason":"No live holdings or transfers; strict paper ledger is opt-in"}
