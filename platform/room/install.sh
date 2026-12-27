#!/usr/bin/env bash
# Sets up the server's own watch over its disk (make_room.sh). Run as root by deploy_master_control_plane.sh from the
# shipped platform/ folder: bash room/install.sh [env-file]. The settings come from that file; none is needed.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ENV_FILE=${1:-.env}
LIB_DIR=${ROKCT_ROOM_LIB:-/usr/local/lib/rokct-room}
SETTINGS=${ROKCT_ROOM_ENV:-/etc/rokct/room.env}
STATE=${ROKCT_ROOM_STATE:-/var/lib/rokct-room}
UNITS=${ROKCT_UNITS:-/etc/systemd/system}

install -d -m 0755 "$LIB_DIR"
install -m 0755 "$HERE/make_room.sh" "$LIB_DIR/"
install -d -m 0700 "$(dirname "$SETTINGS")" "$STATE"
{ grep -E '^(ROOM(_WARN_PERCENT|_ACT_PERCENT|_DOWN_TO_PERCENT)?|COLD_MOVE)=' "$ENV_FILE" 2>/dev/null || true; } >"$SETTINGS.tmp"
mv "$SETTINGS.tmp" "$SETTINGS"
[ -e "$STATE/installed" ] || date +%s >"$STATE/installed"

cat >"$UNITS/rokct-room.service" <<UNIT
[Unit]
Description=Watch the server's disk and make room before it is full
Wants=docker.service
After=docker.service

[Service]
Type=oneshot
ExecStart=$LIB_DIR/make_room.sh
Nice=19
IOSchedulingClass=idle
TimeoutStartSec=4h
UNIT
cat >"$UNITS/rokct-room.timer" <<UNIT
[Unit]
Description=Every ten minutes: how full is the server's disk

[Timer]
OnBootSec=5min
OnUnitInactiveSec=10min
Unit=rokct-room.service

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now rokct-room.timer
# A timer counted from the last run waits for a first one.
systemctl start --no-block rokct-room.service || true
echo "The server watches its own disk"
