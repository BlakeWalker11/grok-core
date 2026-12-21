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
reported, but these are not qualified WHALE clusters. Wallet reports now list
history gaps, unsupported or pending transactions, unverified fees, reconciliation
errors, staleness and unresolved cost basis. Newly processed transactions capture
verified wallet-paid network fees; older rows without that evidence remain unknown. A missing historical
signature anchor is flagged as a gap rather than ignored. Disable discovery
by omitting the flag. The local kill command persists a veto. Live execution
cannot be enabled by changing the veto.

## Optional Telegram and Ubuntu service

The optional `python main.py --telegram` monitoring process accepts only recent
private commands from the numeric account ID set in `TELEGRAM_OWNER_ID` and uses
`TELEGRAM_BOT_TOKEN` locally. Both values must be configured together. Never
share or commit them. `/kill` persists the veto, `/status` reports monitoring
mode, and `restart` requests a supervised process restart while retaining the
veto. Telegram controls are disabled by default and cannot activate live orders.
See [deployment instructions](deploy/README.md) for the systemd config. The
server has not been provisioned and the bot has not been linked or tested
against Telegram; tests use mocked results.

## Implementation and remaining work

| Agent | Current state |
|---|---|
| SCOUT | DexScreener snapshot discovery; 5-minute USD-volume / hourly mean spike, durable queue (120); new-pool feed and true reserve additions not verified. |
| GUARD | Existing mint, holders and PumpSwap diagnostic checks, 14-check fail-closed policy with atomic per-check evidence, audit timestamps and rejection of legacy approvals. Low token-account concentration does not prove low beneficial-owner concentration. Unverified checks (including dated liquidity lock, sell simulation/tax, funding provenance, bundled launch, copycat) block entry. Stage-1 liquidity baseline. No assurance of token safety. |
| WHALE | Validated single direct PumpSwap trades, resumable backward and forward scans, bounded retries, queue and observation counts. Partial SOL FIFO estimates plus explicit coverage blockers, verified network-fee metadata and queue/trade reconciliation. Need wallet-wide complete history/cost basis, USD conversion, other venues and rug-link evidence to qualify or rank wallets. |
| PULSE | Evidence filter; score unknown until verified social feed and normalization are defined. |
| SKEPTIC | Five evidence-based objection categories; unknown evidence blocks candidates. |
| SNIPER | Disabled live execution; pure entry policy and offline paper simulator. |
| BANKER | Offline simulation of tier exits, stop-to-entry and kill; real trailing distance, fees, daily rollovers, vault deposits and execution adapter not completed. |
| BOSS | Local persistent veto; optional owner-only Telegram polling, kill/status/restart and replay protection. Ubuntu systemd configuration provided. Actual Telegram and server deployment, alerts and scheduled ledger not tested/configured. |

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
