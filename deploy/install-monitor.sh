#!/usr/bin/env bash
# Install a reviewed source checkout on Ubuntu. Does not start a service,
# provision cloud resources, modify wallet balances or accept wallet secrets.
set -euo pipefail
if [[ "$(id -u)" != 0 ]]; then
    echo "Run as root on the intended Ubuntu monitoring server." >&2
    exit 1
fi
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -e /opt/grok-core || -e /etc/systemd/system/grok-core.service ]]; then
    echo "Existing installation detected. Back up state and use the manual upgrade instructions." >&2
    exit 1
fi
if ! command -v python3 >/dev/null || ! command -v systemctl >/dev/null; then
    echo "Install Ubuntu Python 3.12+, python3-venv and systemd before continuing." >&2
    exit 1
fi
python3 -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
if ! id grokcore >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/grok-core --shell /usr/sbin/nologin grokcore
fi
install -d -m 0755 /opt/grok-core /opt/grok-core/tests /opt/grok-core/examples
# Deliberate allowlist: no .env, sqlite, cache or Git credentials.
for name in "$SOURCE"/*.py "$SOURCE"/README.md "$SOURCE"/requirements.txt; do
    install -m 0644 "$name" /opt/grok-core/
done
for name in "$SOURCE"/tests/test_*.py; do
    install -m 0644 "$name" /opt/grok-core/tests/
done
install -m 0644 "$SOURCE"/examples/hypothetical_replay.json /opt/grok-core/examples/
python3 -m venv /opt/grok-core/.venv
/opt/grok-core/.venv/bin/python -m pip install -r /opt/grok-core/requirements.txt
(cd /opt/grok-core && .venv/bin/python -m unittest discover -s tests -q)
if [[ ! -e /etc/grok-core.env ]]; then
    install -o root -g root -m 0600 /dev/null /etc/grok-core.env
fi
install -m 0644 "$SOURCE/deploy/grok-core.service" /etc/systemd/system/grok-core.service
systemctl daemon-reload
echo "Installed monitoring service (not started). Configure /etc/grok-core.env privately, then enable the service."
