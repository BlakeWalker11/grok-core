import json
from urllib.request import urlopen

def get_solana_price():
    url = (
        "https://api.coingecko.com/api/v3/simple/price"
        "?ids=solana&vs_currencies=usd"
    )
    with urlopen(url, timeout=15) as response:
        data = json.load(response)
    return data["solana"]["usd"]

def main():
    print("Grok Core - Market Monitor")
    try:
        price = get_solana_price()
        print(f"SOL Price: ${price:,.2f}")
    except Exception as error:
        print(f"Market data unavailable: {error}")

if __name__ == "__main__":
    main()
