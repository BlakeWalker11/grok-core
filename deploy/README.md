# Ubuntu monitoring deployment (not yet installed)

This configuration is intended for a small Ubuntu server and keeps the service
in monitoring mode. It does not perform swaps or require wallet keys.

For a new Ubuntu server with Python 3.12+, `python3-venv` and systemd
already installed, run `sudo bash deploy/install-monitor.sh` from the reviewed
branch checkout. It copies only source files, creates the dedicated account,
installs Python dependencies, runs the offline tests, installs the service
unit and creates an empty protected environment file if necessary. It
deliberately does not start the service or configure credentials. The script
has not been run on a real Ubuntu server; it refuses an existing installation.
Then complete steps 3 and 4 below. The manual route is:

1. Create a dedicated unprivileged service account `grokcore`. Install Python
   3.12+ and a virtual environment under `/opt/grok-core/.venv`. Check out the
   reviewed monitoring branch to `/opt/grok-core`; install requirements and
   run the offline tests.
2. Keep the checkout and virtual environment root-owned, readable/executable by
   the service account but not writable by it. The service creates a separate
   0700 state directory at `/var/lib/grok-core` and uses
   `GROK_CORE_DB=/var/lib/grok-core/core.sqlite`; the code cannot be modified by
   the runtime account. Keep secrets out of Git. If migrating the old database,
   stop the service and make a SQLite-consistent backup first.
3. Create `/etc/grok-core.env` owned by root with permissions 0600. Set
   `HELIUS_API_KEY` there. To enable optional Telegram controls, set
   `TELEGRAM_BOT_TOKEN` and `TELEGRAM_OWNER_ID` there, using your own bot
   credentials and verified numeric Telegram user ID. Leave both absent to keep
   Telegram disabled. Never share these values in chat or GitHub.
   To check connections without sourcing secrets into a shell, run the
   preflight with a temporary restricted service context (or the local
   wizard/preflight on your own computer). The service environment is
   not automatically loaded by a standalone shell. Do not pass secrets
   as command arguments. Once the service is running, use its logs and
   the owner-only `/status` command to confirm actual operation.
4. Install `grok-core.service` in `/etc/systemd/system/`; run
   `sudo systemctl daemon-reload`, then
   `sudo systemctl enable --now grok-core.service`. Verify with
   `sudo systemctl status grok-core.service` and
   `sudo journalctl -u grok-core.service -n 50 --no-pager`.

Telegram polling only accepts recent direct private messages from the configured
owner. `/kill` persists a veto immediately even during scanning; `/status`
reports monitoring mode; `restart` or `/restart` retains the veto and requests
a process restart at the end of the current cycle. The supervisor restarts
the service. No command enables live trading. Only one process should
poll a given bot. Telegram's API is documented at https://core.telegram.org/bots/api .

The runtime logs exception types rather than credential-bearing URLs. The
service includes read-only SOL market observations. Additional `--sample-pools`
and `--discover` flags consume Helius quota and remain opt-in. The optional
`--pulse-x` flag uses up to three X recent-search API requests per cycle; it
requires locally configured `X_BEARER_TOKEN` and may incur API charges.
Only enable it after reviewing provider costs and access.
Optional `GROK_CORE_LAUNCH_AUDIT=1` enables one bounded finalized
developer-origin audit per core cycle. It can prove signed wallet age
and reject excessive direct developer holdings; it cannot establish
beneficial-owner independence, clean funding history or absence of bundles.

When Telegram is linked, monitoring errors and GUARD rejections have hourly
alert throttles. A monitoring summary is queued from 07:30 UTC once per day
for the prior UTC day. Notifications can be retried; an uncertain network
failure can cause duplicate delivery. The summary is not a trading ledger.
This deployment file and Telegram mocks have not been exercised on an actual
server or real Telegram bot; check logs and test owner/non-owner access before
relying on the controls. Real fill/loss alerts, actual vault transfers and live execution remain absent.

## Private status dashboard

From the server with the monitoring service installed, run (as the restricted
service account):

```sh
sudo -u grokcore env GROK_CORE_DB=/var/lib/grok-core/core.sqlite /opt/grok-core/.venv/bin/python /opt/grok-core/dashboard.py
```

Use an authenticated SSH tunnel to forward local port 8765 to
127.0.0.1:8765 on the server, then open http://127.0.0.1:8765/ locally.
Never expose the dashboard directly on a public interface. Credentials in
the service environment are not loaded by this standalone command, so its
configuration indicators can be absent even when systemd is configured.
The service's Telegram heartbeat and database counts still describe the
service's recorded state.

## Enable strict virtual paper trading

To enable the strict runtime on the installed service, add the nonsecret
line `GROK_CORE_PAPER=1` to the protected `/etc/grok-core.env` and restart
the service. Alternatively, locally run `python main.py --paper --telegram`.
Do not provision or fund a wallet. Check `/paper` in the owner-only bot,
the private dashboard or `python main.py --paper-report` (with the
same database path) to see the virtual ledger. The original strategy has
missing verification providers; this release will record blocked decisions,
not bypass checks or initiate simulated entries based on uncertified data.
The $100 virtual balance, 100 bps modeled fee and 50 bps modeled adverse
price movement are fixed example simulation assumptions. `/kill` and
`/restart` persist the simulated entry veto. No real transfer or order
is possible. Use only one monitoring service process against a database.
