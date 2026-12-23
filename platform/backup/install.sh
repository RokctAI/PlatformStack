#!/usr/bin/env bash
# Installs the VPS backup. Run as root by deploy_master_control_plane.sh (cwd: the shipped platform/ directory):
#   bash backup/install.sh [env-file]   (default env file: .env)
# Idempotent. Without BACKUP_PASSPHRASE it installs nothing, disables the timers and prints a warning; it never
# generates a passphrase. Installs scripts to /usr/local/lib/rokct-backup, secrets to /etc/rokct/backup.env (0600),
# and two systemd timers: daily backup 01:30 and weekly restore test on Sunday 03:30 (Africa/Johannesburg).
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ENV_FILE=${1:-.env}
LIB_DIR=/usr/local/lib/rokct-backup
SECRETS=/etc/rokct/backup.env
UNITS=/etc/systemd/system

env_value() { grep -m1 "^$1=" "$ENV_FILE" 2>/dev/null | cut -d= -f2- | tr -d '\r' || true; }

PASS=$(env_value BACKUP_PASSPHRASE)
PAT=$(env_value MONOREPO_PAT)
if [ -z "$PASS" ] || [ -z "$PAT" ]; then
  echo "::warning title=VPS backups::BACKUP_PASSPHRASE or MONOREPO_PAT is not set in Occultation production.env; the daily backup is NOT installed and no passphrase was generated. Add BACKUP_PASSPHRASE to production.env and redeploy."
  systemctl disable --now rokct-backup.timer rokct-backup-restore-test.timer >/dev/null 2>&1 || true
  exit 0
fi

install -d -m 0755 "$LIB_DIR"
install -m 0755 "$HERE/backup.sh" "$HERE/restore_test.sh" "$LIB_DIR/"
install -m 0644 "$HERE/lib.sh" "$HERE/backupkit.py" "$LIB_DIR/"

install -d -m 0700 /etc/rokct
{
  printf 'BACKUP_PASSPHRASE=%s\n' "$PASS"
  printf 'MONOREPO_PAT=%s\n' "$PAT"
} >"$SECRETS.tmp" && chmod 0600 "$SECRETS.tmp" && mv "$SECRETS.tmp" "$SECRETS"

cat >"$UNITS/rokct-backup.service" <<UNIT
[Unit]
Description=Encrypted daily backup of the VPS to the private platform-backups repo
Wants=network-online.target docker.service
After=network-online.target docker.service

[Service]
Type=oneshot
ExecStart=$LIB_DIR/backup.sh
Nice=19
IOSchedulingClass=idle
TimeoutStartSec=6h
UNIT
cat >"$UNITS/rokct-backup.timer" <<UNIT
[Unit]
Description=Daily encrypted VPS backup at 01:30 (Africa/Johannesburg)

[Timer]
OnCalendar=*-*-* 01:30:00 Africa/Johannesburg
Persistent=true
Unit=rokct-backup.service

[Install]
WantedBy=timers.target
UNIT
cat >"$UNITS/rokct-backup-restore-test.service" <<UNIT
[Unit]
Description=Weekly restore test of the latest VPS backup into a throwaway postgres
Wants=network-online.target docker.service
After=network-online.target docker.service

[Service]
Type=oneshot
ExecStart=$LIB_DIR/restore_test.sh
Nice=19
IOSchedulingClass=idle
TimeoutStartSec=2h
UNIT
cat >"$UNITS/rokct-backup-restore-test.timer" <<UNIT
[Unit]
Description=Weekly VPS backup restore test (Sunday 03:30, Africa/Johannesburg)

[Timer]
OnCalendar=Sun *-*-* 03:30:00 Africa/Johannesburg
Persistent=true
Unit=rokct-backup-restore-test.service

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now rokct-backup.timer rokct-backup-restore-test.timer
# The first backup starts right away instead of the next night; later deploys don't start one.
if [ ! -e "${ROKCT_BACKUP_STATE:-/var/lib/rokct-backup}/last-fingerprint" ]; then
  systemctl start --no-block rokct-backup.service || echo "::warning title=VPS backups::the first backup did not start; the timer runs it tonight"
fi
echo "VPS backup timers installed (values not shown)"
