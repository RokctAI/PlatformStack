#!/usr/bin/env bash
# Monthly archive sweep of the Master VPS (platform/archive). Runs ON the VPS from systemd (rokct-archive.timer,
# the 1st of each month 04:00 Africa/Johannesburg), installed by install.sh only when ARCHIVE_ENABLED=yes.
# Moves files over ARCHIVE_AGE_DAYS (default 365) out of ARCHIVE_FOLDERS into ARCHIVE_TARGET (default the private
# repo RokctAI/platform-archive), encrypted with BACKUP_PASSPHRASE. A local copy is removed only after the stored
# copy was downloaded back and matched. `archive.sh --dry-run` lists what would move and changes nothing.
set -Eeuo pipefail
umask 077
LIB_DIR=${ROKCT_ARCHIVE_LIB:-/usr/local/lib/rokct-archive}
ENV_FILE=${ROKCT_ARCHIVE_ENV:-/etc/rokct/archive.env}
die() { printf 'rokct-archive: FAILED: %s\n' "$*" >&2; exit 1; }
env_value() { grep -m1 "^$1=" "$ENV_FILE" 2>/dev/null | cut -d= -f2- | tr -d '\r' || true; }

[ -r "$ENV_FILE" ] || die "$ENV_FILE is missing; install.sh writes it"
TARGET=$(env_value ARCHIVE_TARGET); TARGET=${TARGET:-github:RokctAI/platform-archive}
AGE=$(env_value ARCHIVE_AGE_DAYS); AGE=${AGE:-365}
FOLDERS=$(env_value ARCHIVE_FOLDERS); FOLDERS=${FOLDERS:-/var/backups/rokct}
ARCHIVE_PASSPHRASE=$(env_value BACKUP_PASSPHRASE)
GITHUB_TOKEN=$(env_value MONOREPO_PAT)
[ -n "$ARCHIVE_PASSPHRASE" ] || die "BACKUP_PASSPHRASE is empty in $ENV_FILE"
case "$TARGET" in github:*) [ -n "$GITHUB_TOKEN" ] || die "MONOREPO_PAT is empty in $ENV_FILE" ;; esac
export ARCHIVE_PASSPHRASE GITHUB_TOKEN

MODE=(--apply)
[ "${1:-}" = --dry-run ] && MODE=()
read -r -a DIRS <<<"${FOLDERS//,/ }"
exec nice -n 19 ionice -c3 python3 "$LIB_DIR/archivekit.py" sweep --age-days "$AGE" --target "$TARGET" "${MODE[@]}" "${DIRS[@]}"
