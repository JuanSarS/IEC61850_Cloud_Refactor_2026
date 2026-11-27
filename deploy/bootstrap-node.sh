#!/usr/bin/env bash
set -euo pipefail
role="${1:?role required}"
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
test -s deploy/runtime.env
require=/etc/systemd/system/iec61850-node.service
cat > "$require" <<UNIT
[Unit]
Description=IEC61850 cloud role ($role)
Requires=docker.service
Wants=network-online.target
After=network-online.target docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$root
ExecStart=/bin/bash deploy/start-node.sh $role
ExecStop=/bin/bash deploy/start-node.sh $role --stop
TimeoutStartSec=1800
TimeoutStopSec=180
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now iec61850-node.service
