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
# Practice run of switch day on copies (Ray 2026-12-22 "Yes": write the practice run on copies; he is asked again
# before it runs on the server). Run as root from platform/ by `pulsar-deploy-run one-site-rehearsal`
# (.github/workflows/one-site-rehearsal.yml). The live hub, engine and database are only read:
#   - reads: which images the live hub, engine and Postgres run, the hub's site name and its site config, database
#     sizes, role names and table counts (SELECT only), and one pg_dump each of the hub's database and the engine's;
#   - everything else happens in throwaway containers on their own internal network (no way out, so no mail, payment
#     or engine call can leave them): a spare Postgres holding the two copies, the engine's rename command, and a
#     hub on the business-mode setting.
# Steps on the copies, in switch-day order: the engine's rename of tenant hub to sticks-platforms (a check, the
# rename, the way back, the rename again), then Pulsar's move into business mode (dry run, the move, a second move
# that must change nothing), the business-mode migrate, Sticks Platforms with its admin, a second migrate, and the
# hub started on the copy, asked at sp.usesticks.com, platform.usesticks.com and an address no business has.
# This repo is public and so are its run logs: it prints only counts, sizes, timings and HTTP codes.
# It stops before starting anything when the disk or memory is short. Everything it makes carries the label
# rokct.rehearsal and is removed when it ends, also when it fails or is stopped (TERM, INT, HUP); a run that was
# killed outright (power, OOM) is swept away at the start of the next one, or by `--clean-only`.
set -euo pipefail

LABEL=rokct.rehearsal
LIVE_PG=${HUB_DB_CONTAINER:-platform-db-1}
ENGINE=${STICKS_ENGINE_CONTAINER:-rokct-sticks-engine}
ENGINE_DB=${STICKS_ENGINE_DB:-sticks_shared}
WORK_BASE=${REHEARSAL_WORK_BASE:-/var/tmp}
LOG_DIR=${REHEARSAL_LOG_DIR:-/var/backups/rokct}
MEMINFO=${REHEARSAL_MEMINFO:-/proc/meminfo}
BASE_DOMAIN=${REHEARSAL_BASE_DOMAIN:-usesticks.com}
ORG_CLI=/opt/sticks/build/up/apps/sticks-engine/dist/sticks-org.mjs
# Memory caps of the throwaway containers; the spare Postgres and one other run at a time.
PG_MEM=768m HUB_MEM=1g ENGINE_MEM=512m
NEED_MEM_MB=${REHEARSAL_NEED_MEM_MB:-2304} # 768 + 1024 + 512 MB margin for the live services

say() { echo "rehearsal: $*"; }
fail() {
  echo "::error title=One-site practice run::$1" >&2
  exit 1
}

# Removes everything a practice run makes: containers, the spare Postgres volume, the network and the work folders.
sweep() {
  local ids
  ids=$(docker ps -aq --filter "label=$LABEL" 2>/dev/null || true)
  [ -z "$ids" ] || docker rm -f $ids >/dev/null 2>&1 || true
  ids=$(docker volume ls -q --filter "label=$LABEL" 2>/dev/null || true)
  [ -z "$ids" ] || docker volume rm -f $ids >/dev/null 2>&1 || true
  ids=$(docker network ls -q --filter "label=$LABEL" 2>/dev/null || true)
  [ -z "$ids" ] || docker network rm $ids >/dev/null 2>&1 || true
  find "$WORK_BASE" -maxdepth 1 -type d -name 'rokct-rehearsal-*' -exec rm -rf -- {} + 2>/dev/null || true
}

exec 9>"${REHEARSAL_LOCK:-/run/rokct-rehearsal.lock}"
flock -n 9 || fail "another practice run is running"

leftovers() {
  {
    docker ps -aq --filter "label=$LABEL"
    docker volume ls -q --filter "label=$LABEL"
    docker network ls -q --filter "label=$LABEL"
  } 2>/dev/null | grep -c . || true
}

if [ "${1:-}" = --clean-only ]; then
  sweep
  left=$(leftovers)
  say "cleaned; practice-run leftovers now: $left"
  exit 0
fi

start=$(date +%s)
R=rokct-rehearsal-$(date -u +%Y%m%dT%H%M%SZ)
work=$WORK_BASE/$R
step=start
log=""
finish() {
  code=$?
  set +e
  if [ "$code" -ne 0 ] && [ -n "$log" ] && [ -s "$log" ]; then
    mkdir -p "$LOG_DIR" && chmod 700 "$LOG_DIR" && (umask 077 && cp "$log" "$LOG_DIR/$R.log") &&
      say "the detailed log is kept on the server, root only: $LOG_DIR/$R.log"
  fi
  sweep
  left=$(leftovers)
  say "cleaned up (leftovers: $left), $(($(date +%s) - start))s in all"
  [ "$code" -eq 0 ] && say "RESULT: every step passed" || say "RESULT: stopped at step '$step'"
  exit "$code"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

sweep # a run killed outright leaves its things behind: take them away first
(umask 077 && mkdir -p "$work/root/sites" "$work/secrets" "$work/out")
log=$work/detail.log
: >"$log"
mark() {
  step=$1
  say "step: $1 ($(($(date +%s) - start))s)"
}
rand() { openssl rand -hex 24; }
# The numbers of a JSON report, one "path: n" line each (no names of people, no addresses, no ids).
counts() {
  python3 -c '
import json, sys
try:
    data = json.loads(sys.stdin.read() or "null")
except ValueError:
    print("  (no report)"); sys.exit(0)
out = []
def walk(x, path):
    if isinstance(x, bool) or isinstance(x, (int, float)):
        out.append("  %s: %s" % (path or "value", str(x).lower() if isinstance(x, bool) else x))
    elif isinstance(x, dict):
        for k in sorted(x):
            walk(x[k], (path + "." if path else "") + str(k))
    elif isinstance(x, list):
        out.append("  %s: %d items" % (path, len(x)))
walk(data, "")
print("\n".join(out[:80]) + ("\n  ... %d more" % (len(out) - 80) if len(out) > 80 else ""))
'
}
# One line on why a step failed, from its stderr: the last error line, with email addresses and the values Postgres
# quotes in key errors ("Key (email)=(...)") taken out, at most 200 characters. The rest stays in the server-side log.
reason() {
  python3 -c '
import re, sys
lines = [l.strip() for l in open(sys.argv[1], errors="replace") if l.strip()]
errs = [l for l in lines if re.search(r"(Error|Exception|error|refuse)", l)]
line = (errs or lines or ["(nothing on stderr)"])[-1]
line = re.sub(r"=\([^)]*\)", "=(...)", line)
line = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "(email)", line)
line = re.sub(r"DETAIL.*", "", line)
print("".join(c for c in line if c.isprintable())[:200])
' "$1"
}
live_sql() { docker exec -i "$LIVE_PG" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres "$@"; }
spare_sql() { docker exec -i "$R-pg" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres "$@"; }

mark "read the live setup (read only)"
cd "${REHEARSAL_PLATFORM_DIR:-.}"
app=$(docker compose ps -q app) && [ -n "$app" ] || fail "the live hub is not running"
hub_image=$(docker inspect -f '{{.Image}}' "$app")
engine_image=$(docker inspect -f '{{.Image}}' "$ENGINE") || fail "the engine container is missing"
pg_image=$(docker inspect -f '{{.Image}}' "$LIVE_PG") || fail "the hub Postgres is missing"
site=$(docker exec "$app" printenv PULSAR_SITE) && [[ "$site" =~ ^[a-z0-9.-]{1,120}$ ]] || fail "cannot read the hub's site name"
(umask 077 && docker exec "$app" cat "/srv/pulsar/sites/$site/site_config.json" >"$work/live_site_config.json") ||
  fail "cannot read the hub's site config"
hub_db=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["db_name"])' "$work/live_site_config.json")
[[ "$hub_db" =~ ^[a-z0-9_]{1,63}$ ]] || fail "unexpected hub database name"
[[ "$ENGINE_DB" =~ ^[a-z0-9_]{1,63}$ ]] || fail "unexpected engine database name"
for db in "$hub_db" "$ENGINE_DB"; do
  [ "$(live_sql -d postgres -c "SELECT count(*) FROM pg_database WHERE datname = '$db'")" = 1 ] || fail "database $db is not in $LIVE_PG"
done

mark "check disk and memory"
size_of() { live_sql -d postgres -c "SELECT pg_database_size('$1')"; }
hub_size=$(size_of "$hub_db")
engine_size=$(size_of "$ENGINE_DB")
data=$((hub_size + engine_size))
# Dumps (at most the data's size) beside the restored copies (the data's size again) and their write-ahead log:
# three times the data, plus 1 GiB.
need=$((data * 3 + 1073741824))
docker_root=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)
for d in "$work" "$docker_root"; do
  free=$(df -B1 --output=avail "$d" | tail -1 | tr -d ' ')
  say "free disk at $d: $((free / 1048576)) MB, needed $((need / 1048576)) MB"
  [ "$free" -ge "$need" ] || fail "not enough free disk at $d: need $((need / 1048576)) MB, have $((free / 1048576)) MB"
done
avail=$(awk '/^MemAvailable:/ {print int($2 / 1024)}' "$MEMINFO")
say "databases: hub $((hub_size / 1048576)) MB, engine $((engine_size / 1048576)) MB; memory available ${avail} MB, needed ${NEED_MEM_MB} MB"
[ "${avail:-0}" -ge "$NEED_MEM_MB" ] || fail "not enough free memory: need ${NEED_MEM_MB} MB, have ${avail} MB"

mark "copy the two databases (pg_dump, read only)"
for db in "$hub_db" "$ENGINE_DB"; do
  (umask 077 && docker exec "$LIVE_PG" pg_dump -U postgres -Fc -d "$db" >"$work/$db.pgdump") || fail "pg_dump of a database failed"
  [ -s "$work/$db.pgdump" ] || fail "a copy came out empty"
done
say "copies: hub $(($(stat -c %s "$work/$hub_db.pgdump") / 1048576)) MB, engine $(($(stat -c %s "$work/$ENGINE_DB.pgdump") / 1048576)) MB"
roles=$(live_sql -d postgres -c "SELECT rolname FROM pg_roles WHERE rolname <> 'postgres' AND rolname NOT LIKE 'pg\_%' ORDER BY 1")
owner_of() { live_sql -d postgres -c "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '$1'"; }
tables_in() { "$1" -d "$2" -c "SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"; }
hub_owner=$(owner_of "$hub_db")
engine_owner=$(owner_of "$ENGINE_DB")
live_hub_tables=$(tables_in live_sql "$hub_db")
live_engine_tables=$(tables_in live_sql "$ENGINE_DB")

mark "start the spare Postgres (internal network, ${PG_MEM})"
pg_pw=$(rand)
site_pw=$(rand)
admin_pw=$(rand)
(umask 077 && printf 'POSTGRES_USER=postgres\nPOSTGRES_PASSWORD=%s\n' "$pg_pw" >"$work/pg.env")
docker network create --internal --label "$LABEL=$R" "$R-net" >/dev/null
docker volume create --label "$LABEL=$R" "$R-pg" >/dev/null
docker run -d --name "$R-pg" --label "$LABEL=$R" --network "$R-net" --network-alias rehearsal-db \
  --memory "$PG_MEM" --cpus 1 --env-file "$work/pg.env" -v "$R-pg:/var/lib/postgresql/data" "$pg_image" >/dev/null
for _ in $(seq 1 60); do
  docker exec "$R-pg" pg_isready -U postgres >/dev/null 2>&1 && break
  sleep 2
done
docker exec "$R-pg" pg_isready -U postgres >/dev/null 2>&1 || fail "the spare Postgres did not start"

mark "restore the copies into the spare Postgres"
# Role names only (no passwords): the copies' tables, rules and grants name them. They can't sign in, except the
# hub site's own role, which gets a new password known only to this run.
printf '%s\n' "$roles" >"$work/roles.txt"
python3 - "$work/roles.txt" "$hub_db" "$site_pw" >"$work/roles.sql" <<'PY'
import sys
q = lambda n: '"' + n.replace('"', '""') + '"'
site, pw = sys.argv[2], sys.argv[3]
for n in open(sys.argv[1]).read().split("\n"):
    if n:
        print("CREATE ROLE %s NOLOGIN;" % q(n))
print("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '%s') THEN CREATE ROLE %s; END IF; END $$;" % (site, q(site)))
print("ALTER ROLE %s LOGIN PASSWORD '%s';" % (q(site), pw))
PY
spare_sql -d postgres <"$work/roles.sql" >>"$log" 2>&1 || fail "could not make the roles in the spare Postgres"
for pair in "$hub_db:$hub_owner" "$ENGINE_DB:$engine_owner"; do
  db=${pair%%:*} owner=${pair#*:}
  printf 'CREATE DATABASE "%s" OWNER "%s";\n' "$db" "${owner//\"/\"\"}" | spare_sql -d postgres >>"$log" 2>&1 || fail "could not make a spare database"
  set +e
  docker exec -i "$R-pg" pg_restore -U postgres -d "$db" <"$work/$db.pgdump" >>"$log" 2>&1
  rc=$?
  set -e
  errors=$(grep -c 'pg_restore: error' "$log" || true)
  say "restored $([ "$db" = "$hub_db" ] && echo hub || echo engine) copy: exit $rc, restore errors so far $errors"
  rm -f "$work/$db.pgdump"
done
[ "$(tables_in spare_sql "$hub_db")" = "$live_hub_tables" ] || fail "the hub copy has a different number of tables"
[ "$(tables_in spare_sql "$ENGINE_DB")" = "$live_engine_tables" ] || fail "the engine copy has a different number of tables"
say "tables match: hub $live_hub_tables, engine $live_engine_tables"
[ "$(grep -c 'pg_restore: error' "$log" || true)" = 0 ] || fail "the copies restored with errors"

mark "engine: rename tenant hub to sticks-platforms on the copy"
printf '%s\n' "$pg_pw" >"$work/secrets/db_password"
chmod 755 "$work/secrets" && chmod 644 "$work/secrets/db_password" && chmod 777 "$work/out"
# The engine command's own refusal (its last stderr line, a fixed sentence such as "drain the engine first") is the
# one line it prints on failure (to stderr: stdout goes to counts); everything else stays in the server-side log.
org() {
  local err=$work/org.err rc=0
  docker run --rm --label "$LABEL=$R" --network "$R-net" --memory "$ENGINE_MEM" --cpus 1 \
    -e "STICKS_DATABASE_URL=postgresql://postgres@rehearsal-db:5432/$ENGINE_DB" -e STICKS_SECRETS_DIR=/secrets \
    -v "$work/secrets:/secrets:ro" -v "$work/out:/out" --entrypoint node "$engine_image" "$ORG_CLI" rename-tenant "$@" 2>"$err" || rc=$?
  cat "$err" >>"$log"
  [ "$rc" -eq 0 ] || say "engine said: $(reason "$err")" >&2
  return "$rc"
}
# Switch day drains the engine (POST /internal/drain) before the rename and resumes it after; the rename refuses an
# engine that is not drained. On the copy no engine runs, so the drain mark is set and cleared in the copy itself.
drain_copy() {
  printf "CREATE TABLE IF NOT EXISTS sticks_drain (id smallint PRIMARY KEY CHECK (id = 1), draining boolean NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());\nINSERT INTO sticks_drain (id, draining) VALUES (1, %s) ON CONFLICT (id) DO UPDATE SET draining = EXCLUDED.draining, updated_at = now();\n" "$1" |
    spare_sql -d "$ENGINE_DB" >>"$log" 2>&1
}
say "check (changes nothing):"
org hub sticks-platforms "sp.$BASE_DOMAIN" --check | counts || fail "the engine rename check failed"
drain_copy true || fail "could not mark the engine copy as drained"
say "rename:"
org hub sticks-platforms "sp.$BASE_DOMAIN" --backup /out/rename.json | counts || fail "the engine rename failed"
say "way back:"
org sticks-platforms hub "platform.$BASE_DOMAIN" --backup /out/back.json | counts || fail "the engine way back failed"
say "rename again (the switched state):"
org hub sticks-platforms "sp.$BASE_DOMAIN" --backup /out/rename2.json | counts || fail "the second engine rename failed"
drain_copy false || fail "could not clear the engine copy's drain mark"
rm -rf "$work/out" "$work/secrets"

mark "hub: move the copy into business mode"
mkdir -p "$work/root/sites/$site"
python3 - "$work/live_site_config.json" "$work/root/sites/$site/site_config.json" "$site_pw" <<'PY'
import json, os, sys
conf = json.load(open(sys.argv[1]))
conf.update(db_host="rehearsal-db", db_port=5432, db_password=sys.argv[3])
os.umask(0o077)
json.dump(conf, open(sys.argv[2], "w"), indent=1)
PY
rm -f "$work/live_site_config.json"
printf '{"db_type": "postgres"}\n' >"$work/root/sites/common_site_config.json"
: >"$work/root/sites/apps.txt"
mkdir -p "$work/root/logs" "$work/root/run"
(
  umask 077 && cat >"$work/hub.env" <<EOF
IGNITION_ROOT=/srv/pulsar
HOME=/srv/pulsar
IGNITION_SITE=$site
IGNITION_DB_HOST=rehearsal-db
IGNITION_DB_PORT=5432
IGNITION_DB_ROOT_USER=postgres
IGNITION_DB_ROOT_PASSWORD=$pg_pw
IGNITION_ADMIN_PASSWORD=$admin_pw
PULSAR_MULTI_TENANT=1
PULSAR_TENANT_BASE_DOMAIN=$BASE_DOMAIN
STICKS_LINK=0
HUB_COMPANY_NAME=Sticks Platforms
HUB_COMPANY_ABBR=SP
HUB_COMPANY_CURRENCY=ZAR
HUB_COMPANY_COUNTRY=South Africa
HUB_FINANCIAL_YEAR_BEGINS=03-01
EOF
)
chown -R 999:999 "$work/root"
hub() {
  local err=$work/hub.err rc=0
  docker run --rm --label "$LABEL=$R" --network "$R-net" --memory "$HUB_MEM" --cpus 1 --user 999:999 \
    --env-file "$work/hub.env" -v "$work/root:/srv/pulsar" --entrypoint python "$hub_image" "$@" 2>"$err" || rc=$?
  cat "$err" >>"$log"
  [ "$rc" -eq 0 ] || say "hub said: $(reason "$err")" >&2
  return "$rc"
}
say "dry run:"
hub -m pulsar.business_mode_move | counts || fail "the move's dry run failed"
say "move:"
hub -m pulsar.business_mode_move --apply | counts || fail "the move failed"
again=$(hub -m pulsar.business_mode_move --apply) || fail "the second move failed"
python3 -c 'import json,sys; sys.exit(0 if json.loads(sys.argv[1]).get("already") else 1)' "$again" ||
  fail "a second move changed something"
say "second move changed nothing"

mark "hub: business-mode migrate, Sticks Platforms, migrate again"
hub -m pulsar.ignition --root /srv/pulsar migrate "$site" --engine pulsar >>"$log" || fail "the business-mode migrate failed"
hub -m pulsar.engine_spaces platform --no-engine | counts || fail "making Sticks Platforms failed"
hub -m pulsar.ignition --root /srv/pulsar migrate "$site" --engine pulsar >>"$log" || fail "the second migrate failed"
say "business addresses: $(hub -m pulsar.engine_spaces hosts | grep -c . || true)"

mark "hub: start on the copy and ask it"
docker run -d --name "$R-hub" --label "$LABEL=$R" --network "$R-net" --memory "$HUB_MEM" --cpus 1 --user 999:999 \
  --env-file "$work/hub.env" -v "$work/root:/srv/pulsar" --entrypoint python "$hub_image" \
  -m pulsar.ignition --root /srv/pulsar serve --engine pulsar --host 127.0.0.1 --port 8000 >/dev/null
probe=$(
  cat <<'PY'
import json, os, sys, time, urllib.request, urllib.error
base = os.environ["BASE"]
def call(host, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, json.dumps(body).encode() if body else None,
                                 {"Host": host, "Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(req, timeout=30).status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0
for _ in range(60):
    if call("sp." + base, "/api/method/ping") == 200:
        break
    time.sleep(2)
sp = call("sp." + base, "/api/method/ping")
plat = call("platform." + base, "/api/method/ping")
none = call("no-business-here." + base, "/api/method/ping")
login = call("sp." + base, "/api/method/login", {"usr": "Administrator", "pwd": os.environ["IGNITION_ADMIN_PASSWORD"]})
print("sp.%s ping: HTTP %s" % (base, sp))
print("platform.%s ping: HTTP %s" % (base, plat))
print("unknown address ping: HTTP %s" % none)
print("Administrator sign-in at sp.%s: HTTP %s" % (base, login))
sys.exit(0 if sp == 200 and 400 <= none < 500 else 1)
PY
)
if ! docker exec -e "BASE=$BASE_DOMAIN" "$R-hub" python -c "$probe"; then
  docker logs "$R-hub" >"$work/serve.err" 2>&1 || true
  cat "$work/serve.err" >>"$log"
  say "hub said: $(reason "$work/serve.err")" >&2
  fail "the hub on the copy did not answer as expected"
fi
mark "done"
