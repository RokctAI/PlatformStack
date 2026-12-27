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
# A clean start of the live platform: the hub and the Sticks begin with new, empty databases, filled by the code's own
# defaults (plans, prices, credits, roles, the blog). Every business, person, book, chat, task, memory and file goes.
#
# NOTHING STARTS IT BY ITSELF. No deploy, timer or merge runs it. Only by hand, after Ray's own yes to the exact list. Root
# only, from platform/.
#
#   look                  changes nothing: what is there, by count, and is everything in place? Exit 1 when something is not.
#   start <words>         the clean start. <words>: "fresh start YYYY-MM-DD with B businesses and P people", today's date
#                         (UTC) and the two numbers that look gave, so what goes is what somebody has just counted.
#   settle                afterwards, once our own businesses are made again (own-businesses-add, -link and the owner job):
#                         brings their rows up to date and counts again.
#   back <words>          puts everything back as it was. <words>: "go back YYYY-MM-DD and lose what came after".
#   clear-old <words>     a week later: deletes the copy that stayed on the server, and what still lies there from before
#                         18 December 2026: the first chats (database rakazo_archive), databases an earlier switch set
#                         aside, and the switched-off containers and volumes of the old installs. <words>: "clear old YYYY-MM-DD".
#
# start refuses unless a locked copy has reached GitHub in the last 3 hours (backup/backup.sh), and unless its own copy, made
# with everything stopped, opens again with the same rows. It refuses too when a payment, saved card or subscription at
# PayFast or Google Play is there: those have to be ended there first, by a person.
#
# What stays: the server's settings (.env files), the engine's secrets (without its key no older copy could be read), the
# mail server with its signing key, certificates, the websites, and each setting of the hub's own site config.
# A step that fails puts everything back by itself. When all went well the old databases are dropped: they must not lie
# beside the new ones, because the nightly backup copies every database there is. The way back is the copy, root only.
# This repo is public and so are its run logs: counts, sizes, HTTP codes and fixed text only.
set -Eeuo pipefail

LABEL=rokct.fresh-start
LIVE_PG=${HUB_DB_CONTAINER:-platform-db-1}
ENGINE=${STICKS_ENGINE_CONTAINER:-rokct-sticks-engine}
ENGINE_DB=${STICKS_ENGINE_DB:-sticks_shared}
BACKUPS=${FRESH_BACKUPS:-/var/backups/rokct}
STATE_DIR=${FRESH_STATE_DIR:-/etc/rokct/fresh-start}
LOCK=${FRESH_LOCK:-/run/rokct-deploy.lock}
COPY_STATE=${ROKCT_BACKUP_STATE:-/var/lib/rokct-backup}
COPY_ENV=${ROKCT_BACKUP_ENV:-/etc/rokct/backup.env}
COPY_AGE=${FRESH_COPY_AGE:-10800}
KEEP_DAYS=7
DRAIN_MAX=${FRESH_DRAIN_MAX:-600}
PG_MEM=768m
ENGINE_FILES=(-f docker-compose.sticks-engine.yml --env-file sticks-engine.env)

say() { echo "fresh start: $*"; }
fail() {
  echo "::error title=Fresh start::$1" >&2
  exit 1
}
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=platform/scripts/one_site_lib.sh
. "$HERE/one_site_lib.sh"
LABEL=rokct.fresh-start
[ -f docker-compose.yml ] && [ -f .env ] || fail "run it from the platform folder"

mode=${1:-look}
words=${2:-}
today=$(date -u +%F)
counted_b='' counted_p=''
case "$mode" in
look | settle) [ -z "$words" ] || fail "$mode takes no words" ;;
start)
  [[ "$words" =~ ^fresh\ start\ $today\ with\ ([0-9]{1,4})\ businesses\ and\ ([0-9]{1,5})\ people$ ]] ||
    fail "nothing done: give the words \"fresh start <today's date> with <n> businesses and <n> people\", as look counted them"
  counted_b=${BASH_REMATCH[1]} counted_p=${BASH_REMATCH[2]}
  ;;
back) [ "$words" = "go back $today and lose what came after" ] || fail "nothing done: give the words \"go back <today's date> and lose what came after\"" ;;
clear-old) [ "$words" = "clear old $today" ] || fail "nothing done: give the words \"clear old <today's date>\"" ;;
*) fail "unknown choice: use look, start, settle, back or clear-old" ;;
esac

# start and back run detached; this process only follows them, so a connection that drops ends the follower and not the work.
if [[ "$mode" =~ ^(start|back)$ ]] && [ -z "${FRESH_WORKER:-}" ]; then
  mkdir -p "$BACKUPS" && chmod 700 "$BACKUPS"
  out=$BACKUPS/fresh-start-$mode-$(date -u +%Y%m%dT%H%M%SZ).out
  (umask 077 && : >"$out")
  FRESH_WORKER=1 setsid bash "$HERE/$(basename "$0")" "$@" >"$out" 2>&1 </dev/null &
  worker=$!
  tail -n +1 -f --pid="$worker" "$out" || true
  code=0
  wait "$worker" || code=$?
  exit "$code"
fi

# Never beside an update, and none starts while this works.
if [ "$mode" != look ]; then
  exec 8>"$LOCK" || fail "cannot open the lock of the updates"
  flock -n 8 || fail "an update or a backup is running: try again when it has finished"
fi

stamp=$(date -u +%Y%m%dT%H%M%SZ)
copy=$BACKUPS/fresh-start-$stamp
R=rokct-fresh-start-$stamp
work=$(mktemp -d "${FRESH_WORK_BASE:-/var/tmp}/$R.XXXXXX")
log=$work/detail.log
: >"$log"
touched="" finished="" down_at="" step=start

state() { sed -n "s/^$1=//p" "$STATE_DIR/state" 2>/dev/null | tail -1; }
set_state() { # phase
  (umask 077 && mkdir -p "$STATE_DIR" && printf 'phase=%s\ncopy=%s\nat=%s\n' "$1" "$copy" "$(date +%s)" >"$STATE_DIR/state.tmp") &&
    mv "$STATE_DIR/state.tmp" "$STATE_DIR/state"
}
mark() {
  step=$1
  say "step $1 (${SECONDS}s)"
}
compose() { docker compose "$@"; }
env_of() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -1; }
hub_id() { compose ps -q app | head -1; }
db_exists() { [ "$(live_sql -d postgres -c "SELECT count(*) FROM pg_database WHERE datname = '$1'")" = 1 ]; }
folder_of() { docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$2\"}}{{.Source}}{{end}}{{end}}" "$1" 2>/dev/null || true; }
engine_call() { # method path -> the body; empty when the engine does not answer
  docker exec "$ENGINE" sh -c 'curl -fsS -m 15 -X "$1" -H "Authorization: Bearer $(cat /data/secrets/engine_secret)" \
    "http://127.0.0.1:${PORT:-3100}$2"' _ "$1" "$2" 2>>"$log" || true
}
# A hub command in its own short-lived container of the hub's service. HUB_MODE=0 runs it before business mode.
hub() {
  local err=$work/hub.err rc=0 multi=(-e PULSAR_MULTI_TENANT=1 -e "PULSAR_TENANT_BASE_DOMAIN=$base")
  [ "${HUB_MODE:-1}" = 1 ] || multi=(-e PULSAR_MULTI_TENANT= -e PULSAR_TENANT_BASE_DOMAIN=)
  compose run --rm --no-deps -T --user 999:999 --entrypoint python "${multi[@]}" -e "IGNITION_SITE=$site" \
    -e HOME=/srv/pulsar app "$@" 2>"$err" </dev/null || rc=$?
  cat "$err" >>"$log"
  [ "$rc" -eq 0 ] || say "hub said: $(reason "$err")" >&2
  return "$rc"
}

base=$(env_of TENANT_DOMAIN)
base=${base:-usesticks.com}
site=$(env_of SITE_NAME)
site=${site:-platform.$base}
[[ "$base" =~ ^[a-z0-9.-]{3,120}$ && "$site" =~ ^[a-z0-9.-]{1,120}$ && "$ENGINE_DB" =~ ^[a-z0-9_]{1,63}$ ]] || fail "unexpected names in the settings"
pg_image=$(docker inspect -f '{{.Image}}' "$LIVE_PG" 2>/dev/null) || fail "the hub's Postgres is missing"

find_folders() { # from the containers; they may be stopped
  local app
  app=$(compose ps -aq app | head -1)
  HUB_DIR=$(folder_of "$app" /srv/pulsar)
  ENGINE_DIR=$(folder_of "$ENGINE" /data)
  [ -d "$HUB_DIR/sites/$site" ] && [ -s "$ENGINE_DIR/secrets/content_key" ] || return 1
  hub_db=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["db_name"])' "$HUB_DIR/sites/$site/site_config.json") || return 1
  [[ "$hub_db" =~ ^[a-z0-9_]{1,63}$ ]]
}

# ---- what is there, by count ----------------------------------------------------------------------------------------
bad=0
ok() { say "ok: $*"; }
no() {
  say "NOT READY: $*"
  bad=$((bad + 1))
}
docs() { live_sql -d "$hub_db" -c "SELECT count(*) FROM \"tabPulsar Document\" WHERE $1"; }
people() { # every address once: in how many businesses somebody is doesn't count
  live_sql -d "$hub_db" -c "SELECT count(DISTINCT lower(name)) FROM \"tabPulsar Document\" WHERE doctype = 'Pulsar User' AND name LIKE '%@%' AND coalesce(data::jsonb ->> 'is_stick', '') NOT IN ('1', 'true')"
}
count() {
  n_business=$(docs "tenant = '_platform' AND doctype = 'Business'")
  n_people=$(people)
  say "businesses: $n_business, people: $n_people"
  say "enquiries and leads, from the websites too: $(docs "doctype IN ('Lead', 'Opportunity', 'CRM Lead', 'CRM Deal')")"
  say "customers $(docs "doctype = 'Customer'"), invoices $(docs "doctype = 'Sales Invoice'"), payments written in the books $(docs "doctype = 'Payment Entry'"), projects $(docs "doctype = 'Project'"), tasks $(docs "doctype = 'Task'"), coupons $(docs "doctype = 'Subscription Voucher'")"
  say "Sticks $(live_sql -d "$ENGINE_DB" -c "SELECT count(*) FROM bots" 2>>"$log" || echo unknown)"
  n_money=$(docs "doctype IN ('PayFast Saved Card', 'PayFast Card Charge', 'Play Purchase', 'Plan Payment', 'PayFast Credit Order', 'Payment Refund', 'Payment Refund Send', 'Saved Card', 'Card Charge Attempt', 'Tenant Payout Request', 'Wallet Payout Request')")
  # A sign-up that was started and never paid holds no token.
  n_paid=$(docs "doctype IN ('PayFast Signup', 'Play Signup') AND coalesce(data::jsonb ->> 'payfast_token', data::jsonb ->> 'purchase_token', '') <> ''")
  say "records of real money: $n_money, subscriptions that a payment company charges: $n_paid"
}
copy_is_fresh() { # a locked copy reached GitHub, and lately
  local good
  grep -q '^BACKUP_PASSPHRASE=.' "$COPY_ENV" 2>/dev/null || return 1
  [ -s "$COPY_STATE/last-fingerprint" ] && [ "$(cat "$COPY_STATE/backup-last" 2>/dev/null)" = yes ] || return 1
  good=$(cat "$COPY_STATE/backup-good" 2>/dev/null) && [[ "$good" =~ ^[0-9]+$ ]] || return 1
  [ $(($(date +%s) - good)) -le "$COPY_AGE" ]
}
check() {
  local app h size need d free
  case "$(state phase)" in
  running | stuck) no "an earlier clean start stopped halfway: go back first" ;;
  esac
  [ "$(env_of PULSAR_MULTI_TENANT)" = 1 ] && ok "one site for every business" || no "this is not the one site"
  app=$(hub_id)
  [ -n "$app" ] && h=$(docker inspect -f '{{.State.Health.Status}}' "$app" 2>/dev/null) || h=missing
  [ "$h" = healthy ] && ok "the hub is healthy" || no "the hub is $h"
  h=$(docker inspect -f '{{.State.Health.Status}}' "$ENGINE" 2>/dev/null || echo missing)
  [ "$h" = healthy ] && ok "the engine is healthy" || no "the engine is $h"
  [[ "$(env_of ADMIN_EMAIL)" == *@*.* ]] && [ -n "$(env_of ADMIN_PASSWORD)" ] && ok "the hub admin's email and password are in the settings" ||
    no "without ADMIN_EMAIL and ADMIN_PASSWORD nobody could sign in afterwards"
  if ! find_folders; then
    no "the hub's or the engine's files were not found"
    return 0
  fi
  if ! { docker exec "$app" python -c 'from pulsar.business_mode_move import main' && docker exec "$app" python -m pulsar.engine_spaces platform-admin --help; } >/dev/null 2>&1; then
    no "the hub is too old for this"
  fi
  count
  [ "$n_money" = 0 ] && [ "$n_paid" = 0 ] && ok "no payment, saved card or paid subscription is there" ||
    no "there are records of real money: they are kept by law and a subscription goes on charging, so a person looks first"
  copy_is_fresh && ok "a locked copy reached GitHub in the last $((COPY_AGE / 3600)) hours" ||
    no "no locked copy reached GitHub in the last $((COPY_AGE / 3600)) hours: run the nightly backup first"
  size=$(($(size_of "$hub_db") + $(size_of "$ENGINE_DB")))
  need=$((size * 5 + $(du -sb "$HUB_DIR" | cut -f1) + $(du -sb "$ENGINE_DIR" | cut -f1) + 1073741824))
  mkdir -p "$BACKUPS"
  for d in "$BACKUPS" "$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"; do
    free=$(df -B1 --output=avail "$d" | tail -1 | tr -d ' ')
    [ "$free" -ge "$need" ] && ok "disk: $((free / 1048576)) MB free, $((need / 1048576)) MB needed" ||
      no "not enough disk: $((free / 1048576)) MB free, $((need / 1048576)) MB needed"
  done
}

# ---- the way back ---------------------------------------------------------------------------------------------------
wait_hub() { # up to $1 seconds until the hub answers
  local end=$((SECONDS + $1)) app
  while [ $SECONDS -lt $end ]; do
    app=$(hub_id)
    if [ -n "$app" ] && docker exec -e "H=sp.$base" "$app" python -c \
      'import os,urllib.request as u; u.urlopen(u.Request("http://127.0.0.1:8000/api/method/ping",headers={"Host":os.environ["H"]}),timeout=5)' >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}
stop_all() {
  local ids
  ids=$(compose ps -q app)
  # shellcheck disable=SC2086
  [ -z "$ids" ] || docker stop -t 30 $ids >/dev/null 2>>"$log" || return 1
  docker stop -t 30 "$ENGINE" >/dev/null 2>>"$log"
}
start_engine() {
  compose "${ENGINE_FILES[@]}" up -d --no-deps sticks-engine >>"$log" 2>&1 && wait_healthy "$ENGINE" 300
}
drop_db() {
  live_sql -d postgres -c "DROP DATABASE IF EXISTS \"$1\" WITH (FORCE)" >>"$log" 2>&1
}
put_back() { # <database> <copy folder>
  drop_db "$1" || return 1
  docker exec -i "$LIVE_PG" pg_restore -U postgres --exit-on-error -C -d postgres <"$2/$1.pgdump" >>"$log" 2>&1
}
empty_folder() { # <folder> <what stays at its top>: all else goes
  [ -n "$1" ] && [ -d "$1" ] && find "$1" -mindepth 1 -maxdepth 1 ! -name "$2" -exec rm -rf {} +
}
undo() { # everything from the copy in $1; safe to repeat
  local from=$1 pw
  [ -s "$from/whole" ] || {
    say "the copy is not whole"
    return 1
  }
  say "putting everything back as it was"
  hub_db=$(cat "$from/hub_db")
  HUB_DIR=$(cat "$from/hub_dir")
  ENGINE_DIR=$(cat "$from/engine_dir")
  stop_all || return 1
  sweep_label
  put_back "$hub_db" "$from" && put_back "$ENGINE_DB" "$from" || return 1
  empty_folder "$HUB_DIR" run && tar -C "$HUB_DIR" --numeric-owner -xpf "$from/hub-files.tar" >>"$log" 2>&1 || return 1
  empty_folder "$ENGINE_DIR" secrets && tar -C "$ENGINE_DIR" --numeric-owner -xpf "$from/engine-files.tar" >>"$log" 2>&1 || return 1
  # The new site gave the database's login a new password; the old site config holds the old one.
  pw=$(python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); print((c.get("db_user") or c["db_name"]).replace("\"","\"\"")); print(c["db_password"].replace("\x27","\x27\x27"))' \
    "$HUB_DIR/sites/$site/site_config.json") || return 1
  printf 'ALTER ROLE "%s" LOGIN PASSWORD '"'%s'"';\n' "$(head -1 <<<"$pw")" "$(tail -1 <<<"$pw")" | live_sql -d postgres >>"$log" 2>&1 || return 1
  cp "$from/businesses.list" sites/routes/businesses.list 2>/dev/null || true
  rows_in live_sql "$hub_db" >"$work/back.rows" && cmp -s "$from/hub.rows" "$work/back.rows" || return 1
  rows_in live_sql "$ENGINE_DB" >"$work/back.rows" && cmp -s "$from/engine.rows" "$work/back.rows" || return 1
  say "both databases are back with the same rows"
  start_engine || return 1
  compose up -d --no-deps app >>"$log" 2>&1 && wait_hub 240 || return 1
  [ -n "$(engine_call POST /internal/resume)" ] || return 1
  say "the hub and the Sticks work again as before"
}
finish() {
  code=$?
  trap - ERR
  trap '' INT TERM HUP
  set +e
  if [ -n "$touched" ] && [ -z "$finished" ]; then
    say "STOPPED at step $step"
    if (
      set -e
      undo "$copy"
    ); then
      set_state back
      say "RESULT: the clean start did not go through; everything is as it was"
    else
      set_state stuck
      say "RESULT: STUCK. The hub may be down. Nothing is lost, the copy is on the server: run back"
    fi
    [ "$code" -ne 0 ] || code=1
  fi
  sweep_label
  if [ "$code" -ne 0 ] && [ -s "$log" ]; then
    (umask 077 && mkdir -p "$BACKUPS" && cp "$log" "$BACKUPS/fresh-start-$mode-$stamp.log") && say "the detailed log is on the server, root only"
  fi
  rm -rf "$work"
  exit "$code"
}
trap finish EXIT
trap 'exit 143' INT TERM HUP

if [ "$mode" = look ]; then
  check
  [ "$bad" = 0 ] || fail "$bad things are not ready; nothing was changed"
  say "RESULT: ready. Nothing was changed. The words: fresh start $today with $n_business businesses and $n_people people"
  exit 0
fi

if [ "$mode" = settle ]; then
  find_folders || fail "the hub's or the engine's files were not found"
  hub -m pulsar.ignition --root /srv/pulsar migrate "$site" --engine pulsar >>"$log" || fail "bringing the businesses up to date failed"
  count
  say "RESULT: up to date"
  exit 0
fi

if [ "$mode" = back ]; then
  case "$(state phase)" in done | running | stuck) ;; *) fail "there is no clean start to go back from; nothing was changed" ;; esac
  copy=$(state copy)
  [ -s "$copy/whole" ] || fail "the copy of the clean start is not on the server any more; nothing was changed"
  set_state stuck # until it is through: a second "back" picks it up
  undo "$copy" || fail "going back did not finish. Nothing is lost; run it again"
  set_state back
  say "RESULT: everything is as it was before the clean start"
  exit 0
fi

if [ "$mode" = clear-old ]; then
  [ "$(state phase)" = done ] || fail "no clean start went through on this server; nothing was changed"
  [ $(($(date +%s) - $(state at))) -ge $((KEEP_DAYS * 86400)) ] || fail "the clean start is less than $KEEP_DAYS days old: its copy is the way back; nothing was changed"
  old=$(state copy)
  [[ "$old" == "$BACKUPS"/fresh-start-2* ]] || fail "unexpected folder; nothing was changed"
  # Every copy on this server that was made before the clean start, and its own.
  n=$(find "$BACKUPS" -mindepth 1 -maxdepth 1 ! -newer "$old/whole" | wc -l)
  find "$BACKUPS" -mindepth 1 -maxdepth 1 ! -newer "$old/whole" -exec rm -rf {} +
  rm -rf "${old:?}"
  # The old installs (scripts/rakazo_archive.sh, scripts/engine_db_move.sh) kept "until Ray's yes". One that runs stays.
  gone=0
  for id in $(docker ps -aq --filter "label=com.docker.compose.project=rakazo") $(docker ps -aq --filter "name=^sticks-engine-postgres-1$"); do
    if [ "$(docker inspect -f '{{.State.Running}}' "$id")" = true ]; then
      say "an old container still runs, so it stays"
      continue
    fi
    volumes=$(docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' "$id")
    docker rm "$id" >>"$log" 2>&1 || fail "an old container could not be removed"
    for v in $volumes; do docker volume rm "$v" >>"$log" 2>&1 || true; done # one that is still used elsewhere stays
    gone=$((gone + 1))
  done
  aside=$(live_sql -d postgres -c "SELECT datname FROM pg_database WHERE datname = 'rakazo_archive' OR datname ~ '(_moved_|_failed_)[0-9]'")
  for d in $aside; do drop_db "$d" || fail "an old database could not be dropped"; done
  say "old installs removed: $gone containers, $(wc -w <<<"$aside") databases"
  say "RESULT: older copies deleted from the server: $n, and the one of the clean start"
  exit 0
fi

# ---- the clean start ------------------------------------------------------------------------------------------------
mark "1 of 8: check"
check
[ "$bad" = 0 ] || fail "$bad things are not ready; nothing was changed"
[ "$n_business" = "$counted_b" ] && [ "$n_people" = "$counted_p" ] ||
  fail "there are $n_business businesses and $n_people people now, not what was counted: look again; nothing was changed"

mark "2 of 8: pause the Sticks"
[ -n "$(engine_call POST /internal/drain)" ] || fail "the engine did not pause; nothing was changed"
quiet=0
end=$((SECONDS + DRAIN_MAX))
while [ "$quiet" -lt 2 ]; do
  if engine_call POST /internal/drain | grep -Eq '"active_runs": *0[,}]'; then quiet=$((quiet + 1)); else quiet=0; fi
  if [ $SECONDS -ge $end ]; then
    engine_call POST /internal/resume >/dev/null
    fail "Sticks are still working: try again at a quieter time; nothing was changed"
  fi
  sleep 2
done

mark "3 of 8: stop the hub and the Sticks, and copy everything"
down_at=$(date +%s)
set_state running
start_again() { # nothing has been changed yet: only start what was stopped
  compose "${ENGINE_FILES[@]}" up -d --no-deps sticks-engine >>"$log" 2>&1
  compose up -d --no-deps app >>"$log" 2>&1
  wait_healthy "$ENGINE" 300 && engine_call POST /internal/resume >/dev/null
  set_state back
  rm -rf "${copy:?}"
  fail "$1; nothing was changed, the hub and the Sticks are started again"
}
stop_all || start_again "the hub or the engine did not stop"
make_copy() {
  umask 077
  mkdir -p "$copy" || return 1
  printf '%s\n' "$hub_db" >"$copy/hub_db"
  printf '%s\n' "$HUB_DIR" >"$copy/hub_dir"
  printf '%s\n' "$ENGINE_DIR" >"$copy/engine_dir"
  [ ! -f sites/routes/businesses.list ] || cp sites/routes/businesses.list "$copy/businesses.list" || return 1
  rows_in live_sql "$hub_db" >"$copy/hub.rows" && rows_in live_sql "$ENGINE_DB" >"$copy/engine.rows" || return 1
  local db
  for db in "$hub_db" "$ENGINE_DB"; do
    docker exec "$LIVE_PG" pg_dump -U postgres -Fc -d "$db" >"$copy/$db.pgdump" 2>>"$log" && [ -s "$copy/$db.pgdump" ] || return 1
  done
  tar -C "$HUB_DIR" --exclude=./run -cf "$copy/hub-files.tar" . 2>>"$log" || return 1
  tar -C "$ENGINE_DIR" -cf "$copy/engine-files.tar" . 2>>"$log" || return 1
  tar -xOf "$copy/engine-files.tar" ./secrets/content_key | cmp -s - "$ENGINE_DIR/secrets/content_key" || return 1
  tar -tf "$copy/hub-files.tar" >/dev/null 2>>"$log"
}
make_copy || start_again "the copy failed"
opens_again() ( # in a spare Postgres, table by table
  start_spare_postgres "$(rand)"
  copy_roles "$hub_db" "$(rand)"
  restore_into_spare "$hub_db" "$copy/$hub_db.pgdump" "$(owner_of "$hub_db")" hub
  restore_into_spare "$ENGINE_DB" "$copy/$ENGINE_DB.pgdump" "$(owner_of "$ENGINE_DB")" engine
  rows_in spare_sql "$hub_db" >"$work/hub.rows" && rows_in spare_sql "$ENGINE_DB" >"$work/engine.rows" &&
    cmp -s "$copy/hub.rows" "$work/hub.rows" && cmp -s "$copy/engine.rows" "$work/engine.rows"
)
if (
  trap - EXIT
  opens_again
); then sweep_label; else start_again "the copy does not open again with the same rows"; fi
date -u +%FT%TZ >"$copy/whole"
sync -f "$copy"
say "copied and opened again: $(wc -l <"$copy/hub.rows") tables of the hub, $(wc -l <"$copy/engine.rows") of the Sticks, and their files"

mark "4 of 8: the old data goes"
touched=1
cp "$HUB_DIR/sites/$site/site_config.json" "$work/old_config.json"
cp "$HUB_DIR/sites/common_site_config.json" "$HUB_DIR/sites/apps.txt" "$work/" 2>>"$log" || fail "the hub's shared settings were not found"
drop_db "$hub_db" && drop_db "$ENGINE_DB" || fail "the old databases could not be dropped"
empty_folder "$HUB_DIR" run || fail "the hub's files could not be cleared"
empty_folder "$ENGINE_DIR" secrets || fail "the Sticks' files could not be cleared"
mkdir -p "$HUB_DIR/sites" "$HUB_DIR/logs"
cp "$work/common_site_config.json" "$work/apps.txt" "$HUB_DIR/sites/"
chown -R 999:999 "$HUB_DIR/sites" "$HUB_DIR/logs"

mark "5 of 8: a new, empty hub"
HUB_MODE=0 hub -m pulsar.ignition --root /srv/pulsar new-site "$site" --persona control --engine pulsar >>"$log" || fail "the new hub was not made"
# The hub's own settings come along; its database, and the key of what was encrypted in the old one, do not.
kept=$(
  python3 - "$work/old_config.json" "$HUB_DIR/sites/$site/site_config.json" <<'PY'
import json, os, sys
old, path = json.load(open(sys.argv[1])), sys.argv[2]
new = json.load(open(path))
more = {k: v for k, v in old.items() if k not in new and not k.startswith("db_")}
new.update(more)
with open(path + ".tmp", "w") as fh:
    json.dump(new, fh, indent=1)
st = os.stat(path)
os.chown(path + ".tmp", st.st_uid, st.st_gid)
os.chmod(path + ".tmp", st.st_mode & 0o777)
os.replace(path + ".tmp", path)
print(len(more))
PY
) || fail "the hub's own settings could not be kept"
say "settings of the hub that came along: $kept"
HUB_MODE=0 hub -m pulsar.business_mode_move --apply --files >>"$log" || fail "the new hub could not be made ready for businesses"
hub -m pulsar.ignition --root /srv/pulsar migrate "$site" --engine pulsar >>"$log" || fail "filling the new hub failed"
hub -m pulsar.engine_spaces platform --no-engine >>"$log" || fail "making Sticks Platforms failed"
hub -m pulsar.ignition --root /srv/pulsar migrate "$site" --engine pulsar >>"$log" || fail "filling the new hub failed the second time"
hub -m pulsar.engine_spaces platform-admin >>"$log" || fail "making the platform administrator failed"
hub -m pulsar.engine_spaces hosts >"$work/hosts" || fail "reading the business addresses failed"
grep -qx "sp.$base" "$work/hosts" || fail "Sticks Platforms has no address"
mkdir -p sites/routes && cat "$work/hosts" >sites/routes/businesses.list

mark "6 of 8: start the Sticks, empty"
start_engine || fail "the engine did not start on an empty database"

mark "7 of 8: start the hub"
compose up -d --no-deps app >>"$log" 2>&1 || fail "the hub did not start"
wait_hub 240 || fail "the hub does not answer"
app=$(hub_id)
docker exec -e "BASE=$base" -e WAIT=60 "$app" python -c "$HUB_PROBE" || fail "the hub does not answer as it should"
docker exec -u 999:999 -e "IGNITION_SITE=$site" -e "PULSAR_SITE_CONFIG=/srv/pulsar/sites/$site/site_config.json" \
  -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
  -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 "$app" python -m pulsar.engine_spaces register-all >"$work/register.json" 2>>"$log" || fail "the hub could not reach the engine"
python3 -c 'import json,sys; sys.exit(0 if (json.load(open(sys.argv[1])).get(sys.argv[2]) or {}).get("organization") else 1)' \
  "$work/register.json" "$HOME_BUSINESS" || fail "the engine did not take Sticks Platforms"
docker exec -e "BASE=$base" "$app" python -c "$LISTENER_PROBE" || fail "the hub refuses the engine's calls"
wait_healthy "$app" 150 || fail "Docker does not call the hub healthy"

mark "8 of 8: let work in, and count"
engine_call POST /internal/resume >/dev/null
count
[ "$n_business" = 1 ] && [ "$(docs "doctype IN ('Customer', 'Sales Invoice', 'Project', 'Task')")" = 0 ] || fail "the new hub is not empty"
finished=1
set_state done
say "the hub was away for $(($(date +%s) - down_at))s"
say "RESULT: a clean start. The copy of before is on the server, root only: $(basename "$copy")"
say "next: our own businesses (own-businesses-add, own-businesses-link, the owner job), then settle"
