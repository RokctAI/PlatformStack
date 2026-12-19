#!/usr/bin/env bash
# Installs the monthly archive sweep. Run as root by deploy_master_control_plane.sh (cwd: the shipped platform/):
#   bash archive/install.sh [env-file]   (default env file: .env)
# Idempotent. OFF unless ARCHIVE_ENABLED=yes in Occultation production.env: then it only installs the scripts and
# switches the timer off, so `archive.sh --dry-run` can still list what would move. Settings (all optional):
#   ARCHIVE_TARGET     github:RokctAI/platform-archive (default) | dir:/mounted/disk | later s3://bucket/prefix
#   ARCHIVE_AGE_DAYS   365 (default)
#   ARCHIVE_FOLDERS    /var/backups/rokct (default); comma separated; system folders are always refused
# Uses BACKUP_PASSPHRASE (encryption) and MONOREPO_PAT (GitHub), the same values as platform/backup.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ENV_FILE=${1:-.env}
LIB_DIR=/usr/local/lib/rokct-archive
SECRETS=/etc/rokct/archive.env
UNITS=/etc/systemd/system

env_value() { grep -m1 "^$1=" "$ENV_FILE" 2>/dev/null | cut -d= -f2- | tr -d '\r' || true; }

install -d -m 0755 "$LIB_DIR"
install -m 0755 "$HERE/archive.sh" "$LIB_DIR/"
install -m 0644 "$HERE/archivekit.py" "$LIB_DIR/"
install -d -m 0700 /etc/rokct
{
  for k in ARCHIVE_TARGET ARCHIVE_AGE_DAYS ARCHIVE_FOLDERS BACKUP_PASSPHRASE MONOREPO_PAT; do
    v=$(env_value "$k")
    [ -n "$v" ] && printf '%s=%s\n' "$k" "$v"
  done
  true
} >"$SECRETS.tmp" && chmod 0600 "$SECRETS.tmp" && mv "$SECRETS.tmp" "$SECRETS"

if [ "$(env_value ARCHIVE_ENABLED)" != yes ]; then
  systemctl disable --now rokct-archive.timer >/dev/null 2>&1 || true
  echo "Archive sweep installed but OFF (ARCHIVE_ENABLED is not yes); nothing will be moved"
  exit 0
fi
if [ -z "$(env_value BACKUP_PASSPHRASE)" ]; then
  systemctl disable --now rokct-archive.timer >/dev/null 2>&1 || true
  echo "::warning title=Archive sweep::ARCHIVE_ENABLED=yes but BACKUP_PASSPHRASE is not set in Occultation production.env; the sweep stays off."
  exit 0
fi

cat >"$UNITS/rokct-archive.service" <<UNIT
[Unit]
Description=Monthly sweep: files over a year old move off the VPS into the archive
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart=$LIB_DIR/archive.sh
Nice=19
IOSchedulingClass=idle
TimeoutStartSec=12h
UNIT
cat >"$UNITS/rokct-archive.timer" <<UNIT
[Unit]
Description=Monthly archive sweep (1st of the month 04:00, Africa/Johannesburg)

[Timer]
OnCalendar=*-*-01 04:00:00 Africa/Johannesburg
Persistent=true
Unit=rokct-archive.service

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now rokct-archive.timer
echo "Archive sweep timer installed (values not shown)"
