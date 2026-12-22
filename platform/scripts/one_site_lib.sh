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
# Shared by the one-site practice run (one_site_rehearsal.sh) and the switch itself (one_site_switch.sh), so the switch
# runs the steps that were practised. Sourced, never run. The caller sets: LIVE_PG, LABEL, R (the name of this run), work
# (its folder), log (the detailed log, kept on the server), PG_MEM, ENGINE_DB, and defines say and fail.
# This repo is public and so are its run logs: what is printed here is counts, sizes, timings, HTTP codes and fixed text.

ORG_CLI=/opt/sticks/build/up/apps/sticks-engine/dist/sticks-org.mjs # the engine's own command (sticks-server)
HOME_BUSINESS=sticks-platforms                                      # core platform_workspaces.DEFAULT_HOME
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
owner_of() { live_sql -d postgres -c "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '$1'"; }
tables_in() { "$1" -d "$2" -c "SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"; }
# Every table with its number of rows, one "schema.table|n" line each: $1 = live_sql or spare_sql, $2 = the database.
rows_in() {
  "$1" -d "$2" -c "SELECT table_schema || '.' || table_name, (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_type = 'BASE TABLE' AND table_schema NOT IN ('pg_catalog', 'information_schema') ORDER BY 1"
}
# How many engine accounts are the platform owner's (1 once they have used Sticks), under whichever name the platform
# has now: the name's first part is kept in a rename, so the same account is found before and after. $1 = as in rows_in.
owner_accounts() {
  "$1" -d "$ENGINE_DB" -c "SELECT count(*) FROM \"user\" u JOIN sticks_tenants t ON t.platform WHERE u.id = CASE WHEN t.legacy THEN '' ELSE coalesce(t.user_prefix, t.tenant) || '/' END || 'Administrator'"
}
size_of() { live_sql -d postgres -c "SELECT pg_database_size('$1')"; }
# Stops unless the folders given after $1 have $1 bytes free.
need_disk() {
  local need=$1 d free
  shift
  for d in "$@"; do
    free=$(df -B1 --output=avail "$d" | tail -1 | tr -d ' ')
    say "free disk at $d: $((free / 1048576)) MB, needed $((need / 1048576)) MB"
    [ "$free" -ge "$need" ] || fail "not enough free disk at $d: need $((need / 1048576)) MB, have $((free / 1048576)) MB"
  done
}

# A spare Postgres on its own network with no way out ($R-pg on $R-net, reached as rehearsal-db), $1 = its password.
start_spare_postgres() {
  (umask 077 && printf 'POSTGRES_USER=postgres\nPOSTGRES_PASSWORD=%s\n' "$1" >"$work/pg.env")
  docker network create --internal --label "$LABEL=$R" "$R-net" >/dev/null
  docker volume create --label "$LABEL=$R" "$R-pg" >/dev/null
  docker run -d --name "$R-pg" --label "$LABEL=$R" --network "$R-net" --network-alias rehearsal-db \
    --memory "$PG_MEM" --cpus 1 --env-file "$work/pg.env" -v "$R-pg:/var/lib/postgresql/data" "$pg_image" >/dev/null
  local _
  for _ in $(seq 1 120); do
    # over TCP: the image's first start answers on its socket before it restarts for real
    docker exec "$R-pg" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && return 0
    sleep 1
  done
  fail "the spare Postgres did not start"
}
# The live role names (no passwords) in the spare Postgres: the copies' tables, rules and grants name them. They can't
# sign in, except the hub site's own role $1, which gets the password $2, known only to this run.
copy_roles() {
  live_sql -d postgres -c "SELECT rolname FROM pg_roles WHERE rolname <> 'postgres' AND rolname NOT LIKE 'pg\_%' ORDER BY 1" >"$work/roles.txt"
  python3 - "$work/roles.txt" "$1" "$2" >"$work/roles.sql" <<'PY'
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
}
# Restores dump $2 into the spare Postgres as database $1 with owner $3; stops on any restore error. $4 = its name in print.
restore_into_spare() {
  local db=$1 owner=$3 rc=0 errors
  printf 'CREATE DATABASE "%s" OWNER "%s";\n' "$db" "${owner//\"/\"\"}" | spare_sql -d postgres >>"$log" 2>&1 || fail "could not make a spare database"
  docker exec -i "$R-pg" pg_restore -U postgres -d "$db" <"$2" >"$work/restore.err" 2>&1 || rc=$?
  cat "$work/restore.err" >>"$log"
  errors=$(grep -c 'pg_restore: error' "$work/restore.err" || true)
  say "restored $4 copy: exit $rc, restore errors $errors"
  [ "$rc" = 0 ] && [ "$errors" = 0 ] || fail "the $4 copy restored with errors"
}
# Waits up to $2 seconds until Docker calls container $1 healthy (rokct-heal and the next deploy go by that).
wait_healthy() {
  local end=$((SECONDS + $2))
  while [ $SECONDS -lt $end ]; do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$1" 2>/dev/null)" = healthy ] && return 0
    sleep 1
  done
  return 1
}
# Takes away everything that carries the label: containers, volumes, networks.
sweep_label() {
  local ids
  ids=$(docker ps -aq --filter "label=$LABEL" 2>/dev/null || true)
  [ -z "$ids" ] || docker rm -f $ids >/dev/null 2>&1 || true
  ids=$(docker volume ls -q --filter "label=$LABEL" 2>/dev/null || true)
  [ -z "$ids" ] || docker volume rm -f $ids >/dev/null 2>&1 || true
  ids=$(docker network ls -q --filter "label=$LABEL" 2>/dev/null || true)
  [ -z "$ids" ] || docker network rm $ids >/dev/null 2>&1 || true
}
leftovers() {
  {
    docker ps -aq --filter "label=$LABEL"
    docker volume ls -q --filter "label=$LABEL"
    docker network ls -q --filter "label=$LABEL"
  } 2>/dev/null | grep -c . || true
}

# Run inside a hub in business mode (BASE = the base domain): waits up to WAIT seconds for it to answer, then asks the
# addresses and prints one line each. Exits 1 unless Sticks Platforms and the platform address answer, an address no
# business has is refused, the platform address names Sticks Platforms' own, and it still lists the plans and takes
# PayFast's notices, as usesticks.com and PayFast ask there. It never signs in as the platform administrator: the
# two-factor setup belongs to the person.
HUB_PROBE=$(
  cat <<'PY'
import json, os, sys, time, urllib.request, urllib.error
base = os.environ["BASE"]
def call(host, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, None if body is None else json.dumps(body).encode(),
                                 {"Host": host, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""
ping = "/api/method/ping"
end = time.time() + float(os.environ.get("WAIT", "120"))
while time.time() < end and call("sp." + base, ping)[0] != 200:
    time.sleep(1)
sp, plat, none = (call(h + "." + base, ping)[0] for h in ("sp", "platform", "no-business-here"))
status, text = call("platform." + base, "/api/method/api.platform.hub")
try:
    out = json.loads(text)
    out = out.get("message") or out.get("data") or out
    named = out.get("site") == "https://sp." + base
except (ValueError, AttributeError):
    named = False
# What usesticks.com and PayFast ask for without a sign-in, at the platform address as before the switch (queue item 259).
status, text = call("platform." + base, "/api/v1/method/rokct.platform.api", {"cmd": "control:get_subscription_plans", "payload": {}})
try:
    out = json.loads(text)
    out = out.get("message") or out.get("data") or []
    plans = len(out) if isinstance(out, list) else 0
except (ValueError, AttributeError):
    plans = 0
notice = call("platform." + base, "/api/method/control:payfast_itn", {})[0]  # not signed, so the hub only logs it
stranger = call("platform." + base, "/api/method/login", {"usr": "nobody-here@example.com", "pwd": "wrong"})[0]
print("sp.%s ping: HTTP %s" % (base, sp))
print("platform.%s ping: HTTP %s" % (base, plat))
print("unknown address ping: HTTP %s" % none)
print("platform address names Sticks Platforms' address: %s" % ("yes" if named else "no (HTTP %s)" % status))
print("plans listed at the platform address: %s" % (plans or "none (HTTP %s)" % status))
print("a PayFast notice at the platform address: HTTP %s" % notice)
print("a stranger's sign-in at the platform address: HTTP %s" % stranger)
sys.exit(0 if sp == 200 and plat == 200 and 400 <= none < 500 and named and plans and notice == 200 and stranger == 401 else 1)
PY
)
# Run inside the hub container: calls its engine listener (port 8001) as the engine does, for Sticks Platforms' address.
# Exits 1 when the hub answers that it knows no such site: every Stick's call into the business would be refused.
LISTENER_PROBE=$(
  cat <<'PY'
import json, os, sys, urllib.request, urllib.error
key = open(os.environ.get("STICKS_ENGINE_SECRET_FILE") or "/sticks-engine/secrets/engine_secret").read().strip()
req = urllib.request.Request("http://127.0.0.1:8001/storage/quota", b"{}", {"Content-Type": "application/json",
                             "Authorization": "Bearer " + key, "X-Sticks-Site": "sp." + os.environ["BASE"]})
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        status, text = r.status, r.read()
except urllib.error.HTTPError as e:
    status, text = e.code, e.read()
print("an engine call for sp.%s: HTTP %s" % (os.environ["BASE"], status))
sys.exit(0 if status == 200 else 1)
PY
)
# Run inside the hub container: exits 0 once web, job worker and scheduler all run in it (entrypoint `all`).
HUB_PROCESSES=$(
  cat <<'PY'
import glob, sys
seen = set()
for p in glob.glob("/proc/[0-9]*/cmdline"):
    try:
        args = open(p, "rb").read().split(b"\0")
    except OSError:
        continue
    if b"pulsar.ignition" in args:
        seen |= {a for a in (b"serve", b"worker", b"scheduler") if a in args}
sys.exit(0 if len(seen) == 3 else 1)
PY
)
