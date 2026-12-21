# Grok Core

Python / SQLite Solana market research service with optional strict paper
runtime. **No live orders, signatures, transfers, or wallet-secret handling
are implemented.**

## Run locally

Install Python 3.12+, then in the project directory:

```text
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python main.py --status
python main.py --readiness
python main.py --preflight
python main.py --once
python main.py
```

The status and readiness commands and offline tests require no API credentials.
For a local read-only dashboard, open a second terminal and run
`python dashboard.py`, then visit http://127.0.0.1:8765/ in your browser.
The dashboard binds only to loopback, updates every 20 seconds, and shows
agent health, candidate dispositions and explicit no-entry blockers, queue
counts, integration configuration (never values) and readiness. It cannot
change state or submit orders. It reads the database without initializing it.
For a remote server, use an authenticated SSH port-forward instead of exposing
the dashboard to the Internet. Network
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
python main.py --candidate-report PUBLIC_MINT_ADDRESS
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

## Private local setup for Cardi

On your own computer, run `python setup_local.py` after installing the
dependencies. The wizard reads an existing local `.env`, prompts only for
missing Helius/BotFather credentials with hidden input, and uses a random
one-time private Telegram message to bind the chat owner (if not already
configured). Existing owner IDs are never silently changed. Stop other
processes polling the bot first. The wizard refuses webhook conflicts,
never sends a Telegram message, and preserves existing environment file
contents. Windows inherits the local directory's file permissions; use a
private user folder. Do not run the wizard with secrets in chat, shell
arguments, or Git. A setup success verifies Telegram identity/configuration,
not RPC service availability.

Run `python main.py --preflight` afterward to verify a finalized Helius slot,
bot identity, webhook compatibility, and the configured private chat without
sending messages or consuming updates. It prints status and exception types
only, not credentials or private chat details; a successful connection check
does not establish strategy readiness. This wizard and preflight have
offline fixture tests, not a live credential or Telegram test.

## Optional read-only data integrations

- `--sample-pools`: bounded recent PumpSwap creation-transaction sample,
  verified against the documented instruction ID; matches observed pool and
  mint addresses against DexScreener. Not a complete streaming feed or proof
  of reserve additions. Consumes additional Helius quota.
- `--owner-scan`: optionally request one bounded finalized classic SPL
  owner-account scan per cycle. The response is capped at 4 MB and is accepted
  only when account supply reconciles at the same slot as the mint. A high
  concentration can fail the gate; a low concentration cannot establish
  independent beneficial ownership. Token-2022, incomplete or inconsistent
  evidence stays unknown. Requires additional RPC quota; off by default.
- `--launch-audit`: one bounded developer-origin check per cycle for a
  candidate passing the initial diagnostics. Uses up to two finalized
  signature pages per address and up to four transaction lookups per phase,
  within an additional 12-second request budget (network timeout overhead
  may exceed it, so expired GUARD evidence remains rejected). Recognizes
  the original direct signed Pump `create` / `create_v2` instructions;
  validates creation identity, records the signature and declared creator,
  and can certify signed activity older than 14 days if the declared
  creator is also the launch signer. Direct holdings >=5% can fail;
  smaller direct holdings cannot clear affiliated ownership. A differing
  creator, incomplete history, unsupported instruction or uncertain RPC
  response remains unknown. Results are stored atomically alongside the
  GUARD result and exposed by `--candidate-report`. Opt-in; additional
  Helius quota may apply. To enable in systemd set
  `GROK_CORE_LAUNCH_AUDIT=1` in the protected environment file.
  [Pump instruction schema](https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump.json).
- `--market`: records the SOL/USDC price and hourly change from the deepest
  matching DexScreener pair returned by the API. The runtime still stands down
  without verified account-level red-day evidence. Market snapshots are not
  executable quotes.
- `--pulse-x`: optional exact public mint mention sampling from X recent
  search (up to three candidate mints per cycle), with account creation-time
  and duplicate-text filtering. Requires a locally configured
  `X_BEARER_TOKEN`. Review provider quota/pricing before enabling. The PULSE
  score stays unknown because holder growth, spam detection and normalization
  remain incomplete. No raw posts or author identities are saved.

## Strict paper trading (real market observations, virtual money)

The separate runtime is opt-in. Start it locally with:

```text
python main.py --paper --telegram
python main.py --paper-report
python dashboard.py
```

The first command runs SCOUT/GUARD and the other research modules, with a
separate bounded paper polling worker. The second is a read-only report
command; the third starts the private local dashboard, not another bot.
For a deployed service, set `GROK_CORE_PAPER=1` in the protected
`/etc/grok-core.env` and restart the service. Without this flag the default
remains monitoring. The runtime polls every 20 seconds plus processing time.
It initializes one $100 virtual account and resumes it across restarts; it
will not adopt a standalone hypothetical replay ledger.

**Strict means strict:** GUARD must have complete, fresh, matching evidence,
and the original conviction inputs and SKEPTIC evidence must be verified.
At present, some hard GUARD checks, WHALE qualification, score normalization
and SKEPTIC evidence have no validated provider. As a result **the current
real-market runtime records blocked decisions and will not generate paper
entries**. The existing deterministic replay can demonstrate synthetic
fills, but cannot be used to claim the original strategy is profitable.
No experimental benchmark or relaxed policy is enabled.

The runtime matches the exact saved Solana PumpSwap pool and mint when
requesting USD price and depth from the DEX Screener token-pair endpoint
([API documentation](https://docs.dexscreener.com/api/reference)). It
never substitutes another pool or makes a synthetic quote for missing data.
Receipt time only establishes local observation freshness, not the actual
market update time. In tests, the virtual fill model charges illustrative
100 bps (1%) per fill and applies a fixed adverse 50 bps (0.5%) price
adjustment per side. These are deliberately labeled **model assumptions,
not actual executable quotes or actual fees**. A slow observation-to-decision
window (>3 seconds) blocks an entry. Unseen intrainterval price moves,
provider delay, market impact, order failures, dynamic fees, rent, and real
sellability are not modeled. No strategy trailing distance was specified;
trail remains unset. The existing staged position limits, stop, profit
tiers, loss cooldown and virtual reserve are preserved.

Each processed candidate gets one durable verdict per snapshot: blocked,
skipped, or filled (when all gates can actually pass). Actual simulated
positions remain tied to their entry pool; a missing mark makes total
equity unknown, not artificially flat. Stop/kill liquidations use the
next available observation. Days use a UTC observation window within
60 seconds of midnight; missing coverage is logged as a gap, cannot
promote the stage, and kills a portfolio with open positions. Unknown
day-history can cause market stand-down. Equity and max observed drawdown
include the simulated reserve; unpriced gaps can hide losses and are
never interpolated. Win rate is based on completed positions, not partial
exits. Actual fee/return performance is unknown.

The existing private dashboard adds virtual cash, net and realized
simulated PnL, observed drawdown, completed positions, recorded fees,
rejection reasons and recent simulated ledger events. Owner-only `/paper`
or `/status` returns a summary in Telegram; `/kill` freezes virtual entries
persistently and liquidates at later available observations. `/restart`
also retains the paper veto. It cannot re-arm a killed account. Paper
fills, exits, risk kills, stage changes and simulated reserve events
are queued as virtual-only Telegram alerts. Daily reports distinguish
observed closes from gaps. Real trades remain impossible.

The offline tests exercise actual synthetic fill and exit paths using
injected fixtures only. The live market and Telegram connections and
Ubuntu server have not been tested end-to-end.

## Isolated hypothetical replay

```text
python replay.py examples/hypothetical_replay.json
```

The example uses entirely invented prices, explicitly hypothetical approvals,
a 10 basis-point example fee and a 10% example trailing distance. These are
fixture assumptions, not production settings or a return forecast. The
replay runs in a new temporary SQLite database; it does not read the monitoring
database or contact any market. Specify fee assumptions and optional trailing
distance per scenario. It models simulated entry and exit fees, adverse
observed-price stops, tier exits, marked daily loss, stage promotions/demotions,
UTC-midnight boundaries and the 20% allocation from the prior day's positive
realized simulated PnL at or after 07:00 UTC. The simulated reserve is bookkeeping
only. No real transfer is possible. A lost or missing quote is never fabricated.

The original blueprint did not specify a timezone or trailing distance; UTC
is the documented scheduling choice for this implementation and trailing
distance is supplied only as an explicit replay assumption. Real fills,
market impact, availability and actual fees are still not modeled.

## Optional Telegram and Ubuntu service

The optional `python main.py --telegram` monitoring process accepts only recent
private commands from the numeric account ID set in `TELEGRAM_OWNER_ID` and uses
`TELEGRAM_BOT_TOKEN` locally. Both values must be configured together. Never
share or commit them. `/kill` persists the veto, `/status` reports monitoring
mode, and `restart` requests a supervised process restart while retaining the
veto. Telegram controls are disabled by default and cannot activate live orders.
See [deployment instructions](deploy/README.md) for the systemd config and optional fresh-install script. The service uses a separate restricted state directory with an explicit `GROK_CORE_DB` path and a read-only code checkout. Telegram's durable outbox provides throttled monitoring alerts and a prior-day summary after 07:30 UTC. The
server has not been provisioned and the bot has not been linked or tested
against Telegram; tests use mocked results.

## Implementation and remaining work

| Agent | Current state |
|---|---|
| SCOUT | DexScreener snapshot discovery; 5-minute USD-volume / hourly mean spike, durable queue (120); optional bounded on-chain pool creation sample; comprehensive stream and true reserve additions still unavailable. |
| GUARD | Existing mint, holders and PumpSwap diagnostic checks, 14-check fail-closed policy with atomic per-check evidence, audit timestamps and rejection of legacy approvals. Optional bounded signed launch audit and classic SPL wallet-address aggregation; low concentration does not prove low beneficial-owner concentration. On-chain sampled creation time used when matched. Unverified checks (including dated liquidity lock, sell simulation/tax, funding provenance, bundled launch, copycat) block entry. Creator age can now be proven for supported original signed launches; affiliated ownership remains unverified. Stage-1 liquidity baseline. No assurance of token safety. |
| WHALE | Validated single direct PumpSwap trades, resumable backward and forward scans, bounded retries, queue and observation counts. Partial SOL FIFO estimates plus explicit coverage blockers, verified network-fee metadata and queue/trade reconciliation. Need wallet-wide complete history/cost basis, USD conversion, other venues and rug-link evidence to qualify or rank wallets. |
| PULSE | Optional X exact-mint mention sampling, filtered and recorded as evidence; score unknown until normalization and other attention evidence are defined. |
| SKEPTIC | Five evidence-based objection categories; unknown evidence blocks candidates. |
| SNIPER | Persisted explicit research verdicts; disabled live execution; pure entry policy, strict opt-in automated paper polling (blocked until evidence complete), and isolated deterministic offline replay. |
| BANKER | Offline simulation of tier exits, stop-to-entry, optional explicitly supplied trail/fees, daily loss, UTC rollover, stage ladder, simulated vault reserve and kill. Same simulation engine used by strict paper runtime. Actual execution unavailable. |
| BOSS | Local persistent veto; optional owner-only Telegram polling, kill/status/restart and replay protection. Ubuntu systemd configuration provided. Durable throttled monitoring alerts and daily monitoring summary. Actual Telegram and server deployment not tested/configured; real trade event notifications unavailable. |

The policy constants in `risk.py` and `stages.py` preserve the original
score weights, 0.78 cutoff, stage ceilings, stop, slippage and loss limits.
Unspecified input normalization and trailing distance are intentionally not
invented. The paper harness accepts only supplied hypothetical prices and
policy evidence, has no wallet or RPC access, and uses only hypothetical fee and delay inputs. It does not model executable liquidity or actual trade fills. The replay harness itself does not operate
automatically on market observations; the separate strict paper runtime does. The 115 offline tests cover selected invariants, read-only dashboard, owner aggregation and isolated replay. They are not live network tests or the original complete go-live break-test checklist.

Do not fund a wallet or use this repository for live trading. The original
blueprint requires additional data providers, deployment, verified exchange
execution, operational safeguards and independent end-to-end tests before
any consideration of live mode. No historical profit claims are verified.

MIT License.
