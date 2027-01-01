#!/usr/bin/env bash
# Daily encrypted backup of the production VPS to the private repo RokctAI/platform-backups.
# Runs ON the VPS from systemd (rokct-backup.timer, 01:30 Africa/Johannesburg). It is not a GitHub workflow.
# Covers: every database in platform-db-1 (hub and tenants; not postgres or templates; the engine's sticks_shared
# too, since it moved there: scripts/engine_db_move.sh), sticks_shared in sticks-engine-postgres-1 while that
# container still runs (before the move, or after a move that failed), the hub files volume (mounted at /srv/pulsar in the hub app),
# the engine's volume (mounted at /data): its secrets, without which a restored engine database can't be read, and
# the Sticks' own folders without caches, and of the mail server the signing keys and the mailboxes. Each piece is
# encrypted with openssl (AES-256, passphrase BACKUP_PASSPHRASE) before it leaves the host, split into parts of
# at most 90 MB, and committed under YYYY-MM-DD/ with a MANIFEST.json (sizes and sha256).
# A night with no changes since the last push is skipped; Sunday always makes a full copy.
# Retention: newest 7 dated folders plus the newest 4 Sunday folders. On Sundays the history is squashed to one
# commit, so deleted folders are no longer reachable and the repo stays near the size of one retained set.
# WHILE BACKUP_PASSPHRASE IS EMPTY nothing leaves the server (Ray 2026-12-23): the same pieces, not encrypted, stay in
# /var/backups/rokct/nightly, root only, the newest 3. The first night with a passphrase sends a full copy to GitHub.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"

HUB_DB_CONTAINER=platform-db-1
ENGINE_DB_CONTAINER=sticks-engine-postgres-1
ENGINE_DB=sticks_shared
ENGINE_CONTAINER=${STICKS_ENGINE_CONTAINER:-rokct-sticks-engine}
WORK_ROOT=${ROKCT_BACKUP_WORK:-/var/tmp/rokct-backup}
ALPINE=alpine:3.20

trap 'log "FAILED at line $LINENO (exit $?)" >&2' ERR
WELL=no WORK=
# for at() in lib.sh
TELLS_WHERE=yes
# WELL is yes only where the script says that the copy is whole, so a run that is stopped halfway never counts. "later" is
# neither well nor a fault: nothing was sent, on purpose.
finish() {
  local left
  turn_end
  if [ -n "$WORK" ]; then
    left=$(df -B1 --output=avail "$WORK_ROOT" 2>/dev/null | tail -1 | tr -d ' ') || left=
    rm -rf "${WORK:?}"
    [ "$WELL" = yes ] || ! [[ "$left" =~ ^[0-9]+$ ]] || [ "$left" -ge 1048576 ] || at full
  fi
  [ "$WELL" = no ] || rm -f "$AT_FILE"
  ended backup "$WELL"
}
trap finish EXIT

at tools
need_cmds docker git openssl python3 curl base64 df tar
docker info >/dev/null 2>&1 || die "docker daemon is not reachable"
at settings
load_secrets

# Not beside an update (agent queue item 707): one that replaces the database or the hub in the middle of the copy spoils
# it. Ends when the copy is made, before the upload.
at turn
turn_take "the nightly backup"
at find

[ "$(docker inspect -f '{{.State.Running}}' "$HUB_DB_CONTAINER" 2>/dev/null)" = true ] || die "container $HUB_DB_CONTAINER is not running"
# The engine's own Postgres is switched off once its database moved into the hub Postgres (kept as the way back).
ENGINE_DB_OWN=no
if [ "$(docker inspect -f '{{.State.Running}}' "$ENGINE_DB_CONTAINER" 2>/dev/null)" = true ]; then ENGINE_DB_OWN=yes; fi
HUB_APP=$(docker ps --filter "name=^${HUB_APP_PREFIX}" --format '{{.Names}}' | head -1)
# On a server that rests (rest.sh) the hub is stopped on purpose, and its container still says where the files are.
if [ -z "$HUB_APP" ] && [ -e "$RESTING" ]; then HUB_APP=$(docker ps -a --filter "name=^${HUB_APP_PREFIX}" --format '{{.Names}}' | head -1); fi
[ -n "$HUB_APP" ] || die "no running ${HUB_APP_PREFIX}* container for the hub files"
HUB_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/srv/pulsar"}}{{.Name}}{{end}}{{end}}' "$HUB_APP")
[ -n "$HUB_VOLUME" ] || die "$HUB_APP does not mount /srv/pulsar"
# Read from the container also when it is stopped; the backup fails loudly when there is none.
ENGINE_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$ENGINE_CONTAINER" 2>/dev/null) || ENGINE_VOLUME=
[ -n "$ENGINE_VOLUME" ] || die "$ENGINE_CONTAINER does not mount /data"

MAIL_KEYS=$(folder_of_volume "$MAIL_KEYS_VOLUME")
[ -d "$MAIL_KEYS/dkim" ] || MAIL_KEYS=
MAIL_BOXES=$(folder_of_volume "$MAIL_BOXES_VOLUME")

DATE=$(TZ=$BACKUP_TZ date +%F)
DOW=$(TZ=$BACKUP_TZ date +%u)
at folder
mkdir -p "$WORK_ROOT"
WORK=$(mktemp -d "$WORK_ROOT/run.XXXXXX")
SET="$WORK/set"
REPO="$WORK/repo"
mkdir -p "$SET"

at find
HUB_DBS=$(docker exec "$HUB_DB_CONTAINER" psql -U postgres -At -c \
  "select datname from pg_database where not datistemplate and datname <> 'postgres' order by 1") || die "cannot list databases in $HUB_DB_CONTAINER"
[ -n "$HUB_DBS" ] || die "no databases found in $HUB_DB_CONTAINER"

# Skip a night with no changes (Ray 2026-12-18): compare what this backup would hold with the last one pushed. Sunday
# always makes a full copy anyway, and when the comparison cannot be worked out the backup simply runs.
FP_FILE="$STATE_DIR/last-fingerprint"
# Of its own, so the first night with a password is never skipped for a copy that never left the server.
[ "$OFFSITE" = yes ] || FP_FILE="$STATE_DIR/last-fingerprint-local"
FP=$({
  set -e # a read that fails makes the comparison fail, so the backup runs
  while read -r db; do fingerprint_db "$HUB_DB_CONTAINER" "$db"; done <<<"$HUB_DBS"
  if [ "$ENGINE_DB_OWN" = yes ]; then fingerprint_db "$ENGINE_DB_CONTAINER" "$ENGINE_DB"; fi
  fingerprint_volume "$HUB_VOLUME" "$ALPINE"
  fingerprint_engine_volume "$ENGINE_VOLUME" "$ALPINE"
  if [ -n "$MAIL_KEYS" ]; then fingerprint_folder "$MAIL_KEYS" dkim; fi
  if [ -n "$MAIL_BOXES" ]; then fingerprint_folder "$MAIL_BOXES" .; fi
} | sha256sum | cut -d' ' -f1) || FP=
if [ -n "$FP" ] && [ "$DOW" != 7 ] && [ "$FP" = "$(cat "$FP_FILE" 2>/dev/null || true)" ] &&
  { [ "$OFFSITE" = yes ] || [ -n "$(local_sets)" ]; }; then
  log "nothing changed since the last backup; skipped (Sunday always makes a full copy)"
  WELL=yes # the last copy holds all of today
  exit 0
fi

at measure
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
if [ -n "$MAIL_BOXES" ]; then
  VOL_BYTES=$(du -sb "$MAIL_BOXES" 2>/dev/null | cut -f1) || true # a mail that is taken away meanwhile is no fault
  EST=$((EST + ${VOL_BYTES:-0}))
fi
[ "$OFFSITE" = yes ] || prune_local $((LOCAL_KEEP - 1)) # the new one makes it full again
FREE=$(df -B1 --output=avail "$WORK_ROOT" | tail -1 | tr -d ' ')
log "expected size $EST bytes, free $FREE bytes"
NEED=$((EST * 2))
[ "$OFFSITE" = yes ] || NEED=$((NEED + 2147483648)) # it stays, so the server keeps 2 GB of its own
at room
[ "$FREE" -ge "$NEED" ] || die "not enough free disk on $WORK_ROOT: need $NEED bytes, have $FREE"

at databases
# Low priority: the whole service runs at nice 19 and idle disk time (install.sh); pg_dump also runs nice 19 inside its
# container when the image has nice.
INNER=()
docker exec "$HUB_DB_CONTAINER" sh -c 'command -v nice' >/dev/null 2>&1 && INNER=(nice -n 19)

while read -r db; do
  log "dumping hub database $db"
  docker exec "$HUB_DB_CONTAINER" "${INNER[@]}" pg_dump -U postgres -Fc -d "$db" | seal "$SET/hub-db-$db.pgdump"
done <<<"$HUB_DBS"

if [ "$ENGINE_DB_OWN" = yes ]; then
  log "dumping engine database $ENGINE_DB from $ENGINE_DB_CONTAINER"
  docker exec "$ENGINE_DB_CONTAINER" pg_dump -U postgres -Fc -d "$ENGINE_DB" | seal "$SET/engine-db-$ENGINE_DB.pgdump"
fi

at hub-files
log "archiving hub files volume $HUB_VOLUME"
docker run --rm --network none -v "$HUB_VOLUME:/v:ro" "$ALPINE" tar -C /v -cf - . | seal "$SET/hub-files.tar"

at stick-files
# The secrets must be whole; the Sticks' folders may change during the copy (tar_engine_files).
log "archiving engine volume $ENGINE_VOLUME"
docker run --rm --network none -v "$ENGINE_VOLUME:/v:ro" "$ALPINE" tar -C /v -cf - secrets | seal "$SET/engine-secrets.tar"
ENGINE_DIR=$(docker volume inspect -f '{{.Mountpoint}}' "$ENGINE_VOLUME") || die "cannot find the folder of $ENGINE_VOLUME"
tar_engine_files "$ENGINE_DIR" | seal "$SET/engine-files.tar"

at mail
if [ -n "$MAIL_KEYS" ]; then tar_folder "$MAIL_KEYS" dkim | seal "$SET/mail-keys.tar"; fi
if [ -n "$MAIL_BOXES" ]; then tar_folder "$MAIL_BOXES" . | seal "$SET/mail-boxes.tar"; fi

at check
# Split anything over 90 MB for GitHub, then write the manifest over the final part files and check it.
if [ "$OFFSITE" = yes ]; then
  for f in "$SET"/*.enc; do
    python3 "$KIT" split "$f" >/dev/null
  done
fi
python3 "$KIT" manifest "$SET" "$DATE" >/dev/null
python3 "$KIT" verify "$SET" >/dev/null || die "the new set does not verify against its own manifest"
log "set ready: $(find "$SET" -type f | wc -l) entries"

turn_end
save_fingerprint() {
  [ -n "$FP" ] || return 0
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  printf '%s\n' "$FP" >"$FP_FILE"
  chmod 600 "$FP_FILE"
}

if [ "$OFFSITE" = no ]; then
  at keep
  mkdir -p "$LOCAL_DIR"
  chmod 700 "$LOCAL_DIR"
  rm -rf "$LOCAL_DIR/new"
  mv "$SET" "$LOCAL_DIR/new"
  sync -f "$LOCAL_DIR"
  rm -rf "${LOCAL_DIR:?}/${DATE:?}"
  mv "$LOCAL_DIR/new" "$LOCAL_DIR/$DATE"
  prune_local "$LOCAL_KEEP"
  save_fingerprint
  log "backup $DATE kept on this server only; nothing left it (BACKUP_PASSPHRASE is empty)"
  WELL=yes
  exit 0
fi

ensure_private_repo
at pack
clone_backup_repo "$REPO"
# A server that never sent a copy and finds one of today: that one is of the server before it (bring_back.sh), maybe the
# only thing left of it. It stays, and this server sends its first copy tomorrow.
if [ -d "$REPO/$DATE" ] && [ ! -e "$STATE_DIR/last-fingerprint" ]; then
  log "today's copy in $REPO_NAME is another server's: it stays, and this server sends its first one tomorrow"
  WELL=later
  exit 0
fi
mkdir -p "$REPO/$DATE"
rm -rf "${REPO:?}/${DATE:?}"
mv "$SET" "$REPO/$DATE"
python3 "$KIT" rotate "$REPO" --apply

GIT_ID=(-c user.name="Platform backup" -c user.email="platform-backup@users.noreply.github.com")
git -C "$REPO" add -A
git -C "$REPO" "${GIT_ID[@]}" commit -q -m "backup $DATE" || die "git commit failed"
send "$REPO" origin HEAD:main || die "git push to $REPO_OWNER/$REPO_NAME failed"

if [ "$DOW" = 7 ]; then
  at tidy
  log "Sunday: squashing $REPO_NAME history to one commit"
  git -C "$REPO" "${GIT_ID[@]}" checkout -q --orphan squashed
  git -C "$REPO" "${GIT_ID[@]}" commit -q -m "snapshot $DATE (history squashed weekly)"
  git -C "$REPO" push -q -f origin squashed:main || die "weekly squash push failed"
fi

save_fingerprint
# The open copies from before the password: gone a week after the last of them was made.
find "$LOCAL_DIR" -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {} + 2>/dev/null || true
log "backup $DATE pushed to $REPO_OWNER/$REPO_NAME"
WELL=yes
