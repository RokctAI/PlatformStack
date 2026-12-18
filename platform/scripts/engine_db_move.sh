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
# One Postgres per server (Ray 2026-12-18): move the Sticks engine's database (sticks_shared) out of its own
# container (sticks-engine-postgres-1) into the hub's Postgres (platform-db-1). Deploy step, run from platform/ by
# deploy_master_control_plane.sh after the hub Postgres is up, before engine_switch.sh. DBPW is the hub Postgres
# password (DB_PASSWORD).
#
# Every deploy: once the move is done (marker file), keep sticks-engine.env pointing the engine at the hub Postgres
# with the current hub password, then stop.
#
# The move itself runs once, and only when the old engine Postgres is running:
#  1. Drain the engine (held work resumes later) and stop it, so nothing writes during the copy.
#  2. Back up sticks_shared to /var/backups/rokct on the host and count every table: rows and a checksum of the rows.
#  3. Create the engine's roles in the hub Postgres (the engine sets their passwords and grants itself at boot) and
#     restore the backup there.
#  4. Count again in the hub Postgres. Any difference stops the move: the copy is renamed sticks_shared_failed_<time>,
#     the engine starts again on its old database and the deploy fails, so the server ends where it began.
#  5. On a match: point the engine at the hub Postgres and stop the old Postgres. Its container and volume
#     (sticks-engine_sticks-engine-db) are kept, switched off, as the way back. Deleting them needs Ray's yes.
# engine_switch.sh then starts the engine on the hub Postgres and lets work in again.
#
# Way back (by hand, on the server, from platform/): stop the engine, put STICKS_DB_HOST=postgres and
# STICKS_DB_PASSWORD=<the STICKS_OLD_DB_PASSWORD value> back in sticks-engine.env, remove /etc/rokct/engine-db-moved,
# run `docker start sticks-engine-postgres-1`, then `docker compose -f docker-compose.sticks-engine.yml
# --env-file sticks-engine.env --profile old-db up -d`. Anything written after the move stays only in the hub
# Postgres copy.
set -euo pipefail

: "${DBPW:?set DBPW to the hub Postgres password}"
env_file=sticks-engine.env
marker=${ENGINE_DB_MOVE_MARKER:-/etc/rokct/engine-db-moved}
old=sticks-engine-postgres-1
old_volume=sticks-engine_sticks-engine-db
new=platform-db-1
new_host=platform-db
engine=rokct-sticks-engine
db=sticks_shared
backups=${ENGINE_DB_MOVE_BACKUPS:-/var/backups/rokct}
max="${ENGINE_DRAIN_MAX:-600}"

set_env() { # name value: replace or add one line of sticks-engine.env
  local tmp
  tmp=$(mktemp "$env_file.XXXXXX")
  grep -v "^$1=" "$env_file" >"$tmp" || true
  printf '%s=%s\n' "$1" "$2" >>"$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$env_file"
}

point_engine_at_hub_db() {
  set_env STICKS_DB_HOST "$new_host"
  set_env STICKS_DB_PASSWORD "$DBPW"
}

if [ -f "$marker" ]; then
  point_engine_at_hub_db
  echo "Engine database is in the hub Postgres (moved $(head -1 "$marker"))"
  exit 0
fi

if ! docker inspect "$old" >/dev/null 2>&1; then
  if docker volume inspect "$old_volume" >/dev/null 2>&1; then
    echo "::error title=Engine database::$old_volume exists but $old does not; not moving or starting the engine on an empty database" >&2
    exit 1
  fi
  # A new server: there is nothing to move, so the engine makes its database in the hub Postgres.
  mkdir -p "$(dirname "$marker")"
  printf '%s new server, nothing to move\n' "$(date -u +%FT%TZ)" >"$marker"
  point_engine_at_hub_db
  echo "No old engine database on this server: the engine uses the hub Postgres"
  exit 0
fi
if [ "$(docker inspect -f '{{.State.Running}}' "$old")" != true ]; then
  echo "::error title=Engine database::$old exists but is stopped and the move has not run; start it or finish the move by hand" >&2
  exit 1
fi

psql_old() { docker exec -i "$old" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"; }
psql_new() { docker exec -i "$new" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"; }

major() { "$1" -At -c "SELECT current_setting('server_version_num')::int / 10000"; }
old_major=$(major psql_old)
new_major=$(major psql_new)
if [ "$new_major" -lt "$old_major" ]; then
  echo "::error title=Engine database::hub Postgres $new_major is older than the engine's $old_major" >&2
  exit 1
fi
if [ "$(psql_new -At -c "SELECT count(*) FROM pg_database WHERE datname = '$db'")" != 0 ]; then
  echo "::error title=Engine database::$db already exists in the hub Postgres; check it by hand before moving" >&2
  exit 1
fi

# Rows and a checksum of every table, the same text on both servers (fixed settings, rows in checksum order).
count_tables() { # psql function, database -> "schema.table|rows|md5" lines, sorted
  "$1" -At -d "$2" <<'SQL' | sort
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

ts=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$backups"
chmod 700 "$backups"
size=$(psql_old -At -d postgres -c "SELECT pg_database_size('$db')")
free=$(df -B1 --output=avail "$backups" | tail -1 | tr -d ' ')
if [ "$free" -lt $((size * 3)) ]; then
  echo "::error title=Engine database move::not enough free disk for the backup: need $((size * 3)) bytes, have $free" >&2
  exit 1
fi
dump="$backups/engine-db-move-$ts.pgdump"
stopped=no
restored=no

engine_call() { # method path -> prints the body; never fails
  docker exec "$engine" sh -c 'curl -fsS -m 10 -X "$1" -H "Authorization: Bearer $(cat /data/secrets/engine_secret)" \
    "http://127.0.0.1:${PORT:-3100}$2"' _ "$1" "$2" 2>/dev/null || true
}

undo() { # any failure after the engine stopped: keep the copy aside, start the engine on its old database
  local status=$?
  trap - EXIT
  [ "$status" = 0 ] && return 0
  echo "::error title=Engine database move::failed (exit $status); putting the engine back on its old database" >&2
  if [ "$restored" = yes ]; then
    printf 'ALTER DATABASE "%s" RENAME TO "%s_failed_%s";\n' "$db" "$db" "$ts" | psql_new -d postgres || true
    echo "The copy in the hub Postgres was renamed ${db}_failed_$ts (kept for checking)" >&2
  fi
  if [ "$stopped" = yes ]; then
    docker start "$engine" >/dev/null || true
    for _ in $(seq 60); do
      [ "$(docker inspect -f '{{.State.Health.Status}}' "$engine" 2>/dev/null)" = healthy ] && break
      sleep 3
    done
    engine_call POST /internal/resume >/dev/null
  fi
  exit "$status"
}
trap undo EXIT

if docker inspect "$engine" >/dev/null 2>&1 && [ "$(docker inspect -f '{{.State.Running}}' "$engine")" = true ]; then
  if [ -n "$(engine_call POST /internal/drain)" ]; then
    echo "Engine draining before the database move; waiting up to ${max}s"
    end=$((SECONDS + max))
    until engine_call GET /internal/idle | grep -q '"idle": *true'; do
      if [ $SECONDS -ge $end ]; then
        echo "::warning title=Engine drain::still busy after ${max}s; moving anyway (held work resumes after the move)"
        break
      fi
      sleep 5
    done
  fi
  docker stop -t 30 "$engine" >/dev/null
  stopped=yes
fi

echo "Backing up $db to $dump"
docker exec "$old" pg_dump -U postgres -Fc -d "$db" >"$dump"
chmod 600 "$dump"
[ -s "$dump" ] || {
  echo "::error title=Engine database move::the backup is empty" >&2
  exit 1
}
docker exec -i "$old" pg_restore -l >/dev/null <"$dump"
count_tables psql_old "$db" >"$dump.counts"
tables=$(wc -l <"$dump.counts")
rows=$(awk -F'|' '{s += $2} END {print s + 0}' "$dump.counts")
echo "Backed up $tables tables, $rows rows"

# Roles live outside a database dump. Create every role of the old server that the hub Postgres lacks, without a
# login or a password: the engine sets the runtime login's password and grants on its first start there.
psql_old -At -d postgres -c "SELECT rolname FROM pg_roles WHERE rolname <> 'postgres' AND rolname NOT LIKE 'pg\_%' ORDER BY 1" |
  while read -r role; do
    [ -n "$role" ] || continue
    printf 'SELECT format(%s, %s) WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s)\n\\gexec\n' \
      "'CREATE ROLE %I NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION'" \
      "'$role'" "'$role'" | psql_new -d postgres
  done

psql_old -At -d postgres <<'SQL' | psql_new -d postgres
SELECT format('GRANT %I TO %I;', r.rolname, m.rolname)
FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid JOIN pg_roles m ON m.oid = a.member
WHERE r.rolname NOT LIKE 'pg\_%' AND m.rolname <> 'postgres' AND m.rolname NOT LIKE 'pg\_%'
ORDER BY 1;
SQL

printf 'CREATE DATABASE %s;\n' "$db" | psql_new -d postgres
restored=yes
# Settings made with ALTER DATABASE (or ALTER ROLE ... IN DATABASE) are not in the dump either.
psql_old -At -d postgres <<SQL | psql_new -d postgres
SELECT CASE WHEN s.setrole = 0 THEN format('ALTER DATABASE %I SET %s = %L;', d.datname, split_part(c, '=', 1), substr(c, strpos(c, '=') + 1))
            ELSE format('ALTER ROLE %I IN DATABASE %I SET %s = %L;', r.rolname, d.datname, split_part(c, '=', 1), substr(c, strpos(c, '=') + 1)) END
FROM pg_db_role_setting s JOIN pg_database d ON d.oid = s.setdatabase LEFT JOIN pg_roles r ON r.oid = s.setrole,
     unnest(s.setconfig) c
WHERE d.datname = '$db'
ORDER BY 1;
SQL
echo "Restoring $db into the hub Postgres"
docker exec -i "$new" pg_restore -U postgres -d "$db" --exit-on-error <"$dump"

count_tables psql_new "$db" >"$dump.counts.new"
if ! diff -u "$dump.counts" "$dump.counts.new"; then
  echo "::error title=Engine database move::the copy differs from the original (lines above); nothing switched" >&2
  exit 1
fi
echo "Copy matches the original: $tables tables, $rows rows, every checksum equal"

old_password=$(grep -m1 '^STICKS_DB_PASSWORD=' "$env_file" | cut -d= -f2- || true)
[ -n "$old_password" ] && set_env STICKS_OLD_DB_PASSWORD "$old_password"
point_engine_at_hub_db
mkdir -p "$(dirname "$marker")"
printf '%s backup %s, %s tables, %s rows\n' "$ts" "$dump" "$tables" "$rows" >"$marker"
docker stop "$old" >/dev/null
echo "Old engine Postgres stopped and kept ($old, volume $old_volume); the engine starts on the hub Postgres next"
trap - EXIT
