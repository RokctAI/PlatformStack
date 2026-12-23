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
# that must change nothing), the business-mode migrate, Sticks Platforms with its admin, a second migrate, a platform
# administrator, and the hub started on the copy the way the live one starts (web, job worker and scheduler), asked at
# sp.usesticks.com, platform.usesticks.com and an address no business has, by a stand-in for the engine, and with a
# whole two-factor sign-in at the platform address; a made-up business, to see that it and Sticks Platforms open their own
# pages and not each other's. The switch itself (one_site_switch.sh) runs these same steps on the
# live server; what both use is in one_site_lib.sh.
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
PRACTICE_ADMIN=practice-admin@example.com # a made-up platform administrator, on the copy only
PRACTICE_OWNER=practice-owner@example.com # a made-up business's owner, on the copy only
# Memory caps of the throwaway containers; the spare Postgres and one other run at a time.
PG_MEM=768m HUB_MEM=1792m ENGINE_MEM=512m
NEED_MEM_MB=${REHEARSAL_NEED_MEM_MB:-3072} # 768 + 1792 (the live hub's own cap) + 512 MB margin for the live services

say() { echo "rehearsal: $*"; }
fail() {
  echo "::error title=One-site practice run::$1" >&2
  exit 1
}

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=platform/scripts/one_site_lib.sh
. "$HERE/one_site_lib.sh"

# Removes everything a practice run makes: containers, the spare Postgres volume, the network and the work folders.
sweep() {
  sweep_label
  find "$WORK_BASE" -maxdepth 1 -type d -name 'rokct-rehearsal-*' -exec rm -rf -- {} + 2>/dev/null || true
}

exec 9>"${REHEARSAL_LOCK:-/run/rokct-rehearsal.lock}"
flock -n 9 || fail "another practice run is running"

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
exec 5>&1 6>&2
finish() {
  code=$?
  exec 1>&5 2>&6 # stopped inside a step whose output goes to the detailed log, the result would land there too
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
hub_size=$(size_of "$hub_db")
engine_size=$(size_of "$ENGINE_DB")
data=$((hub_size + engine_size))
# Dumps (at most the data's size) beside the restored copies (the data's size again) and their write-ahead log:
# three times the data, plus 1 GiB.
need=$((data * 3 + 1073741824))
need_disk "$need" "$work" "$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"
avail=$(awk '/^MemAvailable:/ {print int($2 / 1024)}' "$MEMINFO")
say "databases: hub $((hub_size / 1048576)) MB, engine $((engine_size / 1048576)) MB; memory available ${avail} MB, needed ${NEED_MEM_MB} MB"
[ "${avail:-0}" -ge "$NEED_MEM_MB" ] || fail "not enough free memory: need ${NEED_MEM_MB} MB, have ${avail} MB"

mark "copy the two databases (pg_dump, read only)"
for db in "$hub_db" "$ENGINE_DB"; do
  (umask 077 && docker exec "$LIVE_PG" pg_dump -U postgres -Fc -d "$db" >"$work/$db.pgdump") || fail "pg_dump of a database failed"
  [ -s "$work/$db.pgdump" ] || fail "a copy came out empty"
done
say "copies: hub $(($(stat -c %s "$work/$hub_db.pgdump") / 1048576)) MB, engine $(($(stat -c %s "$work/$ENGINE_DB.pgdump") / 1048576)) MB"
hub_owner=$(owner_of "$hub_db")
engine_owner=$(owner_of "$ENGINE_DB")
live_hub_tables=$(tables_in live_sql "$hub_db")
live_engine_tables=$(tables_in live_sql "$ENGINE_DB")
owner_accounts_live=$(owner_accounts live_sql)

mark "start the spare Postgres (internal network, ${PG_MEM})"
pg_pw=$(rand)
site_pw=$(rand)
admin_pw=$(rand)
listener_key=$(rand) # stands in for the engine's secret, on the copy only
start_spare_postgres "$pg_pw"

mark "restore the copies into the spare Postgres"
copy_roles "$hub_db" "$site_pw"
restore_into_spare "$hub_db" "$work/$hub_db.pgdump" "$hub_owner" hub
restore_into_spare "$ENGINE_DB" "$work/$ENGINE_DB.pgdump" "$engine_owner" engine
rm -f "$work/$hub_db.pgdump" "$work/$ENGINE_DB.pgdump"
[ "$(tables_in spare_sql "$hub_db")" = "$live_hub_tables" ] || fail "the hub copy has a different number of tables"
[ "$(tables_in spare_sql "$ENGINE_DB")" = "$live_engine_tables" ] || fail "the engine copy has a different number of tables"
say "tables match: hub $live_hub_tables, engine $live_engine_tables"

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
(umask 077 && printf '%s\n' "$listener_key" >"$work/root/run/practice-listener-key")
(
  umask 077 && cat >"$work/hub.env" <<EOF
IGNITION_ROOT=/srv/pulsar
HOME=/srv/pulsar
IGNITION_DB_HOST=rehearsal-db
IGNITION_DB_PORT=5432
IGNITION_DB_ROOT_USER=postgres
IGNITION_DB_ROOT_PASSWORD=$pg_pw
IGNITION_ADMIN_PASSWORD=$admin_pw
IGNITION_ADMIN_EMAIL=$PRACTICE_ADMIN
PULSAR_ROLE=hub
PULSAR_SITE=$site
PULSAR_MULTI_TENANT=1
PULSAR_TENANT_BASE_DOMAIN=$BASE_DOMAIN
STICKS_LINK=0
STICKS_PULSAR_LISTEN=127.0.0.1:8001
STICKS_ENGINE_SECRET_FILE=/srv/pulsar/run/practice-listener-key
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
    --env-file "$work/hub.env" -e "IGNITION_SITE=$site" -v "$work/root:/srv/pulsar" --entrypoint python "$hub_image" "$@" 2>"$err" || rc=$?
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
say "platform administrator:"
hub -m pulsar.engine_spaces platform-admin | counts || fail "making the platform administrator failed"
# A made-up business with its owner, on the copy only: the hub on the copy is asked below whether it stays apart.
make_business=$(
  cat <<'PY'
import os
from pulsar import engine_spaces, http_api
reg, conf = engine_spaces._open_store()
engine_spaces.create_business(engine_spaces._store_of(reg), "practice", "Practice Business", os.environ["OWNER"], abbr="practice", sdks="*",
                              conf=conf, register=False, reg=reg, currency="ZAR", country="South Africa",
                              password_hash=http_api.hash_password(os.environ["IGNITION_ADMIN_PASSWORD"]))
PY
)
printf 'OWNER=%s\n' "$PRACTICE_OWNER" >>"$work/hub.env"
hub -c "$make_business" >>"$log" || fail "a new business could not be made"
say "business addresses: $(hub -m pulsar.engine_spaces hosts | grep -c . || true)"

mark "hub: start on the copy and ask it"
# As the live hub starts: the image's own entrypoint, web, job worker and scheduler in one container, no IGNITION_SITE.
docker run -d --name "$R-hub" --label "$LABEL=$R" --network "$R-net" --memory "$HUB_MEM" --cpus 1 \
  --env-file "$work/hub.env" -v "$work/root:/srv/pulsar" "$hub_image" all >/dev/null
hub_failed() {
  docker logs "$R-hub" >"$work/serve.err" 2>&1 || true
  cat "$work/serve.err" >>"$log"
  say "hub said: $(reason "$work/serve.err")" >&2
  fail "$1"
}
docker exec -e "BASE=$BASE_DOMAIN" "$R-hub" python -c "$HUB_PROBE" || hub_failed "the hub on the copy did not answer as expected"
up=no
for _ in $(seq 1 60); do
  if docker exec "$R-hub" python -c "$HUB_PROCESSES"; then up=yes && break; fi
  sleep 1
done
[ "$up" = yes ] || hub_failed "the job worker or the scheduler did not start on the copy"
wait_healthy "$R-hub" 150 || hub_failed "Docker does not call the hub on the copy healthy"
docker exec -e "BASE=$BASE_DOMAIN" "$R-hub" python -c "$LISTENER_PROBE" || hub_failed "the hub on the copy refuses the engine's calls"
# Only on the copy: the whole sign-in of the hub's own administrator, with a two-factor code, and who the engine takes
# them for in Sticks Platforms. They must stay the person they are today (Administrator, the owner: queue item 379), or
# their Sticks and chats would belong to somebody else.
sign_in=$(
  cat <<'PY'
import base64, json, os, time, urllib.error, urllib.request
from urllib.parse import parse_qs, urlsplit
from pulsar.totp import totp_at
def call(path, body, token=None, host="platform.", space=None):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, json.dumps(body).encode(),
                                 dict({"Host": host + os.environ["BASE"], "Content-Type": "application/json"},
                                      **({"Authorization": "Bearer " + token} if token else {}),
                                      **({"X-Pulsar-Space": space} if space else {})))
    out = json.loads(urllib.request.urlopen(req, timeout=30).read())
    return out.get("data") or out.get("message") or out
def status(*args, **kw):
    try:
        call(*args, **kw)
        return 200
    except urllib.error.HTTPError as e:
        return e.code
login = lambda body, **kw: call("/api/method/login", body, **kw)
first = login({"usr": os.environ["IGNITION_ADMIN_EMAIL"], "pwd": os.environ["IGNITION_ADMIN_PASSWORD"]})
assert first.get("two_factor_required") and not first.get("token"), "no code was asked for"
secret = parse_qs(urlsplit(first["otp_setup_uri"]).query)["secret"][0]
session = login({"tmp_id": first["tmp_id"], "otp": totp_at(secret, time.time())}).get("token")
assert session, "no session after the code"
print("platform administrator's sign-in with a two-factor code: OK")
signed = call("/api/v1/method/rokct.platform.api", {"cmd": "api.sticks.engine_token", "payload": {"space": os.environ["HOME_BUSINESS"]}}, session)["token"]
who = json.loads(base64.urlsafe_b64decode(signed + "=" * (-len(signed) % 4)))["body"]
assert (who["user"], who["role"]) == ("Administrator", "Sticks Owner"), "they are another person in the engine"
print("in the engine they stay the owner they are today: OK")
gateway = "/api/v1/method/rokct.platform.api"
pages = ("tenant.api.get_goals_board", "api.projects.list_projects")  # Goals and Projects, as the Sticks app opens them
got = [status(gateway, {"cmd": p, "payload": {}}, session, space=os.environ["HOME_BUSINESS"]) for p in pages]
assert got == [200, 200], "they can't open their own goals and projects: HTTP %s" % got
theirs = login({"usr": os.environ["OWNER"], "pwd": os.environ["IGNITION_ADMIN_PASSWORD"]}, host="practice.").get("token")
assert theirs, "a new business's owner can't sign in"
got = [status(gateway, {"cmd": p, "payload": {}}, theirs, host="practice.") for p in pages]
assert got == [200, 200], "a new business's owner can't open their goals and projects: HTTP %s" % got
print("the owner's pages open, for them and for a new business's owner: OK")
got = [status(gateway, {"cmd": pages[1], "payload": {}}, theirs, host=h, space=s)
       for h, s in (("sp.", None), ("platform.", None), ("platform.", os.environ["HOME_BUSINESS"]))]
got.append(status(gateway, {"cmd": pages[1], "payload": {}}, session, space="practice"))
assert all(400 < c < 500 for c in got), "a business is open to somebody else: HTTP %s" % got
print("Sticks Platforms and a new business stay shut to each other: OK")
PY
)
docker exec -e "BASE=$BASE_DOMAIN" -e "HOME_BUSINESS=$HOME_BUSINESS" "$R-hub" python -c "$sign_in" 2>"$work/sign_in.err" || {
  cat "$work/sign_in.err" >>"$log"
  say "what went wrong: $(grep '^AssertionError: ' "$work/sign_in.err" | tail -1 | cut -c17-)" # the fixed text of the check itself
  hub_failed "the people on the copy could not sign in and open their pages as they should"
}
[ "$(owner_accounts spare_sql)" = "$owner_accounts_live" ] || fail "the engine copy does not hold the owner's account under the same name"
say "the owner's account in the engine copy is the one they have today"
mark "done"
