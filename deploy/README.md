# Ubuntu monitoring deployment (not yet installed)

This configuration is intended for a small Ubuntu server and keeps the service
in monitoring mode. It does not perform swaps or require wallet keys.

1. Create a dedicated unprivileged service account `grokcore`. Install Python
   3.12+ and a virtual environment under `/opt/grok-core/.venv`. Check out the
   reviewed monitoring branch to `/opt/grok-core`; install requirements and
   run the offline tests.
2. Make the checkout and database directory writable by the service account.
   Keep shared access to the checkout and SQLite database restricted (0700
   directory; 0600 database). Keep secrets out of Git.
3. Create `/etc/grok-core.env` owned by root with permissions 0600. Set
   `HELIUS_API_KEY` there. To enable optional Telegram controls, set
   `TELEGRAM_BOT_TOKEN` and `TELEGRAM_OWNER_ID` there, using your own bot
   credentials and verified numeric Telegram user ID. Leave both absent to keep
   Telegram disabled. Never share these values in chat or GitHub.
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

The runtime logs exception types rather than credential-bearing URLs.
This deployment file and Telegram mocks have not been exercised on an actual
server or real Telegram bot; check logs and test owner/non-owner access before
relying on the controls. Alerts, daily ledger and live execution remain absent.
