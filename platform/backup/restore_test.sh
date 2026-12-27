#!/usr/bin/env bash
# Weekly restore test: take the latest set from RokctAI/platform-backups, verify it, decrypt it and open all of it
# again: the hub database and the Sticks' own (chats, tasks, memory; agent queue item 1143) in a throwaway postgres
# container (same image as platform-db-1, no network, 512 MB cap, removed afterwards), one after the other; the keys of
# the Sticks' chats with the content key of the same set; and both archives with files. It changes nothing in the live
# containers and only asks the live database how big it is. Exits non-zero, with a FAILED line, on any problem.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"

HUB_DB_CONTAINER=${ROKCT_HUB_DB_CONTAINER:-platform-db-1}
ENGINE_CONTAINER=${STICKS_ENGINE_CONTAINER:-rokct-sticks-engine}
ENGINE_DB=sticks_shared
WORK_ROOT=${ROKCT_BACKUP_WORK:-/var/tmp/rokct-backup}
MIN_TABLES_WITH_ROWS=3
TEST_NAME="rokct-restore-test-$$"

trap 'log "FAILED at line $LINENO (exit $?)" >&2' ERR
WELL=no WORK=
cleanup() {
  if [ -n "$WORK" ]; then
    docker rm -f "$TEST_NAME" "$TEST_NAME-keys" >/dev/null 2>&1 || true
    rm -rf "${WORK:?}"
  fi
  ended restore "$WELL"
}
trap cleanup EXIT
need_cmds docker git openssl python3 base64
docker info >/dev/null 2>&1 || die "docker daemon is not reachable"
load_secrets
mkdir -p "$WORK_ROOT"
WORK=$(mktemp -d "$WORK_ROOT/restore.XXXXXX")

if [ "$OFFSITE" = yes ]; then
  clone_backup_repo "$WORK/repo"
  FROM=$WORK/repo
else
  FROM=$LOCAL_DIR
fi
LATEST=$(find "$FROM" -mindepth 1 -maxdepth 1 -type d -name '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' -printf '%f\n' | sort | tail -1)
[ -n "$LATEST" ] || die "no dated backup folder $([ "$OFFSITE" = yes ] && echo "in $REPO_OWNER/$REPO_NAME" || echo "on this server")"
SET="$FROM/$LATEST"
log "testing backup set $LATEST"

python3 "$KIT" verify "$SET" || die "set $LATEST failed manifest verification"

find_db() { # <start of the name> -> the database's piece in the set, without the endings
  local f
  f=$(find "$SET" -maxdepth 1 -type f -name "$1" -printf '%f\n' | grep -E '\.pgdump(\.enc)?(\.part000)?$' | sort | head -1) || true
  f=${f%.part000}
  printf '%s' "${f%"$EXT"}"
}
piece() { # <name without .enc>: one piece of the set to stdout, its parts joined and opened (verified above)
  local f=("$SET/$1$EXT")
  [ -e "${f[0]}" ] || f=("$SET/$1$EXT".part*)
  [ -e "${f[0]}" ] || return 1
  cat "${f[@]}" | unseal /dev/stdin
}
HUB_PIECE=$(find_db 'hub-db-p_platform_*')
[ -n "$HUB_PIECE" ] || die "no hub database (p_platform_*) in set $LATEST"
# In the hub's Postgres since it moved there, in a container of its own before (backup.sh).
ENGINE_PIECE=$(find_db "hub-db-$ENGINE_DB.pgdump*")
[ -n "$ENGINE_PIECE" ] || ENGINE_PIECE=$(find_db "engine-db-$ENGINE_DB.pgdump*")
[ -n "$ENGINE_PIECE" ] || die "no database of the Sticks ($ENGINE_DB) in set $LATEST"

# The engine's database can only be read with the key that is in its secrets: the set must hold it, and not empty.
{ piece engine-secrets.tar | tar -xOf - secrets/content_key >"$WORK/content_key"; } || : >"$WORK/content_key"
[ -s "$WORK/content_key" ] || die "the engine secrets in set $LATEST don't open or don't hold the content key"
log "engine secrets: present"

# Every file's place in the archive is read, to its very end.
files_in() { # <archive> -> how many files it holds
  piece "$1" | tar -tf - >"$WORK/names" || die "$1 in set $LATEST can't be read to its end"
  grep -vc '/$' "$WORK/names" || true
}
n=$(files_in hub-files.tar)
[ "$n" -gt 0 ] || die "hub-files.tar in set $LATEST holds no files"
log "files of the hub: $n, all can be listed"
n=$(files_in engine-files.tar)
log "files of the Sticks: $n, all can be listed"
rm -f "$WORK/names"

IMAGE=$(docker inspect -f '{{.Config.Image}}' "$HUB_DB_CONTAINER") || die "cannot read the image of $HUB_DB_CONTAINER"
log "starting throwaway postgres from $IMAGE (no network, 512 MB)"
docker run -d --name "$TEST_NAME" --network none --memory 512m --memory-swap 512m \
  -e POSTGRES_HOST_AUTH_METHOD=trust "$IMAGE" >/dev/null || die "could not start the throwaway container"

ready=""
for _ in $(seq 60); do
  if docker exec "$TEST_NAME" pg_isready -U postgres -q 2>/dev/null; then
    sleep 3 # the image's init server stops and restarts after first start; wait past that
    docker exec "$TEST_NAME" pg_isready -U postgres -q 2>/dev/null && ready=1 && break
  fi
  sleep 2
done
[ -n "$ready" ] || die "throwaway postgres did not become ready"

sql() { docker exec -i -e PGOPTIONS="-c client_min_messages=warning" "$TEST_NAME" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres "$@"; }

# Opens a database of the set as "restored", in place of the one before it, so the disk never holds two.
open_db() { # <piece>
  local name=${1#*-db-} size free
  name=${name%.pgdump}
  log "opening database $name"
  sql -c "drop database if exists restored" </dev/null || die "the database before $name could not be taken away"
  piece "$1" >"$WORK/db.pgdump" || die "decryption failed (is BACKUP_PASSPHRASE the one the backups were made with?)"
  # As much room as the live one takes, and the server keeps 2 GB of its own (as in backup.sh).
  size=$(docker exec "$HUB_DB_CONTAINER" psql -U postgres -At -c "select pg_database_size('$name')" 2>/dev/null) || size=
  [[ "$size" =~ ^[0-9]+$ ]] || size=0
  free=$(df -B1 --output=avail "$WORK_ROOT" | tail -1 | tr -d ' ')
  [ "$free" -ge $((size + 2147483648)) ] || die "not enough free disk to open $name: have $free bytes, it takes about $size"
  docker exec -i "$TEST_NAME" pg_restore --section=post-data -f - <"$WORK/db.pgdump" | python3 "$KIT" roles >"$WORK/roles.sql" ||
    die "the dump of $name can't be read"
  sql <"$WORK/roles.sql" || die "the roles that $name names could not be made"
  sql -c "create database restored" </dev/null || die "createdb failed"
  # One worker for an index: more of them need more shared memory than a container has.
  docker exec -i -e PGOPTIONS="-c max_parallel_maintenance_workers=0" "$TEST_NAME" \
    pg_restore -U postgres -d restored --no-owner --no-privileges --exit-on-error <"$WORK/db.pgdump" || die "pg_restore of $name failed"
  rm -f "$WORK/db.pgdump" "$WORK/roles.sql"
}
rows_in() { # <table names, one a line>: dies when fewer than MIN_TABLES_WITH_ROWS hold rows
  local t n with=0
  [ -n "$1" ] || die "restored database has no tables"
  while read -r t; do
    n=$(sql -d restored -c "select count(*) from \"$t\"" </dev/null) || die "count on $t failed"
    log "table $t: $n rows"
    [ "$n" -gt 0 ] && with=$((with + 1))
  done <<<"$1"
  [ "$with" -ge "$MIN_TABLES_WITH_ROWS" ] || die "only $with of these tables have rows (need $MIN_TABLES_WITH_ROWS)"
}

open_db "$HUB_PIECE"
rows_in "$(sql -d restored -c "select table_name from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1 limit 5" </dev/null)"

open_db "$ENGINE_PIECE"
rows_in "$(sql -d restored -c "select relname from pg_class where relkind='r' and relnamespace='public'::regnamespace order by pg_total_relation_size(oid) desc, 1 limit 5" </dev/null)"
sql -d restored -c 'select json_build_array("spaceId", version, "masterKeyId", "wrappedKey") from space_keys' </dev/null >"$WORK/space_keys" ||
  die "the keys of the Sticks' chats can't be read"
ENGINE_IMAGE=$(docker inspect -f '{{.Image}}' "$ENGINE_CONTAINER") || die "cannot read the image of $ENGINE_CONTAINER"
printf '%s\n' "$(cat "$WORK/content_key")" | cat - "$WORK/space_keys" >"$WORK/to_open"
OPEN=$(docker run --rm -i --name "$TEST_NAME-keys" --network none --memory 256m --cap-drop ALL --read-only --entrypoint node \
  "$ENGINE_IMAGE" -e "$(cat "$HERE/open_keys.js")" <"$WORK/to_open") ||
  die "the content key in set $LATEST opens ${OPEN:-none} of the keys of the Sticks' chats"
log "keys of the Sticks' chats: $OPEN open with the content key of this set"

log "restore test PASSED for set $LATEST (both databases, the keys and both archives)"
WELL=yes
