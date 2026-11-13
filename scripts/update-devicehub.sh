#!/usr/bin/env bash
# Pull latest DeviceHub, sync deps, restart the service.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
cd "$HOME/devicehub"
git pull --ff-only
uv sync --package devicehub-server --locked
sudo systemctl restart devicehub-api
sleep 2
systemctl is-active devicehub-api
curl -fsS http://127.0.0.1:8000/health && echo
