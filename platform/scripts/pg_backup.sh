#!/usr/bin/env bash
# Encrypted, verified dump of the VPS Postgres databases, pushed to the `backups` branch of the private
# RokctAI/occultation repo (the offsite design in occultation BACKUPS.md). It runs ON THE VPS, because the
# GitHub runners cannot reach it. It does nothing unless BACKUP_ENABLED=1 is set in platform/backup.env, so
# installing the script or its cron entry changes nothing until the token exists.
#
# Per container: pg_dumpall (every database and role), gzip, AES-256-CBC with PBKDF2 (600k iterations) and
# BACKUP_PASSPHRASE. Each dump is checked before it is encrypted: non-trivial size, valid gzip, the pg_dumpall
# header, and at least BACKUP_MIN_TABLES CREATE TABLE statements. Plaintext never leaves the temp folder.
# A container whose dump fails keeps its previous dumps on the branch; the other containers still back up.
#
# Usage:  platform/scripts/pg_backup.sh
#         BACKUP_DRY_RUN=1 platform/scripts/pg_backup.sh   (dump and verify only, nothing is pushed)
set -Eeuo pipefail
umask 077

here=$(cd "$(dirname "$0")/.." && pwd)
env_file="${BACKUP_ENV_FILE:-$here/backup.env}"
if [ ! -f "$env_file" ]; then
  echo "pg_backup: no $env_file, nothing to do" >&2
  exit 0
fi
set -a
# shellcheck disable=SC1090
. "$env_file"
set +a

if [ "${BACKUP_ENABLED:-0}" != 1 ]; then
  echo "pg_backup: BACKUP_ENABLED is not 1, skipping"
  exit 0
fi

: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE in backup.env}"
containers=${BACKUP_CONTAINERS:-platform-db-1 sticks-engine-postgres-1}
repo=${BACKUP_REPO:-RokctAI/occultation}
branch=${BACKUP_BRANCH:-backups}
retain=${BACKUP_RETAIN:-14}
min_bytes=${BACKUP_MIN_BYTES:-1048576}
min_tables=${BACKUP_MIN_TABLES:-1}
max_bytes=${BACKUP_MAX_BYTES:-95000000}
dry=${BACKUP_DRY_RUN:-0}
if [ "$dry" != 1 ]; then
  : "${BACKUP_GIT_TOKEN:?set BACKUP_GIT_TOKEN in backup.env}"
fi

stamp=$(date -u +%Y%m%dT%H%M%SZ)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail=0
ok=0

for c in $containers; do
  dir="$work/out/$c"
  mkdir -p "$dir"
  plain="$work/$c-$stamp.sql"
  if ! docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null | grep -qx true; then
    echo "pg_backup: $c is not running, FAILED" >&2
    fail=1
    continue
  fi
  if ! docker exec "$c" pg_dumpall -U postgres >"$plain"; then
    echo "pg_backup: pg_dumpall failed in $c, FAILED" >&2
    fail=1
    rm -f "$plain"
    continue
  fi
  size=$(stat -c %s "$plain")
  tables=$(grep -c '^CREATE TABLE ' "$plain" || true)
  if [ "$size" -lt "$min_bytes" ] || [ "$tables" -lt "$min_tables" ] ||
    ! grep -q -m1 'PostgreSQL database cluster dump' "$plain"; then
    echo "pg_backup: $c dump failed checks (bytes=$size tables=$tables), FAILED" >&2
    fail=1
    rm -f "$plain"
    continue
  fi
  gzip -c "$plain" >"$plain.gz"
  gzip -t "$plain.gz"
  rm -f "$plain"
  enc="$dir/$stamp.sql.gz.enc"
  openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:BACKUP_PASSPHRASE \
    -in "$plain.gz" -out "$enc"
  rm -f "$plain.gz"
  enc_size=$(stat -c %s "$enc")
  if [ "$enc_size" -gt "$max_bytes" ]; then
    echo "pg_backup: $c encrypted dump is $enc_size bytes, over the 100 MB file cap (no split yet), FAILED" >&2
    fail=1
    rm -f "$enc"
    continue
  fi
  sha=$(sha256sum "$enc" | cut -d' ' -f1)
  printf '{"file":"%s","bytes":%s,"sha256":"%s","tables":%s,"at":"%s"}\n' \
    "$(basename "$enc")" "$enc_size" "$sha" "$tables" "$stamp" >>"$dir/manifest.jsonl"
  echo "pg_backup: $c ok ($enc_size bytes encrypted, $tables tables)"
  ok=$((ok + 1))
done

if [ "$dry" = 1 ]; then
  echo "pg_backup: dry run, nothing pushed"
  exit "$fail"
fi

if [ "$ok" -eq 0 ]; then
  echo "pg_backup: no container dumped successfully, nothing pushed" >&2
  exit 1
fi

# Fetch the current branch (if any) so the previous dumps are kept for containers that failed today.
auth="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$BACKUP_GIT_TOKEN" | base64 | tr -d '\n')"
url="https://github.com/$repo.git"
if ! git -c "http.extraheader=$auth" clone -q --depth 1 --branch "$branch" "$url" "$work/prev" 2>/dev/null; then
  rm -rf "$work/prev"
  echo "pg_backup: no existing $branch branch, starting it"
fi

tree="$work/tree"
mkdir -p "$tree"
for c in $containers; do
  mkdir -p "$tree/$c"
  if [ -d "$work/prev/$c" ]; then
    cp -a "$work/prev/$c/." "$tree/$c/"
  fi
  if [ -d "$work/out/$c" ]; then
    cp "$work/out/$c"/*.sql.gz.enc "$tree/$c/" 2>/dev/null || true
    if [ -f "$work/out/$c/manifest.jsonl" ]; then
      cat "$work/out/$c/manifest.jsonl" >>"$tree/$c/manifest.all"
    fi
  fi
  if [ -f "$tree/$c/manifest.jsonl" ]; then
    cat "$tree/$c/manifest.jsonl" >>"$tree/$c/manifest.all" 2>/dev/null || true
  fi
  # Keep the newest $retain dumps per container; file names start with the UTC stamp, so they sort by age.
  ls -1 "$tree/$c" | grep '\.sql\.gz\.enc$' | sort -r | tail -n +"$((retain + 1))" |
    while read -r old; do rm -f "$tree/$c/$old"; done
  : >"$tree/$c/manifest.jsonl"
  for f in $(ls -1 "$tree/$c" | grep '\.sql\.gz\.enc$'); do
    grep -F "\"file\":\"$f\"" "$tree/$c/manifest.all" | tail -1 >>"$tree/$c/manifest.jsonl" || true
  done
  rm -f "$tree/$c/manifest.all"
done

printf '%s\n' "Encrypted Postgres dumps of the VPS databases, one folder per container, newest $retain kept." \
  "Decrypt: openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:BACKUP_PASSPHRASE -in FILE | gunzip > dump.sql" \
  "Restore: psql -U postgres -f dump.sql (into an empty cluster). See occultation BACKUPS.md." >"$tree/README.md"

cd "$tree"
git init -q
git add -A
git -c user.name=backup -c user.email=backup@localhost commit -q -m "backup $stamp"
git -c "http.extraheader=$auth" push -q --force "$url" "HEAD:refs/heads/$branch"
echo "pg_backup: pushed $branch snapshot for $ok container(s)"

exit "$fail"
