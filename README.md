# Grok Core

Python / SQLite Solana market research service. **Monitoring only. No live
orders, signatures, transfers, or wallet-secret handling are implemented.**

## Run locally

Install Python 3.12+, then in the project directory:

```text
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python main.py --status
python main.py --once
python main.py
```

The status command and offline tests require no API credentials. Network
scanning requires your existing `.env` with `HELIUS_API_KEY` set locally.
Never commit credentials, private keys, or the SQLite database. Press Ctrl+C
to stop the monitoring loop. A single cycle is bounded by candidate and wallet
counts, but requests/retries may take longer than the nominal interval.

Optional watchlist commands (public addresses only):

```text
python main.py --watch PUBLIC_WALLET_ADDRESS
python main.py --wallet-report PUBLIC_WALLET_ADDRESS
python main.py --unwatch PUBLIC_WALLET_ADDRESS
python main.py --retry PUBLIC_WALLET_ADDRESS
python main.py --discover
python main.py --kill
```

`--discover` samples a few validated direct PumpSwap purchases from recent
candidate pools; it may consume additional RPC quota. It **does not identify
the best 60 wallets or qualify any wallet**. The bounded watchlist records
research observations, and three distinct recent tracked buyers can be
reported, but these are not qualified WHALE clusters. A missing historical
signature anchor is flagged as a gap rather than ignored. Disable discovery
by omitting the flag. The local kill command persists a veto. Live execution
cannot be enabled by changing the veto.

## Implementation and remaining work

| Agent | Current state |
|---|---|
| SCOUT | DexScreener snapshot discovery; 5-minute USD-volume / hourly mean spike, durable queue (120); new-pool feed and true reserve additions not verified. |
| GUARD | Existing mint, holders and PumpSwap diagnostic checks, 14-check fail-closed policy. Unverified checks (including dated liquidity lock, sell simulation/tax, funding provenance, bundled launch, copycat) block entry. Stage-1 liquidity baseline. No assurance of token safety. |
| WHALE | Validated single direct PumpSwap trades, resumable backward and forward scans, bounded retries, queue and observation counts. Partial SOL FIFO estimates only. Need complete history/cost basis, ordering, USD conversion, other venues and rug-link evidence to qualify or rank wallets. |
| PULSE | Evidence filter; score unknown until verified social feed and normalization are defined. |
| SKEPTIC | Five evidence-based objection categories; unknown evidence blocks candidates. |
| SNIPER | Disabled live execution; pure entry policy and offline paper simulator. |
| BANKER | Offline simulation of tier exits, stop-to-entry and kill; real trailing distance, fees, daily rollovers, vault deposits and execution adapter not completed. |
| BOSS | Local persistent veto and agent status; Telegram control, authentication, scheduling and deployment not configured. |

The policy constants in `risk.py` and `stages.py` preserve the original
score weights, 0.78 cutoff, stage ceilings, stop, slippage and loss limits.
Unspecified input normalization and trailing distance are intentionally not
invented. The paper harness accepts only supplied hypothetical prices and
policy evidence, has no wallet or RPC access, and does not model real fees,
latency, executable liquidity, or actual trade fills. It does not operate
automatically on market observations. Offline tests demonstrate selected
invariants, not the original complete go-live break-test checklist.

Do not fund a wallet or use this repository for live trading. The original
blueprint requires additional data providers, deployment, verified exchange
execution, operational safeguards and independent end-to-end tests before
any consideration of live mode. No historical profit claims are verified.

MIT License.
