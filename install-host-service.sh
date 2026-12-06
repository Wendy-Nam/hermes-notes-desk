#!/usr/bin/env bash
# Install notes-desk systemd service on the Docker host and expose it via Tailscale Serve (/notes).
set -euo pipefail

APP_DIR="${NOTES_DESK_HOST_APP_DIR:-/opt/hermes/data/apps/notes-desk}"
CONTAINER="${NOTES_DESK_CONTAINER:-hermes-agent}"
STATE_LIB="/var/lib/notes-desk"

mkdir -p "$STATE_LIB"

cat <<UNIT > /etc/systemd/system/notes-desk.service
[Unit]
Description=Notes Desk (Editorial Light Editorial Study & Transcript Desk on 127.0.0.1:8767)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 ${APP_DIR}/server.py
Environment=NOTES_DESK_HOST=127.0.0.1
Environment=NOTES_DESK_PORT=8767
Environment=NOTES_DESK_BASE_PATH=/notes
Environment=NOTES_DESK_CONTAINER=${CONTAINER}
Environment=NOTES_DESK_ALLOW_LOCALHOST=0
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now notes-desk.service
systemctl status notes-desk.service --no-pager -l | head -n 15

if command -v tailscale >/dev/null 2>&1; then
  tailscale serve --bg --set-path /notes http://127.0.0.1:8767
  echo ""
  echo "Tailscale Serve active routes:"
  tailscale serve status || true
else
  echo "tailscale CLI not found on host; install or configure manually."
fi
