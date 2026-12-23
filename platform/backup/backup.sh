#!/usr/bin/env bash
# Daily encrypted backup of the production VPS to the private repo RokctAI/platform-backups.
# Runs ON the VPS from systemd (rokct-backup.timer, 01:30 Africa/Johannesburg). It is not a GitHub workflow.
# Covers: every database in platform-db-1 (hub and tenants; not postgres or templates; the engine's sticks_shared
# too, since it moved there: scripts/engine_db_move.sh), sticks_shared in sticks-engine-postgres-1 while that
# container still runs (before the move, or after a move that failed), the hub files volume (mounted at /srv/pulsar in the hub app),
# and the engine's volume (mounted at /data): its secrets, without which a restored engine database can't be read, and
# the Sticks' own folders without caches. Each piece is
# encrypted with openssl (AES-256, passphrase BACKUP_PASSPHRASE) before it leaves the host, split into parts of
# at most 90 MB, and committed under YYYY-MM-DD/ with a MANIFEST.json (sizes and sha256).
# A night with no changes since the last push is skipped; Sunday always makes a full copy.
# Retention: newest 7 dated folders plus the newest 4 Sunday folders. On Sundays the history is squashed to one
# commit, so deleted folders are no longer reachable and the repo stays near the size of one retained set.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"

HUB_DB_CONTAINER=platform-db-1
HUB_APP_PREFIX=platform-app-
ENGINE_DB_CONTAINER=sticks-engine-postgres-1
ENGINE_DB=sticks_shared
ENGINE_CONTAINER=${STICKS_ENGINE_CONTAINER:-rokct-sticks-engine}
WORK_ROOT=${ROKCT_BACKUP_WORK:-/var/tmp/rokct-backup}
ALPINE=alpine:3.20

trap 'log "FAILED at line $LINENO (exit $?)" >&2' ERR

need_cmds docker git openssl python3 curl base64 df tar
docker info >/dev/null 2>&1 || die "docker daemon is not reachable"
load_secrets

# Not beside an update (agent queue item 707): one that replaces the database or the hub in the middle of the copy spoils
# it. Ends when the copy is made, before the upload.
turn_take "the nightly backup"
trap turn_end EXIT

[ "$(docker inspect -f '{{.State.Running}}' "$HUB_DB_CONTAINER" 2>/dev/null)" = true ] || die "container $HUB_DB_CONTAINER is not running"
# The engine's own Postgres is switched off once its database moved into the hub Postgres (kept as the way back).
ENGINE_DB_OWN=no
if [ "$(docker inspect -f '{{.State.Running}}' "$ENGINE_DB_CONTAINER" 2>/dev/null)" = true ]; then ENGINE_DB_OWN=yes; fi
HUB_APP=$(docker ps --filter "name=^${HUB_APP_PREFIX}" --format '{{.Names}}' | head -1)
[ -n "$HUB_APP" ] || die "no running ${HUB_APP_PREFIX}* container for the hub files"
HUB_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/srv/pulsar"}}{{.Name}}{{end}}{{end}}' "$HUB_APP")
[ -n "$HUB_VOLUME" ] || die "$HUB_APP does not mount /srv/pulsar"
# Read from the container also when it is stopped; the backup fails loudly when there is none.
ENGINE_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$ENGINE_CONTAINER" 2>/dev/null) || ENGINE_VOLUME=
[ -n "$ENGINE_VOLUME" ] || die "$ENGINE_CONTAINER does not mount /data"

DATE=$(TZ=$BACKUP_TZ date +%F)
DOW=$(TZ=$BACKUP_TZ date +%u)
mkdir -p "$WORK_ROOT"
WORK=$(mktemp -d "$WORK_ROOT/run.XXXXXX")
trap 'turn_end; rm -rf "${WORK:?}"' EXIT
SET="$WORK/set"
REPO="$WORK/repo"
mkdir -p "$SET"

HUB_DBS=$(docker exec "$HUB_DB_CONTAINER" psql -U postgres -At -c \
  "select datname from pg_database where not datistemplate and datname <> 'postgres' order by 1") || die "cannot list databases in $HUB_DB_CONTAINER"
[ -n "$HUB_DBS" ] || die "no databases found in $HUB_DB_CONTAINER"

# Skip a night with no changes (Ray 2026-12-18): compare what this backup would hold with the last one pushed. Sunday
# always makes a full copy anyway, and when the comparison cannot be worked out the backup simply runs.
STATE_DIR=${ROKCT_BACKUP_STATE:-/var/lib/rokct-backup}
FP_FILE="$STATE_DIR/last-fingerprint"
FP=$({
  set -e # a read that fails makes the comparison fail, so the backup runs
  while read -r db; do fingerprint_db "$HUB_DB_CONTAINER" "$db"; done <<<"$HUB_DBS"
  if [ "$ENGINE_DB_OWN" = yes ]; then fingerprint_db "$ENGINE_DB_CONTAINER" "$ENGINE_DB"; fi
  fingerprint_volume "$HUB_VOLUME" "$ALPINE"
  fingerprint_engine_volume "$ENGINE_VOLUME" "$ALPINE"
} | sha256sum | cut -d' ' -f1) || FP=
if [ -n "$FP" ] && [ "$DOW" != 7 ] && [ "$FP" = "$(cat "$FP_FILE" 2>/dev/null || true)" ]; then
  log "nothing changed since the last backup; skipped (Sunday always makes a full copy)"
  exit 0
fi

# Free space: abort unless the disk holds twice the expected size (database sizes plus the volume, uncompressed).
EST=0
while read -r db; do
  s=$(docker exec "$HUB_DB_CONTAINER" psql -U postgres -At -c "select pg_database_size('$db')") || die "size of $db"
  EST=$((EST + s))
done <<<"$HUB_DBS"
if [ "$ENGINE_DB_OWN" = yes ]; then
  s=$(docker exec "$ENGINE_DB_CONTAINER" psql -U postgres -At -c "select pg_database_size('$ENGINE_DB')") || die "size of $ENGINE_DB"
  EST=$((EST + s))
fi
VOL_BYTES=$(docker run --rm --network none -v "$HUB_VOLUME:/v:ro" "$ALPINE" du -sb /v | cut -f1) || die "cannot measure $HUB_VOLUME"
EST=$((EST + VOL_BYTES))
VOL_BYTES=$(docker run --rm --network none -v "$ENGINE_VOLUME:/v:ro" "$ALPINE" du -sb /v | cut -f1) || die "cannot measure $ENGINE_VOLUME"
EST=$((EST + VOL_BYTES))
FREE=$(df -B1 --output=avail "$WORK_ROOT" | tail -1 | tr -d ' ')
log "expected size $EST bytes, free $FREE bytes"
[ "$FREE" -ge $((EST * 2)) ] || die "not enough free disk on $WORK_ROOT: need $((EST * 2)) bytes, have $FREE"

# Low priority: the host side of every step runs under nice/ionice; pg_dump also runs nice 19 inside its container
# when the image has nice.
LOW=(nice -n 19 ionice -c3)
INNER=()
docker exec "$HUB_DB_CONTAINER" sh -c 'command -v nice' >/dev/null 2>&1 && INNER=(nice -n 19)
encrypt() { "${LOW[@]}" openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:BACKUP_PASSPHRASE -out "$1"; }

while read -r db; do
  log "dumping hub database $db"
  docker exec "$HUB_DB_CONTAINER" "${INNER[@]}" pg_dump -U postgres -Fc -d "$db" | encrypt "$SET/hub-db-$db.pgdump.enc"
done <<<"$HUB_DBS"

if [ "$ENGINE_DB_OWN" = yes ]; then
  log "dumping engine database $ENGINE_DB from $ENGINE_DB_CONTAINER"
  docker exec "$ENGINE_DB_CONTAINER" pg_dump -U postgres -Fc -d "$ENGINE_DB" | encrypt "$SET/engine-db-$ENGINE_DB.pgdump.enc"
fi

log "archiving hub files volume $HUB_VOLUME"
docker run --rm --network none -v "$HUB_VOLUME:/v:ro" "$ALPINE" tar -C /v -cf - . | encrypt "$SET/hub-files.tar.enc"

# The secrets must be whole; the Sticks' folders may change during the copy (tar_engine_files).
log "archiving engine volume $ENGINE_VOLUME"
docker run --rm --network none -v "$ENGINE_VOLUME:/v:ro" "$ALPINE" tar -C /v -cf - secrets | encrypt "$SET/engine-secrets.tar.enc"
ENGINE_DIR=$(docker volume inspect -f '{{.Mountpoint}}' "$ENGINE_VOLUME") || die "cannot find the folder of $ENGINE_VOLUME"
tar_engine_files "$ENGINE_DIR" | encrypt "$SET/engine-files.tar.enc"

# Split anything over 90 MB, then write the manifest over the final part files and check it.
for f in "$SET"/*.enc; do
  python3 "$KIT" split "$f" >/dev/null
done
python3 "$KIT" manifest "$SET" "$DATE" >/dev/null
python3 "$KIT" verify "$SET" >/dev/null || die "the new set does not verify against its own manifest"
log "encrypted set ready: $(find "$SET" -type f | wc -l) entries"

turn_end
ensure_private_repo
clone_backup_repo "$REPO"
mkdir -p "$REPO/$DATE"
rm -rf "${REPO:?}/${DATE:?}"
mv "$SET" "$REPO/$DATE"
python3 "$KIT" rotate "$REPO" --apply

GIT_ID=(-c user.name="Platform backup" -c user.email="platform-backup@users.noreply.github.com")
git -C "$REPO" add -A
git -C "$REPO" "${GIT_ID[@]}" commit -q -m "backup $DATE" || die "git commit failed"
git -C "$REPO" push -q origin HEAD:main || die "git push to $REPO_OWNER/$REPO_NAME failed"

if [ "$DOW" = 7 ]; then
  log "Sunday: squashing $REPO_NAME history to one commit"
  git -C "$REPO" "${GIT_ID[@]}" checkout -q --orphan squashed
  git -C "$REPO" "${GIT_ID[@]}" commit -q -m "snapshot $DATE (history squashed weekly)"
  git -C "$REPO" push -q -f origin squashed:main || die "weekly squash push failed"
fi

if [ -n "$FP" ]; then
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  printf '%s\n' "$FP" >"$FP_FILE"
  chmod 600 "$FP_FILE"
fi
log "backup $DATE pushed to $REPO_OWNER/$REPO_NAME"
