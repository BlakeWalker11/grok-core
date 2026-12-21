import json
from urllib.request import urlopen, Request

def discover_tokens():
    url = "https://api.dexscreener.com/token-profiles/latest/v1"

    request = Request(url, headers={"User-Agent": "GrokCore/0.1"})

    with urlopen(request, timeout=15) as response:
        tokens = json.load(response)

    return [
        token for token in tokens
        if token.get("chainId") == "solana"
    ]

def main():
    print("[SCOUT] Scanning Solana tokens...")

    try:
        tokens = discover_tokens()

        print(f"[SCOUT] Found {len(tokens)} token profiles")

        for token in tokens[:20]:
            print("-" * 50)
            print("Address:", token.get("tokenAddress"))
            print("URL:", token.get("url"))

    except Exception as error:
        print(f"[SCOUT] Error: {error}")

if __name__ == "__main__":
    main()
    