#!/usr/bin/env bash
# Pull latest DeviceHub, sync deps, restart the service, wait until it answers.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
cd "$HOME/devicehub"
git pull --ff-only
uv sync --package devicehub-server --locked
# The server upgrades the database schema while it starts (a copy of the old
# database is kept as server/data/devicehub.db.before-upgrade-<revision>).
sudo systemctl restart devicehub-api

health_url=http://127.0.0.1:8000/health
# Up to a minute: copying a large database aside before an upgrade takes a while on a microSD card.
for _ in $(seq 1 60); do
  if curl -fsS --max-time 2 "$health_url" >/dev/null 2>&1; then
    systemctl is-active devicehub-api
    curl -fsS --max-time 2 "$health_url" && echo
    exit 0
  fi
  sleep 1
done

echo "devicehub-api did not answer $health_url within 60 seconds." >&2
echo "state: $(systemctl is-active devicehub-api || true)" >&2
echo "see why: journalctl -u devicehub-api -n 50 --no-pager" >&2
exit 1
