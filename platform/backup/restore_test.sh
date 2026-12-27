#!/usr/bin/env bash
# Weekly restore test: take the latest set from RokctAI/platform-backups, verify it, decrypt the hub database and
# restore it into a throwaway postgres container (same image as platform-db-1, no network, 512 MB cap, removed
# afterwards). Never touches the live containers. Exits non-zero, with a FAILED line, on any problem.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"

HUB_DB_CONTAINER=platform-db-1
WORK_ROOT=${ROKCT_BACKUP_WORK:-/var/tmp/rokct-backup}
MIN_TABLES_WITH_ROWS=3
TEST_NAME="rokct-restore-test-$$"

trap 'log "FAILED at line $LINENO (exit $?)" >&2' ERR
WELL=no WORK=
cleanup() {
  if [ -n "$WORK" ]; then
    docker rm -f "$TEST_NAME" >/dev/null 2>&1 || true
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

HUB_ENTRY=$(find "$SET" -maxdepth 1 -type f -name 'hub-db-p_platform_*' -printf '%f\n' | grep -E '\.pgdump(\.enc)?(\.part000)?$' | sort | head -1 || true)
[ -n "$HUB_ENTRY" ] || die "no hub database (p_platform_*) in set $LATEST"
BASE=${HUB_ENTRY%.part000}
log "hub database dump: ${BASE#hub-db-}"
python3 "$KIT" assemble "$SET" "$BASE" "$WORK/hub.sealed" >/dev/null
unseal "$WORK/hub.sealed" >"$WORK/hub.pgdump" ||
  die "decryption failed (is BACKUP_PASSPHRASE the one the backups were made with?)"
rm -f "$WORK/hub.sealed"
# The engine's database can only be read with the key that is in its secrets: the set must hold it, and not empty.
python3 "$KIT" assemble "$SET" "engine-secrets.tar$EXT" "$WORK/engine-secrets.sealed" >/dev/null || die "no engine secrets in set $LATEST"
KEY_BYTES=$(unseal "$WORK/engine-secrets.sealed" | tar -xOf - secrets/content_key | wc -c) || KEY_BYTES=0
[ "$KEY_BYTES" -gt 0 ] || die "the engine secrets in set $LATEST don't hold the content key"
rm -f "$WORK/engine-secrets.sealed"
log "engine secrets: present"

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

docker exec "$TEST_NAME" createdb -U postgres restored || die "createdb failed"
docker exec -i "$TEST_NAME" pg_restore -U postgres -d restored --no-owner --no-privileges --exit-on-error <"$WORK/hub.pgdump" ||
  die "pg_restore failed"
rm -f "$WORK/hub.pgdump"

TABLES=$(docker exec "$TEST_NAME" psql -U postgres -d restored -At -c \
  "select table_name from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1 limit 5")
[ -n "$TABLES" ] || die "restored database has no tables"
WITH_ROWS=0
while read -r t; do
  n=$(docker exec "$TEST_NAME" psql -U postgres -d restored -At -c "select count(*) from \"$t\"") || die "count on $t failed"
  log "table $t: $n rows"
  [ "$n" -gt 0 ] && WITH_ROWS=$((WITH_ROWS + 1))
done <<<"$TABLES"
[ "$WITH_ROWS" -ge "$MIN_TABLES_WITH_ROWS" ] || die "only $WITH_ROWS of the first tables have rows (need $MIN_TABLES_WITH_ROWS)"

log "restore test PASSED for set $LATEST ($WITH_ROWS tables with rows)"
WELL=yes
