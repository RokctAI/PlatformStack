#!/usr/bin/env bash
# Puts the nightly backup back on a NEW, empty server, after the old one was lost (agent queue item 681). The whole way,
# for somebody who has never done it, is in BRING-BACK.md beside this file. Runs as root from the shipped platform/
# folder, by pulsar-deploy-run bring-back, which the "Bring the server back" workflow calls:
#   bring_back.sh look [YYYY-MM-DD]       which copy is there, and does our password open it? Changes nothing
#   bring_back.sh put-back [YYYY-MM-DD]   puts it back (without a day: the newest copy)
# After put-back the ordinary update ("Build (Smart)") starts the hub, the engine and the websites on what was put back.
# It must come BEFORE that update: a hub that starts on an empty server makes itself a new, empty database.
#
# What it does, in this order. Nothing is written before every piece of the copy has been opened:
#   1 the newest copy from GitHub, checked against its own list, every piece opened with BACKUP_PASSPHRASE from .env
#   2 our Postgres, with the password from the settings
#   3 the databases. A dump names the owners but doesn't make them, so they are made first; each site's own gets
#     the password that stands in its site_config.json. The engine gives its own login a new password when it starts
#   4 the hub's files, the Sticks' files, the engine's secrets (with the key that opens the chats), the mailboxes and the mail
#     server's signing keys
#   5 the settings that only stood on the lost server: that one site serves every business (scripts/one_site_switch.sh)
#
# It never touches a server that has a hub or an engine. One that was cut off halfway starts over: it takes away only what
# it had put there itself, and the update refuses to run until it is through (STATE_FILE).
# The repo is public and so are its run logs: days, counts and fixed words only. The rest is in LOG, root only.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export ROKCT_BACKUP_ENV=${ROKCT_BACKUP_ENV:-$PWD/.env} ROKCT_BACKUP_KIT=${ROKCT_BACKUP_KIT:-$HERE/backupkit.py}
# shellcheck source=lib.sh
. "$HERE/lib.sh"

DB=platform-db-1
ENGINE=rokct-sticks-engine
DB_VOLUME=platform_control-db-data
HUB_VOLUME=platform_pulsar-hub-data
ENGINE_VOLUME=sticks-engine_sticks-engine-data
# deploy_master_control_plane.sh takes the keys from here into the mail server's own volume when it starts for the first time
HOST_MAIL=${ROKCT_BRING_BACK_MAIL:-/etc/exim4}
STATE_FILE=${ROKCT_BRING_BACK_STATE:-/etc/rokct/bring-back}
WORK_ROOT=${ROKCT_BACKUP_WORK:-/var/tmp/rokct-backup}
LOG=${ROKCT_BRING_BACK_LOG:-/var/log/rokct-bring-back.log}

say() { echo "bring back: $*"; }
stop() {
  echo "::error title=Bring the server back::$*" >&2
  exit 1
}
trap 'echo "::error title=Bring the server back::stopped at line $LINENO; the rest is in $LOG on the server" >&2' ERR
mode=${1:-}
day=${2:-}
case "$mode" in look | put-back) ;; *) stop "use look or put-back" ;; esac
[ -z "$day" ] || [[ "$day" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || stop "a day is written like 2027-01-31"
[ -s docker-compose.yml ] && [ -s .env ] || stop "the platform's files or its settings are not on this server yet"

# --- is this server empty?
need_cmds docker git openssl python3 base64 tar
docker info >/dev/null 2>&1 || stop "Docker does not answer on this server"
exists() { docker inspect "$1" >/dev/null 2>&1; }
phase=$(sed -n 's/^phase=//p' "$STATE_FILE" 2>/dev/null | tail -1) || phase=
[ -z "$(docker ps -aq --filter "name=^${HUB_APP_PREFIX}")" ] && ! exists "$ENGINE" ||
  stop "this server has a hub or an engine already, so nothing is put back. A new server that got an update too early is made empty again at the hosting company (reinstall)"
[ "$phase" != done ] || stop "the copy is already on this server. Next: the update, \"Build (Smart)\""
if [ "$phase" != working ]; then
  ! exists "$DB" || stop "there is a Postgres on this server already, so nothing is put back"
  for v in "$DB_VOLUME" "$HUB_VOLUME" "$ENGINE_VOLUME" "$MAIL_BOXES_VOLUME"; do
    ! docker volume inspect "$v" >/dev/null 2>&1 || stop "there are data of a hub on this server already, so nothing is put back"
  done
fi

env_of() { sed -n "s/^$1=//p" .env | tail -1; }
base=$(env_of TENANT_DOMAIN)
base=${base:-usesticks.com}
site=$(env_of SITE_NAME)
site=${site:-platform.$base}
[[ "$base" =~ ^[a-z0-9.-]{3,120}$ && "$site" =~ ^[a-z0-9.-]{1,120}$ ]] || stop "unexpected address in the settings"
load_secrets
[ "$OFFSITE" = yes ] || stop "BACKUP_PASSPHRASE is empty in the settings, so no copy can be opened"

# --- 1: the copy, opened
: >>"$LOG"
chmod 600 "$LOG"
mkdir -p "$WORK_ROOT"
rm -rf "$WORK_ROOT"/bring-back.* # left by a try that was cut off; what it opened is in there
WORK=$(mktemp -d "$WORK_ROOT/bring-back.XXXXXX")
trap 'rm -rf "${WORK:?}"' EXIT
trap 'exit 143' TERM INT HUP
clone_backup_repo "$WORK/repo" 2>>"$LOG"
sets=$(find "$WORK/repo" -mindepth 1 -maxdepth 1 -type d -name '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' -printf '%f\n' | sort)
[ -n "$sets" ] || stop "no copy found in $REPO_NAME: is it there, and may MONOREPO_PAT read it?"
say "copies of these days: $(xargs <<<"$sets")"
day=${day:-$(tail -1 <<<"$sets")}
SET=$WORK/repo/$day
[ -d "$SET" ] || stop "there is no copy of $day"
python3 "$KIT" verify "$SET" >>"$LOG" 2>&1 || stop "the copy of $day is damaged. Take an earlier day"
OPEN=$WORK/open
mkdir "$OPEN"
pieces=$(python3 -c 'import json,sys; print("\n".join(f["name"] for f in json.load(open(sys.argv[1]))["files"]))' "$SET/MANIFEST.json")
need=$(($(du -sb "$SET" | cut -f1) * 12 + 2147483648)) # it opens to several times its size, and the databases need room too
free=$(df -B1 --output=avail "$WORK_ROOT" | tail -1 | tr -d ' ')
[ "$free" -ge "$need" ] || stop "too little free disk: $((need / 1073741824 + 1)) GB are needed"
while read -r piece; do
  [[ "$piece" =~ ^[A-Za-z0-9_.-]+\.enc$ ]] || stop "the copy of $day holds something that is not a locked piece"
  python3 "$KIT" assemble "$SET" "$piece" "$WORK/sealed" >/dev/null
  unseal "$WORK/sealed" >"$OPEN/${piece%.enc}" 2>>"$LOG" || stop "the password in the settings does not open the copy of $day"
  rm -f "$WORK/sealed"
  case "$piece" in
  *.pgdump.enc) [ "$(head -c 5 "$OPEN/${piece%.enc}")" = PGDMP ] || stop "a database in the copy of $day is damaged" ;;
  *.tar.enc) tar -tf "$OPEN/${piece%.enc}" >/dev/null 2>>"$LOG" || stop "files in the copy of $day are damaged" ;;
  esac
done <<<"$pieces"
rm -rf "$WORK/repo"
for f in hub-files engine-secrets engine-files; do [ -s "$OPEN/$f.tar" ] || stop "the copy of $day is not whole: $f is missing"; done
[ "$(tar -xOf "$OPEN/engine-secrets.tar" secrets/content_key | wc -c)" -gt 0 ] || stop "the copy of $day has no key for the chats"
# Another address in the settings than in the copy, and the hub would make itself a new, empty site beside the old one.
tar -xOf "$OPEN/hub-files.tar" "./sites/$site/site_config.json" >"$WORK/site_config.json" 2>>"$LOG" ||
  stop "the copy of $day is of a hub at another address than PLATFORM_DOMAIN in the settings"
hub_db=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["db_name"])' "$WORK/site_config.json")
[[ "$hub_db" =~ ^[a-z0-9_]{1,63}$ ]] || stop "unexpected database name in the copy"
[ -s "$OPEN/hub-db-$hub_db.pgdump" ] || stop "the copy of $day is not whole: the hub's database is missing"
say "the copy of $day is whole and our password opens it: $(find "$OPEN" -name '*.pgdump' | wc -l) databases, the hub's files, the Sticks' files and the key that opens the chats"
if [ "$mode" = look ]; then
  say "nothing was changed"
  exit 0
fi

# --- 2: Postgres
set_phase() {
  mkdir -p "$(dirname "$STATE_FILE")"
  printf 'phase=%s\ncopy=%s\nat=%s\n' "$1" "$day" "$(date -u +%FT%TZ)" >"$STATE_FILE.tmp" && mv "$STATE_FILE.tmp" "$STATE_FILE"
}
if [ "$phase" = working ]; then
  say "an earlier try was cut off halfway: it starts over"
  docker rm -f "$DB" >/dev/null 2>&1 || true
  for v in "$DB_VOLUME" "$HUB_VOLUME" "$ENGINE_VOLUME" "$MAIL_BOXES_VOLUME"; do docker volume rm "$v" >/dev/null 2>&1 || true; done
fi
set_phase working
for n in rokct_tenants rokct_models rokct_cold; do docker network inspect $n >/dev/null 2>&1 || docker network create $n >/dev/null; done
docker network inspect rokct_db >/dev/null 2>&1 || docker network create --internal rokct_db >/dev/null
if [ -n "${GHCR_TOKEN:-}" ]; then ghcr_compose pull -q db >>"$LOG" 2>&1 || stop "the image of our Postgres could not be fetched"; fi
docker compose up -d db >>"$LOG" 2>&1 || stop "Postgres did not start"
for i in $(seq 90); do
  # over TCP: the first start answers on its socket before it restarts for real
  if docker exec "$DB" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then break; fi
  [ "$i" != 90 ] || stop "Postgres did not start"
  sleep 2
done

# --- 3: the databases
sql() { docker exec -i "$DB" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres "$@"; }
# SQL that makes the owners a dump names, from what pg_restore would run; the arguments are the sites' own configs, each
# with its login: a business may still have a site and a database of its own from before there was one site for all.
ROLES=$(
  cat <<'PY'
import json, re, sys
NAME = r'("(?:[^"]|"")+"|[a-z_][a-z0-9_$]*)'
names = set()
def add(text):
    for n in re.findall(NAME, text):
        n = n[1:-1].replace('""', '"') if n[0] == '"' else n
        if n not in ("postgres", "public", "current_user", "session_user") and not n.startswith("pg_"):
            names.add(n)
for line in sys.stdin:
    for p in (r"^ALTER .* OWNER TO %s;$", r"^ALTER DEFAULT PRIVILEGES FOR ROLE %s ", r"^ALTER ROLE %s IN DATABASE ", r"^SET SESSION AUTHORIZATION %s;$"):
        m = re.match(p % NAME, line)
        if m:
            add(m[1])
    m = re.match(r"^(?:ALTER DEFAULT PRIVILEGES .*)?(?:GRANT|REVOKE) .* (?:TO|FROM) (%s)(?: WITH GRANT OPTION)?;$" % NAME, line)
    if m and m[1].upper() != "PUBLIC":
        add(m[1])
    m = re.match(r"^CREATE POLICY .*? TO (.+?)(?: USING | WITH CHECK |;$)", line)
    if m:
        add(re.sub(r"\bPUBLIC\b", "public", m[1]))
sites = {}
for path in sys.argv[1:]:
    conf = json.load(open(path))
    if conf.get("db_name") and conf.get("db_password"):
        sites[conf.get("db_user") or conf["db_name"]] = conf["db_password"]
names.update(sites)
q = lambda n: '"' + n.replace('"', '""') + '"'
s = lambda t: "'" + t.replace("'", "''") + "'"
print("SET standard_conforming_strings = on;")
for n in sorted(names):
    print("DO $r$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s) THEN CREATE ROLE %s NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $r$;" % (s(n), q(n)))
for n in sorted(sites):
    print("ALTER ROLE %s LOGIN PASSWORD %s;" % (q(n), s(sites[n])))
PY
)
mkdir "$WORK/configs"
tar -C "$WORK/configs" --no-same-owner --wildcards --no-wildcards-match-slash -xf "$OPEN/hub-files.tar" './sites/*/site_config.json'
for dump in "$OPEN"/*.pgdump; do
  docker exec -i "$DB" pg_restore -C -s -f - <"$dump" 2>>"$LOG" | python3 -c "$ROLES" "$WORK"/configs/sites/*/site_config.json >"$WORK/roles.sql" ||
    stop "a database's owners could not be read"
  sql -d postgres <"$WORK/roles.sql" >>"$LOG" 2>&1 || stop "a database's owners could not be made"
  # -C makes the database itself again, with its own name, owner, rights and settings
  docker exec -i "$DB" pg_restore -U postgres --exit-on-error -C -d postgres <"$dump" >>"$LOG" 2>&1 || stop "a database could not be put back"
done
tables=$(sql -d "$hub_db" -c "SELECT count(*) FROM information_schema.tables WHERE table_type = 'BASE TABLE' AND table_schema = 'public'")
[ "$tables" -gt 0 ] || stop "the hub's database came back empty"
say "the databases are back"

# --- 4: the files
# With this server's own (GNU) tar and by number, as the copy was made: a name such as "ping" is another number elsewhere.
unpack() { # <compose project> <its name for the volume> <volume> <archive>...
  local at project=$1 name=$2 volume=$3 a
  shift 3
  docker volume create --label "com.docker.compose.project=$project" --label "com.docker.compose.volume=$name" "$volume" >/dev/null
  at=$(docker volume inspect -f '{{.Mountpoint}}' "$volume")
  [ -d "$at" ] || stop "the folder of a volume was not found"
  for a in "$@"; do tar -C "$at" --numeric-owner -xpf "$OPEN/$a.tar" 2>>"$LOG" || stop "the files could not be put back"; done
}
unpack platform pulsar-hub-data "$HUB_VOLUME" hub-files
unpack sticks-engine sticks-engine-data "$ENGINE_VOLUME" engine-files engine-secrets
say "the files are back, and the key that opens the chats"
# Copies from before January 2027 have no mail in them.
if [ -s "$OPEN/mail-boxes.tar" ]; then unpack platform control-exim4-mailboxes "$MAIL_BOXES_VOLUME" mail-boxes; fi
if [ -s "$OPEN/mail-keys.tar" ]; then
  mkdir -p "$HOST_MAIL" # root only; inside it the keys keep the owners and rights that the mail server gave them
  rm -rf "${HOST_MAIL:?}/dkim"
  tar -C "$HOST_MAIL" --numeric-owner -xpf "$OPEN/mail-keys.tar" 2>>"$LOG" || stop "the mail server's signing keys could not be put back"
  say "the mailboxes are back, and the mail server's signing keys: nothing to change for them in the DNS"
else
  say "this copy has no signing keys of the mail server: it makes new ones, which the DNS has to name (BRING-BACK.md, step 7)"
fi

# --- 5: the settings that only the lost server had
one_site=$(sql -d "$hub_db" -c "SELECT count(*) FROM information_schema.columns WHERE table_name = 'tabPulsar Document' AND column_name = 'tenant'")
if [ "$one_site" -gt 0 ]; then
  grep -vE '^(PULSAR_MULTI_TENANT|PULSAR_TENANT_BASE_DOMAIN|BUSINESS_BASE_DOMAIN)=' .env >.env.new || true
  printf 'PULSAR_MULTI_TENANT=1\nPULSAR_TENANT_BASE_DOMAIN=%s\nBUSINESS_BASE_DOMAIN=%s\n' "$base" "$base" >>.env.new
  chmod 600 .env.new
  mv .env.new .env
  # The first address to get a certificate; the others follow by themselves (scripts/business_addresses.sh).
  mkdir -p sites/routes
  printf 'sp.%s\n' "$base" >sites/routes/businesses.list
  chmod 0644 sites/routes/businesses.list
  say "one site for every business: set, as on the lost server"
fi
sync
set_phase done
say "DONE. The copy of $day is on this server. Next: the update, \"Build (Smart)\""
