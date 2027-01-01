#!/usr/bin/env bash
# Installs the VPS backup. Run as root by deploy_master_control_plane.sh (cwd: the shipped platform/ directory):
#   bash backup/install.sh [env-file]   (default env file: .env)
# Also by pulsar_deploy_run.sh backup-setup, which brings only this folder (ROKCT_BACKUP_FIRST=no: it starts no backup).
# Idempotent. Without BACKUP_PASSPHRASE the backups run too, but stay on this server (lib.sh, LOCAL_DIR); it never
# generates a passphrase. Installs scripts to /usr/local/lib/rokct-backup, secrets to /etc/rokct/backup.env (0600),
# and three systemd timers: daily backup 01:30, weekly restore test on Sunday 03:30, and every morning at 08:00 a look
# whether both worked, which emails the hub's admin when they didn't (look.sh). All in Africa/Johannesburg.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ENV_FILE=${1:-.env}
LIB_DIR=/usr/local/lib/rokct-backup
SECRETS=/etc/rokct/backup.env
UNITS=/etc/systemd/system
STATE_DIR=${ROKCT_BACKUP_STATE:-/var/lib/rokct-backup}

env_value() { grep -m1 "^$1=" "$ENV_FILE" 2>/dev/null | cut -d= -f2- | tr -d '\r' || true; }

PASS=$(env_value BACKUP_PASSPHRASE)
PAT=$(env_value MONOREPO_PAT)
done_file=last-fingerprint
if [ -z "$PASS" ] || [ -z "$PAT" ]; then
  PASS= done_file=last-fingerprint-local
  echo "::notice title=VPS backups::BACKUP_PASSPHRASE is empty, so the daily backup stays on the server and nothing leaves it. Once it is filled in, the next deploy sends the first locked copy away."
fi

install -d -m 0755 "$LIB_DIR"
install -m 0755 "$HERE/backup.sh" "$HERE/restore_test.sh" "$HERE/look.sh" "$HERE/rest.sh" "$LIB_DIR/"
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

cat >"$UNITS/rokct-backup-look.service" <<UNIT
[Unit]
Description=Tell the hub's admin when the nightly backup or its restore test did not work
Wants=docker.service
After=docker.service

[Service]
Type=oneshot
ExecStart=$LIB_DIR/look.sh tell
TimeoutStartSec=1h
UNIT
cat >"$UNITS/rokct-backup-look.timer" <<UNIT
[Unit]
Description=Every morning at 08:00 (Africa/Johannesburg): did the nightly backup work

[Timer]
OnCalendar=*-*-* 08:00:00 Africa/Johannesburg
Persistent=true
Unit=rokct-backup-look.service

[Install]
WantedBy=timers.target
UNIT

# From when on look.sh can know how a run ended: a first night or a first Sunday that is still to come is no fault.
install -d -m 0700 "$STATE_DIR"
[ -e "$STATE_DIR/watched-since" ] || date +%s >"$STATE_DIR/watched-since"

systemctl daemon-reload
if [ -e "${ROKCT_RESTING:-/etc/rokct/resting}" ]; then # before a move (rest.sh): its timers stay off, or it would replace the new server's copies
  echo "this server rests: the backup's scripts are in place, its timers stay off"
  exit 0
fi
systemctl enable --now rokct-backup.timer rokct-backup-restore-test.timer rokct-backup-look.timer
# The first backup starts right away instead of the next night; later deploys don't start one.
if [ "${ROKCT_BACKUP_FIRST:-yes}" = yes ] && [ ! -e "$STATE_DIR/$done_file" ]; then
  systemctl start --no-block rokct-backup.service || echo "::warning title=VPS backups::the first backup did not start; the timer runs it tonight"
fi
echo "VPS backup timers installed (values not shown)"
