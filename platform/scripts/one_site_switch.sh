#!/usr/bin/env bash
# Copyright (c) 2026 ROKCT INTELLIGENCE (PTY) LTD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, version 3.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
#
# Switch day: one Pulsar site and database for the hub (Sticks Platforms) and every business (queue item 377). It does on
# the live server what the practice run (one_site_rehearsal.sh) does on copies; what both use is in one_site_lib.sh.
#
# NOTHING STARTS IT BY ITSELF. No deploy, timer or merge runs it. It runs only by hand, through the "One-site switch"
# workflow (pulsar-deploy-run one-site-switch), after Ray's yes for that day. Root only, from platform/.
#
#   check               looks and changes nothing: is everything in place for the switch? Exit 1 when something is not.
#   switch <words>      the switch. <words> must be "switch YYYY-MM-DD" with today's date (UTC), so an old command can't run again.
#   back <words>        goes back to how it was. <words> must be "go back YYYY-MM-DD". Once a business has signed up on the
#                       one site it also needs "and lose new businesses" at the end: see the point of no return below.
#   status              where a switch stands. Changes nothing.
#
# The switch, in order (each step is checked before the next one starts):
#    1 check                  everything "check" looks at; stops here with nothing changed
#    2 certificate, files     https for sp.<base>, and a copy of the hub's files, the Sticks' files and the engine's secrets
#                             (with the key that opens the chats), opened again as a test. Everything stays up
#    3 front door             the ingress learns the business addresses. Websites blink for a few seconds
#    4 pause the engine       no Stick is mid-step (POST /internal/drain, then no active run)
#    5 stop the hub           THE HUB IS DOWN FROM HERE: sign-in, the app and the Sticks. The websites stay up
#    6 backup                 both databases and the settings, taken now, so nothing newer exists; then restored into a spare
#                             Postgres and compared with the live ones table by table, row count by row count
#    7 engine rename          space "hub" becomes Sticks Platforms
#    8 move                   every hub record is sorted to Sticks Platforms, shared, or the platform's own, in one transaction
#    9 business mode          settings, migrate, Sticks Platforms, migrate again, and the first platform administrator
#   10 start the hub          web, job worker and scheduler; the addresses and the engine's calls are asked. Up again
#   11 public check           the same addresses through the front door, over https
#   12 resume the engine      Sticks work again. THE SWITCH IS DONE
#
# Going back. A step that fails (or a TERM) undoes the switch by itself: the engine gets its old name, the hub's
# database is put back from step 6's backup, the settings go back, the hub starts and the engine resumes. What the
# undo does is read from the server as it is, not from memory, so `back` also finishes the job after a reboot halfway.
# The moved database is never deleted: it is set aside as <name>_moved_<time>.
# Up to step 12 going back loses nothing, because the hub and the engine are closed to people from step 5.
# THE POINT OF NO RETURN is after step 12, and it is people, not the script: whatever is written to the hub after the
# switch is not in the backup, so `back` leaves it behind (in the set-aside database). Chats are kept: the engine is only
# renamed. Once a new business has signed up, or somebody has paid and waits for theirs, going back would take that away,
# so `back` then refuses unless told so.
#
# It keeps running when the connection drops: the work is done by a detached process, and the caller only follows it.
# This repo is public and so are its run logs: it prints counts, sizes, timings, HTTP codes and fixed text.
set -Eeuo pipefail

LABEL=rokct.one-site
LIVE_PG=${HUB_DB_CONTAINER:-platform-db-1}
ENGINE=${STICKS_ENGINE_CONTAINER:-rokct-sticks-engine}
ENGINE_DB=${STICKS_ENGINE_DB:-sticks_shared}
BACKUPS=${ONE_SITE_BACKUPS:-/var/backups/rokct}
STATE_DIR=${ONE_SITE_STATE_DIR:-/etc/rokct/one-site}
LOCK_DIR=${ONE_SITE_LOCK_DIR:-/run}
MEMINFO=${ONE_SITE_MEMINFO:-/proc/meminfo}
CERTS=${ONE_SITE_CERTS:-/etc/letsencrypt/live}
DRAIN_MAX=${ONE_SITE_DRAIN_MAX:-600}
WATCH=${ONE_SITE_WATCH:-10}
PG_MEM=768m
NEED_MEM_MB=1280 # the spare Postgres and 512 MB margin; the hub's own memory is free while it is stopped
ENV_FILE=.env
ENGINE_ENV_FILE=engine-hub.env # written whole by each deploy, which keeps Sticks Platforms' address (pulsar-deploy-run)
HOSTS_FILE=sites/routes/businesses.list
OUR_KEYS="PULSAR_MULTI_TENANT PULSAR_TENANT_BASE_DOMAIN BUSINESS_BASE_DOMAIN"

say() { echo "one-site: $*"; }
fail() {
  echo "::error title=One-site switch::$1" >&2
  exit 1
}
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=platform/scripts/one_site_lib.sh
. "$HERE/one_site_lib.sh"
cd "${ONE_SITE_PLATFORM_DIR:-.}"
[ -f docker-compose.yml ] || fail "run it from the platform folder"

mode=${1:-check}
words=${2:-}
today=$(date -u +%F)
case "$mode" in
check | status) ;;
switch) [ "$words" = "switch $today" ] || fail "nothing done: to run the switch, give the words \"switch <today's date>\"" ;;
back)
  case "$words" in
  "go back $today" | "go back $today and lose new businesses") ;;
  *) fail "nothing done: to go back, give the words \"go back <today's date>\"" ;;
  esac
  ;;
*) fail "unknown choice: use check, switch, back or status" ;;
esac

# ---- where a switch stands (STATE_DIR/state: phase, stamp, backup, one "key=value" per line) -------------------------
state() { sed -n "s/^$1=//p" "$STATE_DIR/state" 2>/dev/null | tail -1; }
set_state() { # phase
  (umask 077 && mkdir -p "$STATE_DIR" && printf 'phase=%s\nstamp=%s\nbackup=%s\nat=%s\n' "$1" "$stamp" "$backup" "$(date -u +%FT%TZ)" >"$STATE_DIR/state.tmp") &&
    mv "$STATE_DIR/state.tmp" "$STATE_DIR/state"
}

if [ "$mode" = status ]; then
  say "phase: $(state phase | grep . || echo "never run") ($(state at | grep . || echo "-"))"
  exit 0
fi

# ---- the switch and the way back run detached; this process only follows them ----------------------------------------
if [ "$mode" != check ] && [ -z "${ONE_SITE_WORKER:-}" ]; then
  mkdir -p "$BACKUPS" && chmod 700 "$BACKUPS"
  out=$BACKUPS/one-site-$mode-$(date -u +%Y%m%dT%H%M%SZ).out
  (umask 077 && : >"$out")
  ONE_SITE_WORKER=1 setsid bash "$HERE/$(basename "$0")" "$@" >"$out" 2>&1 </dev/null &
  worker=$!
  # A dropped connection or a cancelled run ends only this follower.
  tail -n +1 -f --pid="$worker" "$out" || true
  code=0
  wait "$worker" || code=$?
  exit "$code"
fi

exec 9>"$LOCK_DIR/rokct-one-site.lock"
flock -n 9 || fail "a one-site switch is already running"
# Every update holds this lock while it changes the server and waits for whoever has it (pulsar-deploy-run, take_turn);
# the note tells the one that waits for whom.
exec 8>"$LOCK_DIR/rokct-deploy.lock"
flock -n 8 || fail "a deploy is running: try again when it has finished"
turn=$LOCK_DIR/rokct-turns/now
mkdir -p -m 0700 "${turn%/*}" && printf 'the one-site %s|%s|3600\n' "$mode" "$(date +%s)" >"$turn"

start=$(date +%s)
stamp=$(date -u +%Y%m%dT%H%M%SZ)
backup=$BACKUPS/one-site-$stamp
R=rokct-one-site-$stamp
work=$(mktemp -d "${ONE_SITE_WORK_BASE:-/var/tmp}/$R.XXXXXX")
log=$work/detail.log
: >"$log"
step=start
down_at=""
touched="" # set once this run has begun to change the server
finished=""
elapsed() { echo $(($(date +%s) - start)); }
mark() {
  step=$1
  say "step $1 ($(elapsed)s)"
}

# ---- reading the live server -------------------------------------------------------------------------------------------
compose() { docker compose "$@"; }
env_of() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -1; }
engine_sql() { live_sql -d "$ENGINE_DB" -c "$1"; }
hub_docs() { live_sql -d "$hub_db" -c "$1"; }
db_exists() { [ "$(live_sql -d postgres -c "SELECT count(*) FROM pg_database WHERE datname = '$1'")" = 1 ]; }
hub_id() { compose ps -q app | head -1; }
# yes when the hub's documents carry a business key: the move has been made
moved() {
  [ "$(hub_docs "SELECT count(*) FROM information_schema.columns WHERE table_name = 'tabPulsar Document' AND column_name = 'tenant'")" -gt 0 ]
}
engine_name() { engine_sql "SELECT tenant || ' ' || site FROM sticks_tenants WHERE platform"; }
engine_call() { # method path -> the body; empty when the engine does not answer
  docker exec "$ENGINE" sh -c 'curl -fsS -m 15 -X "$1" -H "Authorization: Bearer $(cat /data/secrets/engine_secret)" \
    "http://127.0.0.1:${PORT:-3100}$2"' _ "$1" "$2" 2>>"$log" || true
}
# The engine's own rename command, inside the running engine container. $1 $2 $3 = tenant, new tenant, new address.
org() {
  local err=$work/org.err rc=0 host
  host=$(sed -n 's/^STICKS_DB_HOST=//p' sticks-engine.env 2>/dev/null | tail -1)
  docker exec -u node -e "STICKS_DATABASE_URL=postgresql://postgres@${host:-platform-db}:5432/$ENGINE_DB" \
    -e STICKS_SECRETS_DIR=/data/secrets "$ENGINE" node "$ORG_CLI" rename-tenant "$@" 2>"$err" || rc=$?
  cat "$err" >>"$log"
  [ "$rc" -eq 0 ] || say "engine said: $(reason "$err")" >&2
  return "$rc"
}
# A hub command in business mode, in its own short-lived container of the hub's service (same image, volume, database).
hub() {
  local err=$work/hub.err rc=0
  compose run --rm --no-deps -T --user 999:999 --entrypoint python -e PULSAR_MULTI_TENANT=1 \
    -e "PULSAR_TENANT_BASE_DOMAIN=$base" -e "IGNITION_SITE=$site" -e HOME=/srv/pulsar app "$@" 2>"$err" </dev/null || rc=$?
  cat "$err" >>"$log"
  [ "$rc" -eq 0 ] || say "hub said: $(reason "$err")" >&2
  return "$rc"
}
https_code() { # address path -> the HTTP code through the front door of this server, certificate checked
  curl -sS --noproxy '*' -m 15 -o /dev/null -w '%{http_code}' --resolve "$1:443:127.0.0.1" ${ONE_SITE_CURL_ARGS:-} "https://$1$2" 2>>"$log" || true
}
public_code() { # url -> the HTTP code as anybody outside gets it
  curl -sS -m 15 -o /dev/null -w '%{http_code}' "$1" 2>>"$log" || true
}
set_env() { # KEY VALUE [file, or platform/.env], in one move, still root only; an empty VALUE takes the key out
  local file=${3:-$ENV_FILE}
  (umask 077 && {
    grep -v "^$1=" "$file" || true
    [ -z "$2" ] || printf '%s=%s\n' "$1" "$2"
  } >"$file.one-site") &&
    chmod 600 "$file.one-site" && mv "$file.one-site" "$file"
}

read_setup() {
  base=$(env_of TENANT_DOMAIN)
  base=${base:-usesticks.com}
  [[ "$base" =~ ^[a-z0-9.-]{3,120}$ ]] || fail "unexpected base domain in $ENV_FILE"
  site=$(env_of SITE_NAME)
  site=${site:-platform.$base}
  [[ "$site" =~ ^[a-z0-9.-]{1,120}$ ]] || fail "unexpected site name in $ENV_FILE"
  pg_image=$(docker inspect -f '{{.Image}}' "$LIVE_PG" 2>/dev/null) || fail "the hub Postgres is missing"
  [[ "$ENGINE_DB" =~ ^[a-z0-9_]{1,63}$ ]] || fail "unexpected engine database name"
  # The site's database name, from its own config in the hub's volume (the hub may be stopped).
  hub_db=$(compose run --rm --no-deps -T --user 999:999 --entrypoint python app -c \
    'import json,sys; print(json.load(open("/srv/pulsar/sites/%s/site_config.json" % sys.argv[1]))["db_name"])' "$site" 2>>"$log" </dev/null) ||
    fail "cannot read the hub's site config"
  [[ "$hub_db" =~ ^[a-z0-9_]{1,63}$ ]] || fail "unexpected hub database name"
}

# ---- step 1: is everything in place? Reads only. ----------------------------------------------------------------------
bad=0
ok() { say "ok: $*"; }
no() {
  say "NOT READY: $*"
  bad=$((bad + 1))
}
check() {
  local app h rows n warn_backup missing files_size
  case "$(state phase)" in
  switched) no "the switch has already been made" ;;
  running | stuck) no "an earlier switch stopped halfway: run the way back first" ;;
  esac
  app=$(hub_id)
  if [ -z "$app" ]; then
    no "the hub is not running"
    return 0
  fi
  h=$(docker inspect -f '{{.State.Health.Status}}' "$app" 2>/dev/null || echo unknown)
  [ "$h" = healthy ] && ok "the hub is healthy" || no "the hub is $h"
  h=$(docker inspect -f '{{.State.Health.Status}}' "$ENGINE" 2>/dev/null || echo missing)
  [ "$h" = healthy ] && ok "the engine is healthy" || no "the engine is $h"
  # The hub image the commands will use is the one that runs now, and it knows the switch.
  [ "$(docker inspect -f '{{.Image}}' "$app")" = "$(docker image inspect -f '{{.Id}}' "$(docker inspect -f '{{.Config.Image}}' "$app")" 2>/dev/null)" ] &&
    ok "the running hub is the newest image on the server" || no "a newer hub image waits on the server: deploy first"
  docker exec "$app" python -m pulsar.engine_spaces platform-admin --help >/dev/null 2>&1 &&
    ok "the hub can make a platform administrator" || no "the hub is too old: it cannot make a platform administrator"
  docker exec "$app" python -c 'from pulsar.platform_workspaces import own_admin' >/dev/null 2>&1 &&
    ok "the hub keeps the owner's own Sticks account" || no "the hub is too old: after the switch the owner would be a new person to their Sticks (queue item 379)"
  docker exec "$app" python -c 'from pulsar.two_factor_login import main' >/dev/null 2>&1 &&
    ok "the two-factor setup can be opened again" || no "the hub is too old: closing the two-factor setup page would lock the owner out (queue item 380)"
  docker exec "$app" python -c 'from pulsar.http_api import App; App._at_home' >/dev/null 2>&1 &&
    ok "sign-up, the prices and PayFast's notices keep answering at $site" || no "the hub is too old: after the switch sign-up and PayFast's notices would find nobody at $site (queue item 259)"
  # What else has to be in the hub first is the hub's own list (core pulsar.one_site_ready): it names queue items only.
  if missing=$(docker exec "$app" python -m pulsar.one_site_ready 2>/dev/null); then
    ok "everything on the hub's own list for the switch is in it"
  else
    missing=$(tr -c '0-9\n' ' ' <<<"$missing" | xargs) # numbers only: this log is public
    no "the hub is too old for the switch: $([ -n "$missing" ] && echo "not in it yet, by queue item: $missing" || echo "it does not know its own list yet")"
  fi
  docker exec "$app" grep -q PULSAR_MULTI_TENANT /usr/local/bin/pulsar-entrypoint 2>/dev/null &&
    ok "the hub's start-up knows business mode" || no "the hub is too old: its start-up does not know business mode"
  compose config 2>/dev/null | grep -q '^ *PULSAR_MULTI_TENANT:' && ok "the compose file passes the business-mode settings" ||
    no "the compose file does not pass the business-mode settings"
  [ -z "$(env_of PULSAR_MULTI_TENANT)" ] && ok "business mode is off" || no "business mode is already on in $ENV_FILE"
  if moved; then no "the hub's database has already been moved"; else ok "the hub's database is not moved yet"; fi
  rows=$(env_of ADMIN_EMAIL)
  [[ "$rows" == *@*.* ]] && [ -n "$(env_of ADMIN_PASSWORD)" ] && ok "the hub admin's email and password are set" ||
    no "ADMIN_EMAIL or ADMIN_PASSWORD is not set, so nobody could sign in at the platform address"
  if [ "$(engine_name)" = "hub $site" ]; then ok "the engine's space is still named hub"; else no "the engine's platform space is not the hub at $site"; fi
  if org hub "$HOME_BUSINESS" "sp.$base" --check >"$work/check.json"; then
    ok "the engine can make the rename; rows it would change:"
    counts <"$work/check.json" | grep changes || true
  else no "the engine refuses the rename"; fi
  n=$(hub_docs "SELECT count(*) FROM \"tabPulsar Document\" WHERE doctype = 'Docker Instance' AND coalesce(data::jsonb ->> 'state', '') IN ('Running', 'Active')")
  [ "$n" = 0 ] || say "note: $n tenant dockers call the hub at its old address (queue item 259, after the switch)"
  hub_size=$(size_of "$hub_db")
  engine_size=$(size_of "$ENGINE_DB")
  say "databases: hub $((hub_size / 1048576)) MB, engine $((engine_size / 1048576)) MB"
  files_size=0
  for d in "$(hub_files "$app")" "$(engine_files)"; do
    if [ -n "$d" ] && [ -d "$d" ]; then files_size=$((files_size + $(du -sb "$d" 2>/dev/null | cut -f1 || true))); else
      no "the files of the hub or the engine were not found, so they can't be copied"
    fi
  done
  say "files of the hub and the Sticks: $((files_size / 1048576)) MB"
  if [ -s "$(engine_files)/secrets/content_key" ]; then ok "the key that opens the chats is there to copy"; else no "the engine's content key was not found"; fi
  # The backups, the spare copies, the moved database and room for the old one beside it, and the copy of the files.
  local need=$(((hub_size + engine_size) * 5 + files_size + 1073741824)) d free
  mkdir -p "$BACKUPS"
  for d in "$BACKUPS" "$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"; do
    free=$(df -B1 --output=avail "$d" | tail -1 | tr -d ' ')
    [ "$free" -ge "$need" ] && ok "disk at $d: $((free / 1048576)) MB free, $((need / 1048576)) MB needed" ||
      no "not enough disk at $d: $((free / 1048576)) MB free, $((need / 1048576)) MB needed"
  done
  n=$(awk '/^MemAvailable:/ {print int($2 / 1024)}' "$MEMINFO")
  [ "$n" -ge "$NEED_MEM_MB" ] && ok "memory: $n MB available, $NEED_MEM_MB MB needed" || no "memory: $n MB available, $NEED_MEM_MB MB needed"
  if [ -f "$CERTS/sp.$base/fullchain.pem" ]; then
    ok "sp.$base has its certificate"
  else
    # Behind Cloudflare a name has several addresses, in any order: one in common is enough. Else ask the name itself.
    d=$(comm -12 <(getent ahostsv4 "sp.$base" | awk '{print $1}' | sort -u) <(getent ahostsv4 "$site" | awk '{print $1}' | sort -u))
    [ -n "$d" ] || [ "$(public_code "https://sp.$base/api/method/ping")" = 200 ] &&
      ok "sp.$base reaches this server; the switch asks for its certificate first" || no "sp.$base does not reach the same server as $site"
  fi
  warn_backup=${ONE_SITE_BACKUP_ENV:-/etc/rokct/backup.env}
  if [ -s "$warn_backup" ] && grep -q '^BACKUP_PASSPHRASE=.' "$warn_backup"; then ok "off-server backups are set up"; else
    say "note: BACKUP_PASSPHRASE is empty, so the copy made by the switch stays on this server and nothing leaves it"
  fi
}

# ---- the files -------------------------------------------------------------------------------------------------------
hub_files() { docker inspect -f '{{range .Mounts}}{{if eq .Destination "/srv/pulsar"}}{{.Source}}{{end}}{{end}}' "$1" 2>/dev/null || true; }
engine_files() { docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$ENGINE" 2>/dev/null || true; }
# The hub's files, the Sticks' files and the engine's secrets, into the backup, each opened again. The switch changes none
# of them: this is for a server that is lost or broken on the day, and the engine's database can't be read without the key.
copy_files() { # <the hub's folder> <the engine's folder>
  local n
  umask 077
  tar -C "$2" -cf "$backup/engine-secrets.tar" secrets || return 1
  tar -xOf "$backup/engine-secrets.tar" secrets/content_key | cmp -s - "$2/secrets/content_key" || return 1
  # the nightly backup's own way: whole, but caches and installed packages; people and Sticks go on working meanwhile
  (. "$HERE/../backup/lib.sh" && tar_engine_files "$2") >"$backup/engine-files.tar" || return 1
  tar -C "$1" -cf "$backup/hub-files.tar" --ignore-failed-read --warning=no-file-changed . || [ $? -le 1 ] || return 1
  for n in engine-files hub-files; do # a whole read, and at least one file in it
    n=$(tar -tf "$backup/$n.tar" | grep -vc '/$') || return 1
    [ "$n" -gt 0 ] || return 1
  done
  sync -f "$backup"
}

# ---- the way back -----------------------------------------------------------------------------------------------------
wait_hub() { # up to $1 seconds until the hub answers at address $2
  local end=$((SECONDS + $1)) app
  while [ $SECONDS -lt $end ]; do
    app=$(hub_id)
    if [ -n "$app" ] && docker exec -e "H=$2" "$app" python -c \
      'import os,urllib.request as u; u.urlopen(u.Request("http://127.0.0.1:8000/api/method/ping",headers={"Host":os.environ["H"]}),timeout=5)' >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}
stop_hub() {
  local ids
  ids=$(compose ps -q app)
  # shellcheck disable=SC2086
  [ -z "$ids" ] || docker stop -t 30 $ids >/dev/null 2>>"$log"
}
drain() { [ -n "$(engine_call POST /internal/drain)" ]; }
# Puts database $1 back from dump $2; the one that is there now is set aside, never dropped.
put_back() {
  local db=$1 dump=$2 aside=${1:0:40}_moved_${stamp,,}
  if db_exists "$db"; then
    live_sql -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$db'" >/dev/null
    live_sql -d postgres -c "ALTER DATABASE \"$db\" RENAME TO \"$aside\"" >>"$log" 2>&1 || return 1
    say "the moved database is set aside, not deleted"
  fi
  # -C makes the database again with its own owner and rights, under its own name
  if ! docker exec -i "$LIVE_PG" pg_restore -U postgres --exit-on-error -C -d postgres <"$dump" >>"$log" 2>&1; then
    live_sql -d postgres -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" >>"$log" 2>&1 || true # the half-restored one; the dump and the set-aside one stay
    return 1
  fi
}
# Undoes a switch from whatever point it reached, by looking at the server. $1 = the backup folder of that switch.
undo() {
  local from=$1 k name file aside
  say "going back to how it was ($(elapsed)s)"
  stop_hub || return 1
  name=$(engine_name) || return 1
  if [ "$name" != "hub $site" ]; then
    drain || {
      say "the engine does not answer"
      return 1
    }
    file=/tmp/rename-back-$stamp.json
    org "$HOME_BUSINESS" hub "$site" --backup "$file" >/dev/null || return 1
    say "engine: the space is named hub again"
  fi
  if ! db_exists "$hub_db" || moved; then
    [ -s "$from/$hub_db.pgdump" ] || {
      say "the backup is missing"
      return 1
    }
    put_back "$hub_db" "$from/$hub_db.pgdump" || {
      say "the hub's database could not be put back; the backup and the moved database are both kept"
      return 1
    }
    rows_in live_sql "$hub_db" >"$work/back.rows" || return 1
    cmp -s "$from/hub.rows" "$work/back.rows" || {
      say "the hub's database came back with other row counts"
      return 1
    }
    say "hub: the database is as it was before the switch, $(wc -l <"$from/hub.rows") tables compared"
  fi
  # The copy of the files made for Sticks Platforms is set aside too (the hub's own folder was never changed).
  aside=files-of-the-switch-$stamp
  compose run --rm --no-deps -T --user 999:999 --entrypoint sh -e "KEY=$HOME_BUSINESS" -e "ASIDE=$aside" app -c \
    'd="${IGNITION_FILES_DIR:-/srv/pulsar/files}/tenants"; [ ! -d "$d/$KEY" ] || mv "$d/$KEY" "/srv/pulsar/$ASIDE"' >>"$log" 2>&1 </dev/null || return 1
  if [ -f "$from/env" ]; then
    for k in $OUR_KEYS; do set_env "$k" "$(sed -n "s/^$k=//p" "$from/env" | tail -1)" || return 1; done
  else
    for k in $OUR_KEYS; do set_env "$k" "" || return 1; done
  fi
  if [ -f "$from/businesses.list" ]; then cp "$from/businesses.list" "$HOSTS_FILE" || return 1; else rm -f "$HOSTS_FILE" || return 1; fi
  [ ! -f "$from/engine-hub.env" ] || cp -p "$from/engine-hub.env" "$ENGINE_ENV_FILE" || return 1
  compose up -d --no-deps app >>"$log" 2>&1 || return 1
  wait_hub 180 "$site" || {
    say "the hub does not answer"
    return 1
  }
  compose up -d --no-deps ingress hub-cert >>"$log" 2>&1 || return 1
  say "the hub is up as before"
  [ -n "$(engine_call POST /internal/resume)" ] || {
    say "the engine did not resume"
    return 1
  }
  say "the engine works again"
}
exec 5>&1 6>&2
finish() {
  code=$?
  rm -f "$turn"
  exec 1>&5 2>&6 # stopped inside a step whose output goes to the detailed log, the result would land there too
  trap - ERR
  trap '' INT TERM HUP
  set +e
  if [ -n "$touched" ] && [ -z "$finished" ]; then
    say "STOPPED at step $step"
    if (
      set -e
      undo "$backup"
    ); then
      set_state back
      say "RESULT: the switch did not go through; everything is as it was"
      [ -z "$down_at" ] || say "the hub was down for $(($(date +%s) - down_at))s"
    else
      set_state stuck
      say "RESULT: STUCK. Going back did not finish: the hub may be down and the engine paused. Nothing was deleted. Run the way back again (\"back\")."
    fi
    [ "$code" -ne 0 ] || code=1
  fi
  sweep_label
  if [ "$code" -ne 0 ] && [ -s "$log" ]; then
    (umask 077 && cp "$log" "$BACKUPS/one-site-$mode-$stamp.log") && say "the detailed log is kept on the server, root only"
  fi
  rm -rf "$work"
  exit "$code"
}
trap finish EXIT
trap 'exit 143' INT TERM HUP

read_setup

if [ "$mode" = check ]; then
  check
  [ "$bad" = 0 ] || fail "$bad things are not ready; nothing was changed"
  say "RESULT: ready. Nothing was changed"
  exit 0
fi

if [ "$mode" = back ]; then
  case "$(state phase)" in
  switched | running | stuck) ;;
  *) fail "there is no switch to go back from; nothing was changed" ;;
  esac
  from=$(state backup)
  if db_exists "$hub_db" && moved; then
    n=$(hub_docs "SELECT count(*) FROM \"tabPulsar Document\" WHERE tenant = '_platform' AND doctype = 'Business' AND name <> '$HOME_BUSINESS'")
    if [ "$n" != 0 ] && [[ "$words" != *"and lose new businesses" ]]; then
      fail "$n businesses have signed up since the switch. Going back takes them away, so it was not done; nothing was changed"
    fi
    # Paid, and the business not made yet: going back would lose that money's sign-up (queue item 391). The time is this
    # switch's own start, so one that was already waiting then, and is in the backup, may count too: better asked twice.
    since=$(state stamp | sed -E 's/^(....)(..)(..)T(..)(..)(..)Z$/\1-\2-\3 \4:\5:\6/')
    paid=$(hub_docs "SELECT count(*) FROM \"tabPulsar Document\" WHERE doctype IN ('PayFast Signup', 'Play Signup') AND coalesce(data::jsonb ->> 'made_at', '') = '' AND coalesce(data::jsonb ->> 'state', '') <> 'Cancelled' AND coalesce(nullif(data::jsonb ->> 'claimed_at', ''), data::jsonb ->> 'held_at', '') >= '$since'")
    if [ "$paid" != 0 ] && [[ "$words" != *"and lose new businesses" ]]; then
      fail "sign-ups that are paid and wait for their business: $paid. Going back loses them, so it was not done; nothing was changed"
    fi
    say "businesses made since the switch: $n"
    say "paid sign-ups that wait for their business: $paid"
  fi
  down_at=$(date +%s)
  backup=$from
  set_state stuck # until it is through: a second "back" may pick it up
  undo "$from" || fail "going back did not finish. Nothing was deleted; run it again"
  set_state back
  say "RESULT: back to how it was before the switch, in $(elapsed)s"
  exit 0
fi

# ---- the switch -------------------------------------------------------------------------------------------------------
mark "1 of 12: check"
check
[ "$bad" = 0 ] || fail "$bad things are not ready; nothing was changed"

mark "2 of 12: certificate for sp.$base, and the files"
if [ ! -f "$CERTS/sp.$base/fullchain.pem" ]; then
  for try in 1 2 3; do
    # As hub-cert asks for every other address; the front door already answers the challenge for any name.
    compose exec -T hub-cert sh -c 'if [ -n "${LETSENCRYPT_EMAIL:-}" ]; then set -- "$1" --email "$LETSENCRYPT_EMAIL"; else set -- "$1" --register-unsafely-without-email; fi
      d=$1; shift
      certbot certonly --webroot -w /var/www/acme --non-interactive --agree-tos --keep-until-expiring --cert-name "$d" -d "$d" "$@"' _ "sp.$base" </dev/null >>"$log" 2>&1 && break
    [ "$try" = 3 ] || sleep 10
  done
  [ -f "$CERTS/sp.$base/fullchain.pem" ] || fail "sp.$base got no certificate; nothing was changed"
fi
say "sp.$base has its certificate"

(umask 077 && mkdir -p "$backup")
cp -p "$ENV_FILE" "$backup/env"
[ ! -f "$ENGINE_ENV_FILE" ] || cp -p "$ENGINE_ENV_FILE" "$backup/engine-hub.env"
[ ! -f "$HOSTS_FILE" ] || cp -p "$HOSTS_FILE" "$backup/businesses.list"
if ! (copy_files "$(hub_files "$(hub_id)")" "$(engine_files)") 2>>"$log"; then
  rm -rf "${backup:?}"
  fail "the files could not be copied and opened again; nothing was changed"
fi
say "copied and opened again: the hub's files, the Sticks' files and the key that opens the chats ($(($(du -sb "$backup" | cut -f1) / 1048576)) MB, root only)"
# Copies of earlier tries: only the newest one stays beside this one.
find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'one-site-2*' ! -path "$backup" | sort -r | tail -n +2 |
  while read -r old; do rm -rf "$old"; done
touched=1
set_state running

mark "3 of 12: front door"
printf 'sp.%s\n' "$base" >"$HOSTS_FILE"
set_env BUSINESS_BASE_DOMAIN "$base"
compose up -d --no-deps ingress hub-cert >>"$log" 2>&1 || fail "the front door did not restart"
code=000
for _ in $(seq 1 60); do
  code=$(https_code "sp.$base" /api/method/ping)
  [ "$code" = 200 ] && [ "$(https_code "$site" /api/method/ping)" = 200 ] && break
  sleep 1
done
[ "$code" = 200 ] || fail "sp.$base does not answer over https (HTTP $code)"
say "sp.$base and $site answer over https"

mark "4 of 12: pause the engine"
drain || fail "the engine did not pause"
quiet=0
end=$((SECONDS + DRAIN_MAX))
while [ "$quiet" -lt 2 ]; do
  # The pause answers with the runs still going; twice none in a row means no Stick is mid-step.
  if engine_call POST /internal/drain | grep -Eq '"active_runs": *0[,}]'; then quiet=$((quiet + 1)); else quiet=0; fi
  [ $SECONDS -lt $end ] || fail "Sticks are still working after ${DRAIN_MAX}s: try again at a quieter time"
  sleep 2
done
say "no Stick is mid-step"
owner_before=$(owner_accounts live_sql)
org_before=$(engine_sql "SELECT org_id FROM sticks_tenants WHERE platform")
[ -n "$org_before" ] || fail "the engine's platform space was not found"

mark "5 of 12: stop the hub (it is down from here)"
down_at=$(date +%s)
stop_hub || fail "the hub did not stop"

mark "6 of 12: backup, restored and compared"
rows_in live_sql "$hub_db" >"$backup/hub.rows"
rows_in live_sql "$ENGINE_DB" >"$backup/engine.rows"
for db in "$hub_db" "$ENGINE_DB"; do
  (umask 077 && docker exec "$LIVE_PG" pg_dump -U postgres -Fc -d "$db" >"$backup/$db.pgdump" 2>>"$log") || fail "a backup failed"
  [ -s "$backup/$db.pgdump" ] || fail "a backup came out empty"
done
sync -f "$backup"
start_spare_postgres "$(rand)"
copy_roles "$hub_db" "$(rand)"
restore_into_spare "$hub_db" "$backup/$hub_db.pgdump" "$(owner_of "$hub_db")" hub
restore_into_spare "$ENGINE_DB" "$backup/$ENGINE_DB.pgdump" "$(owner_of "$ENGINE_DB")" engine
rows_in spare_sql "$hub_db" >"$work/hub.rows"
rows_in spare_sql "$ENGINE_DB" >"$work/engine.rows"
cmp -s "$backup/hub.rows" "$work/hub.rows" || fail "the hub's backup does not restore to the same rows"
cmp -s "$backup/engine.rows" "$work/engine.rows" || fail "the engine's backup does not restore to the same rows"
sweep_label
say "both backups restore to the same rows: hub $(wc -l <"$backup/hub.rows") tables, engine $(wc -l <"$backup/engine.rows") tables"

mark "7 of 12: rename the engine's space"
org hub "$HOME_BUSINESS" "sp.$base" --backup "/tmp/rename-$stamp.json" >"$work/rename.json" || fail "the engine did not rename the space"
docker cp "$ENGINE:/tmp/rename-$stamp.json" "$backup/rename.json" >>"$log" 2>&1 || true # the engine backup of step 6 holds the same rows
[ "$(engine_name)" = "$HOME_BUSINESS sp.$base" ] || fail "the engine's space has another name than expected"
[ "$(engine_sql "SELECT org_id FROM sticks_tenants WHERE platform")" = "$org_before" ] || fail "the engine's space is not the same one"
[ "$(owner_accounts live_sql)" = "$owner_before" ] || fail "the owner's account in the engine is not under the same name"
say "the space is named Sticks Platforms, with the same Sticks, chats and owner"

mark "8 of 12: move the hub's records"
hub -m pulsar.business_mode_move --apply --files >"$work/move.json" || fail "the move failed"
counts <"$work/move.json" | grep -E '^  (documents|dropped|files|moved|reference)' || true
again=$(hub -m pulsar.business_mode_move --apply) || fail "the second move failed"
python3 -c 'import json,sys; sys.exit(0 if json.loads(sys.argv[1]).get("already") else 1)' "$again" || fail "a second move changed something"
moved || fail "the hub's records carry no business key"

mark "9 of 12: business mode"
set_env PULSAR_MULTI_TENANT 1
set_env PULSAR_TENANT_BASE_DOMAIN "$base"
# The engine reads this at its next start, the next deploy.
[ ! -f "$ENGINE_ENV_FILE" ] || set_env STICKS_HUB_SITE "sp.$base" "$ENGINE_ENV_FILE"
hub -m pulsar.ignition --root /srv/pulsar migrate "$site" --engine pulsar >>"$log" || fail "the business-mode migrate failed"
hub -m pulsar.engine_spaces platform --no-engine >>"$log" || fail "making Sticks Platforms failed"
hub -m pulsar.ignition --root /srv/pulsar migrate "$site" --engine pulsar >>"$log" || fail "the second migrate failed"
hub -m pulsar.engine_spaces platform-admin >"$work/admin.json" || fail "making the platform administrator failed"
say "platform administrators: $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["platform_admins"])' "$work/admin.json")"
hub -m pulsar.engine_spaces hosts >"$work/hosts" || fail "reading the business addresses failed"
grep -qx "sp.$base" "$work/hosts" || fail "Sticks Platforms has no address"
cat "$work/hosts" >"$HOSTS_FILE"

mark "10 of 12: start the hub"
compose up -d --no-deps app >>"$log" 2>&1 || fail "the hub did not start"
wait_hub 240 "sp.$base" || fail "the hub does not answer"
app=$(hub_id)
docker exec -e "BASE=$base" -e WAIT=30 "$app" python -c "$HUB_PROBE" || fail "the hub does not answer as it should"
all=no
for _ in $(seq 1 60); do
  if docker exec "$app" python -c "$HUB_PROCESSES" 2>>"$log"; then all=yes && break; fi
  sleep 1
done
[ "$all" = yes ] || fail "the hub's job worker or scheduler did not start"
docker exec -e "BASE=$base" "$app" python -c "$LISTENER_PROBE" || fail "the hub refuses the engine's calls"
# The hub tells the engine about every business; the engine must answer with the space it had before.
docker exec -u 999:999 -e "IGNITION_SITE=$site" -e "PULSAR_SITE_CONFIG=/srv/pulsar/sites/$site/site_config.json" \
  -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
  -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 "$app" python -m pulsar.engine_spaces register-all >"$work/register.json" 2>>"$log" || fail "the hub could not reach the engine"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])).get(sys.argv[2]) or {}; sys.exit(0 if r.get("organization")==sys.argv[3] else 1)' \
  "$work/register.json" "$HOME_BUSINESS" "$org_before" || fail "the engine does not know the hub as Sticks Platforms"
say "the engine knows the hub as Sticks Platforms"
sleep "$WATCH"
wait_healthy "$app" 150 || fail "Docker does not call the hub healthy, so the next deploy would refuse it"
[ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$app")" = "true 0" ] || fail "the hub restarted after it came up"

mark "11 of 12: public check"
for host in "sp.$base" "$site"; do
  code=$(https_code "$host" /api/method/ping)
  [ "$code" = 200 ] || fail "$host does not answer over https (HTTP $code)"
done
code=$(https_code "$base" /)
case "$code" in 2* | 3*) ;; *) fail "$base does not answer (HTTP $code)" ;; esac
say "sp.$base, $site and $base answer over https"

mark "12 of 12: resume the engine"
[ -n "$(engine_call POST /internal/resume)" ] || fail "the engine did not resume"
finished=1
set_state switched
say "the hub was down for $(($(date +%s) - down_at))s"
say "RESULT: switched. Backup kept on the server: $(basename "$backup")"
say "next: sign in at $site with the two-factor code"
