"""Execution boundary. Production order submission intentionally does not exist."""
from paper import enter as simulate_entry

def main():
    return {"mode":"DISABLED","reason":"No live transaction submission; paper engine is offline only"}
