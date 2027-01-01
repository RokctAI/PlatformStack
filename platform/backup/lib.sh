# shellcheck shell=bash
# Shared by backup.sh, restore_test.sh, look.sh and install.sh. Sourced, never run directly.
# Secrets come from /etc/rokct/backup.env (root-only, written by install.sh from Occultation production.env via
# platform/.env). The file is read line by line, never sourced, and values are never printed.

REPO_OWNER=RokctAI
REPO_NAME=platform-backups
BACKUP_ENV_FILE=${ROKCT_BACKUP_ENV:-/etc/rokct/backup.env}
# shellcheck disable=SC2034 # used by the scripts that source this file
KIT=${ROKCT_BACKUP_KIT:-/usr/local/lib/rokct-backup/backupkit.py}
# shellcheck disable=SC2034
BACKUP_TZ=Africa/Johannesburg
# Where the backups stay while BACKUP_PASSPHRASE is empty (Ray 2026-12-23): on this server, root only, the newest few.
# Once it is filled in, an encrypted copy goes to GitHub instead.
LOCAL_DIR=${ROKCT_BACKUP_LOCAL:-/var/backups/rokct/nightly}
# shellcheck disable=SC2034
LOCAL_KEEP=3
STATE_DIR=${ROKCT_BACKUP_STATE:-/var/lib/rokct-backup}
# shellcheck disable=SC2034
HUB_APP_PREFIX=platform-app-
# There while this server rests before a move (rest.sh): everything but the database is stopped, on purpose.
# shellcheck disable=SC2034
RESTING=${ROKCT_RESTING:-/etc/rokct/resting}

log() { printf 'rokct-backup: %s\n' "$*"; }
die() {
  printf 'rokct-backup: FAILED: %s\n' "$*" >&2
  exit 1
}

# How a run ended, for look.sh (agent queue item 900): called when backup.sh or restore_test.sh ends, however that comes.
# A disk with no room left can't take it, and then the age of the last good run says so.
ended() { # <backup|restore> <yes|no>
  mkdir -p -m 0700 "$STATE_DIR" 2>/dev/null || return 0
  { echo "$2" >"$STATE_DIR/$1-last"; } 2>/dev/null || true
  [ "$2" != yes ] || { date +%s >"$STATE_DIR/$1-good"; } 2>/dev/null || true
}

# Where a backup is, for look.sh (agent queue item 1165): backup.sh writes a word before each step, so also a run that is
# killed leaves it behind; a copy that is whole takes it away. Only words of this list are ever shown, in public logs too:
# never an error's own text, a name or a size.
AT_FILE="$STATE_DIR/backup-at"
at() { # <step>; does nothing outside backup.sh
  [ "${TELLS_WHERE:-no}" = yes ] || return 0
  mkdir -p -m 0700 "$STATE_DIR" 2>/dev/null || return 0
  { echo "$1" >"$AT_FILE"; } 2>/dev/null || true
}
# shellcheck disable=SC2034 # read by look.sh
declare -A STEPS=(
  [tools]="before it began: a program that it needs is missing, or Docker didn't answer"
  [settings]="before it began: its password or its GitHub token is not on the server"
  [turn]="while it waited for an update to finish"
  [find]="while it looked for the hub, the Sticks and their files"
  [folder]="while it made a folder to work in"
  [measure]="while it worked out how big the copy gets"
  [room]="because the server has too little free disk for a copy"
  [full]="because the server's disk was full"
  [databases]="while it copied the databases"
  ["hub-files"]="while it copied the hub's files"
  ["stick-files"]="while it copied the Sticks' files"
  [mail]="while it copied the mailboxes and the mail server's signing keys"
  [check]="while it checked the finished copy"
  [keep]="while it put the finished copy away on the server"
  [ask]="the copy was ready, but GitHub didn't answer"
  [token]="the copy was ready, but GitHub doesn't accept the token"
  [unseen]="the copy was ready, but the token can't see the backups' repo"
  [open]="the copy was ready, but the backups' repo is not private, so nothing was sent"
  [pack]="the copy was ready, but it could not be put in order for GitHub"
  [send]="the copy was ready, but sending it to GitHub failed"
  ["no-write"]="the copy was ready, but the token may not write to the backups' repo"
  ["too-big"]="the copy was ready, but GitHub found it too big"
  [tidy]="after the copy was sent, while it cleared older ones away"
)

# One update at a time (agent queue item 707): the same lock as the updates (scripts/pulsar_deploy_run.sh). A process of
# its own holds it, for TURN_HOLDS seconds at most, so a backup that hangs never keeps an update waiting longer. When no
# turn comes within TURN_WAITS seconds the backup goes ahead: a copy beside an update is better than none.
TURN_LOCK=${ROKCT_DEPLOY_LOCK:-/run/rokct-deploy.lock}
TURNS=${ROKCT_TURNS:-/run/rokct-turns}
TURN_WAITS=${ROKCT_BACKUP_WAITS:-4500}
TURN_HOLDS=${ROKCT_BACKUP_HOLDS:-2700}
TURN_PID=
turn_take() { # <who>
  local i
  mkdir -p -m 0700 "$TURNS"
  rm -f "$TURNS/backup"
  # shellcheck disable=SC2016 # read by the inner shell
  flock -o -w "$TURN_WAITS" "$TURN_LOCK" sh -c 'echo "$1|$(date +%s)|$2" >"$3/now"; : >"$3/backup"; exec sleep "$2"' \
    turn "$1" "$TURN_HOLDS" "$TURNS" </dev/null >/dev/null 2>&1 &
  TURN_PID=$!
  for ((i = 0; ; i++)); do
    [ ! -e "$TURNS/backup" ] || return 0
    kill -0 "$TURN_PID" 2>/dev/null || break
    [ $i -ne 2 ] || log "waiting for an update that is running"
    sleep 1
  done
  TURN_PID=
  log "an update is still running after $((TURN_WAITS / 60)) minutes; the backup goes ahead beside it"
}
turn_end() { # does nothing when there is no turn to end
  [ -n "$TURN_PID" ] || return 0
  if kill -0 "$TURN_PID" 2>/dev/null; then
    rm -f "$TURNS/now"
    pkill -P "$TURN_PID" 2>/dev/null || true # the sleep, and the lock with it
    kill "$TURN_PID" 2>/dev/null || true
    wait "$TURN_PID" 2>/dev/null || true
  fi
  rm -f "$TURNS/backup"
  TURN_PID=
}

env_value() {
  local v
  v=$(grep -m1 "^$1=" "$BACKUP_ENV_FILE" 2>/dev/null | cut -d= -f2- | tr -d '\r') || true
  printf '%s' "$v"
}

load_secrets() {
  [ -r "$BACKUP_ENV_FILE" ] || die "$BACKUP_ENV_FILE is missing; the deploy writes it"
  BACKUP_PASSPHRASE=$(env_value BACKUP_PASSPHRASE)
  MONOREPO_PAT=$(env_value MONOREPO_PAT)
  export BACKUP_PASSPHRASE
  # EXT is the ending of a sealed piece; a backup that stays here is not sealed, so it can be opened without a password.
  if [ -n "$BACKUP_PASSPHRASE" ]; then
    OFFSITE=yes EXT=.enc
    [ -n "$MONOREPO_PAT" ] || die "MONOREPO_PAT is empty in $BACKUP_ENV_FILE"
  else
    OFFSITE=no EXT=
    log "BACKUP_PASSPHRASE is empty: the backup stays on this server and nothing leaves it"
  fi
}
seal() { # <file>: stdin into <file>$EXT
  if [ "$OFFSITE" = yes ]; then
    openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:BACKUP_PASSPHRASE -out "$1$EXT"
  else cat >"$1"; fi
}
unseal() { # <sealed file> to stdout
  if [ "$OFFSITE" = yes ]; then openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:BACKUP_PASSPHRASE -in "$1"; else cat "$1"; fi
}
local_sets() { # the backups on this server, newest first
  find "$LOCAL_DIR" -mindepth 1 -maxdepth 1 -type d -name '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' -printf '%f\n' 2>/dev/null | sort -r || true
}
prune_local() { # <how many to keep>
  local old
  local_sets | tail -n +"$(($1 + 1))" | while read -r old; do rm -rf "${LOCAL_DIR:?}/${old:?}"; done
}

# The token is passed to curl through a config file descriptor, never on a command line. The <( ) stands on curl's own line:
# kept in a variable first, bash closes it before curl can read it, and no copy ever leaves the server (27 Dec 2026).
gh_api() { # gh_api <method> <url> [json-body]; sets GH_STATUS and GH_BODY
  local method=$1 url=$2 body=${3:-} out
  out=$(mktemp)
  local args=(-sS -o "$out" -w '%{http_code}' -X "$method")
  [ -n "$body" ] && args+=(-H 'Content-Type: application/json' --data "$body")
  GH_STATUS=$(curl "${args[@]}" -K <(printf 'header = "Authorization: token %s"\nheader = "Accept: application/vnd.github+json"\n' \
    "$MONOREPO_PAT") "$url") || GH_STATUS=000
  GH_BODY=$(cat "$out")
  rm -f "$out"
}

# The repo must exist and be PRIVATE. Missing: created here with MONOREPO_PAT. Anything else fails loudly.
ensure_private_repo() {
  at ask
  gh_api GET "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME"
  case "$GH_STATUS" in
  200)
    at open
    printf '%s' "$GH_BODY" | grep -q '"private": *true' || die "$REPO_OWNER/$REPO_NAME is not private; refusing to push backups"
    ;;
  404)
    at unseen
    log "$REPO_OWNER/$REPO_NAME does not exist; creating it as a private repo"
    gh_api POST "https://api.github.com/orgs/$REPO_OWNER/repos" "{\"name\":\"$REPO_NAME\",\"private\":true}"
    [ "$GH_STATUS" = 201 ] || die "could not create $REPO_OWNER/$REPO_NAME (HTTP $GH_STATUS); create it as private by hand, then rerun"
    log "created $REPO_OWNER/$REPO_NAME (private)"
    ;;
  401 | 403)
    at token
    die "GitHub answered HTTP $GH_STATUS for $REPO_OWNER/$REPO_NAME; check MONOREPO_PAT"
    ;;
  *) die "GitHub answered HTTP $GH_STATUS for $REPO_OWNER/$REPO_NAME; check MONOREPO_PAT" ;;
  esac
}

# Git over HTTPS: the PAT goes in as a basic-auth header via the environment, so it is never written to .git/config.
git_auth_env() {
  local b64
  b64=$(printf 'x-access-token:%s' "$MONOREPO_PAT" | base64 | tr -d '\n')
  export GIT_CONFIG_COUNT=1
  export GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader"
  export GIT_CONFIG_VALUE_0="Authorization: basic $b64"
  export GIT_TERMINAL_PROMPT=0
}

repo_url() { printf 'https://github.com/%s/%s.git' "$REPO_OWNER" "$REPO_NAME"; }

# Working copy in $1 at the repo's current main (shallow); empty history when the repo has no commits yet.
clone_backup_repo() {
  local dir=$1
  git_auth_env
  git init -q -b main "$dir"
  git -C "$dir" remote add origin "$(repo_url)"
  if git -C "$dir" fetch -q --depth 1 origin main 2>/dev/null; then
    git -C "$dir" checkout -q -B main FETCH_HEAD
  else
    log "$REPO_NAME has no commits yet; starting an empty history"
  fi
}

# A push whose refusal is told apart. What git says goes to the journal as before; it never holds the token.
send() { # <repo folder> <git push arguments>
  local said dir=$1
  shift
  at send
  if said=$(LC_ALL=C git -C "$dir" push -q "$@" 2>&1); then return 0; fi
  printf '%s\n' "$said" >&2
  if grep -qiE 'returned error: 40[13]|permission to .* denied|write access to repository not granted|authentication failed' <<<"$said"; then
    at no-write
  elif grep -qiE 'GH001|exceeds GitHub|pack exceeds|returned error: 413' <<<"$said"; then
    at too-big
  fi
  return 1
}

need_cmds() {
  local c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || die "required command not found on this host: $c"
  done
}

# What a backup would hold, so a night with no changes can skip the upload (Ray 2026-12-18: "why not backup if there
# are new changes?"). A dump or an encrypted file differs every night even when nothing changed (it carries the time
# it was made), so these read the data itself: every table's row count and a checksum of its rows, and the hub files'
# names, sizes and change times. logs/ and run/ change every night and are left out of the comparison (still backed
# up). Both print sorted lines; backup.sh hashes them together.
fingerprint_db() { # container database -> "database/schema.table|rows|md5" lines
  docker exec -i "$1" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d "$2" <<'SQL' | sort | sed "s|^|$2/|"
SET TimeZone = 'UTC';
SET DateStyle = 'ISO, YMD';
SET IntervalStyle = 'postgres';
SET extra_float_digits = 3;
SET bytea_output = 'hex';
SELECT format('SELECT %L || ''|'' || count(*) || ''|'' || md5(coalesce(string_agg(md5(t::text), '''' ORDER BY md5(t::text)), '''')) FROM %I.%I t',
              schemaname || '.' || tablename, schemaname, tablename)
FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
ORDER BY 1
\gexec
SQL
}

fingerprint_volume() { # volume image -> "path|size|mtime" lines for every file outside logs/ and run/
  docker run --rm --network none -v "$1:/v:ro" "$2" sh -c \
    'cd /v && find . \( -path ./logs -o -path ./run \) -prune -o -type f -exec stat -c "%n|%s|%Y" {} + | sort'
}

# The Sticks' own folders, as a tar stream: all of the engine's volume ($1, its folder on this server) but the secrets,
# which go in a piece of their own, and caches and installed packages, which come back by themselves. The Sticks go on
# working meanwhile: the server's own (GNU) tar fills up a file that shrinks and says 1 for one that changed or went
# away, where Alpine's would break off in the middle.
tar_engine_files() {
  local rc=0
  tar -C "$1" -cf - --anchored --exclude=./secrets --no-anchored --exclude=node_modules --exclude=.cache --exclude=.npm \
    --exclude=Cache --exclude='Code Cache' --exclude=GPUCache --ignore-failed-read --warning=no-file-changed . || rc=$?
  [ "$rc" -le 1 ]
}

# The mail server's two volumes (docker-compose.yml, hub-mail): its settings with the signing keys that our domains' DNS names,
# and the mailboxes. Their folders on this server; nothing where there is no mail server.
# shellcheck disable=SC2034
MAIL_KEYS_VOLUME=platform_control-exim4-config MAIL_BOXES_VOLUME=platform_control-exim4-mailboxes
folder_of_volume() { # <volume>
  local at
  at=$(docker volume inspect -f '{{.Mountpoint}}' "$1" 2>/dev/null) || return 0
  [ ! -d "$at" ] || echo "$at"
}
# Mail goes on coming in meanwhile, as with the Sticks' files above.
tar_folder() { # <folder> <what in it>
  local rc=0
  tar -C "$1" -cf - --ignore-failed-read --warning=no-file-changed "$2" || rc=$?
  [ "$rc" -le 1 ]
}
fingerprint_folder() { (cd "$1" && find "$2" -type f -exec stat -c "%n|%s|%Y" {} + | sort); }

fingerprint_engine_volume() { # volume image -> "path|size|mtime" lines of the secrets and the Sticks' folders
  docker run --rm --network none -v "$1:/v:ro" "$2" sh -c \
    'cd /v && find ./secrets ./home \( -name node_modules -o -name .cache -o -name .npm -o -name .browser \) -prune -o -type f -exec stat -c "%n|%s|%Y" {} + | sort'
}
