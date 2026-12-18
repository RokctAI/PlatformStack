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
# One Postgres per server (Ray 2026-12-18). The old stand-alone Rakazo install (compose project "rakazo": api, web,
# worker, supervisor and its own postgres) is from before the shared Sticks engine. The Sticks app no longer reaches
# it (rakazo-api only listened on 127.0.0.1 and logged nothing for 72 hours on 18 Dec), and Rakazo's web app is not
# used (Ray: "we agreed no rakazo web app since we dont use it"). Its database still holds the first Sticks and chats,
# so they are kept in the hub Postgres as a separate database, rakazo_archive, never mixed into today's engine data.
# Deploy step, run from platform/ by deploy_master_control_plane.sh once the hub Postgres is up.
#
# Runs once (marker file), and only while the old Rakazo Postgres is running:
#  1. Stop the old Rakazo app containers, so nothing writes during the copy.
#  2. Back up its database to /var/backups/rokct on the host and count every table: rows and a checksum of the rows.
#  3. Restore the backup into the hub Postgres as rakazo_archive (owned by postgres: the old login is not copied).
#  4. Count again. Any difference: the copy is renamed rakazo_archive_failed_<time>, the old Rakazo containers start
#     again and the deploy carries on with a warning, so the server ends where it began.
#  5. On a match: stop the old Rakazo Postgres too and turn off restart for all five, so they stay off after a reboot.
#     Every container and the data volume are kept, switched off, as the way back. Removing them needs Ray's yes.
# Problems before anything changed (no space, the archive already there) only warn: this step never blocks a deploy.
#
# Way back (by hand, on the server): remove /etc/rokct/rakazo-archived, then `docker start` the five rakazo
# containers (docker ps -a --filter label=com.docker.compose.project=rakazo).
set -euo pipefail

project=${RAKAZO_PROJECT:-rakazo}
marker=${RAKAZO_ARCHIVE_MARKER:-/etc/rokct/rakazo-archived}
new=platform-db-1
db=rakazo_archive
backups=${RAKAZO_ARCHIVE_BACKUPS:-/var/backups/rokct}

warn() {
  echo "::warning title=Old Rakazo archive::$*" >&2
  exit 0
}

if [ -f "$marker" ]; then
  echo "Old Rakazo data is in the hub Postgres as $db ($(head -1 "$marker"))"
  exit 0
fi

by_label() { docker ps -aq --filter "label=com.docker.compose.project=$project" "$@"; }
old=$(by_label --filter "label=com.docker.compose.service=postgres" | head -1)
if [ -z "$old" ]; then
  echo "No old Rakazo install on this server: nothing to archive"
  exit 0
fi
if [ "$(docker inspect -f '{{.State.Running}}' "$old")" != true ]; then
  warn "the old Rakazo Postgres is stopped and nothing was archived yet; start it to archive, or check by hand"
fi
apps=$(by_label | grep -v "$old" || true)

psql_old() { docker exec -i "$old" sh -c 'exec psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$@"' _ "$@"; }
psql_new() { docker exec -i "$new" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"; }
old_db=$(docker exec "$old" sh -c 'printf %s "${POSTGRES_DB:-$POSTGRES_USER}"')
[ -n "$old_db" ] || warn "could not read the old Rakazo database name"

major() { "$1" -At -d "$2" -c "SELECT current_setting('server_version_num')::int / 10000"; }
[ "$(major psql_new postgres)" -ge "$(major psql_old "$old_db")" ] || warn "the hub Postgres is older than the old Rakazo one"
if [ "$(psql_new -At -d postgres -c "SELECT count(*) FROM pg_database WHERE datname = '$db'")" != 0 ]; then
  warn "$db already exists in the hub Postgres but no marker says the archive finished; check it by hand"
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
size=$(psql_old -At -d "$old_db" -c "SELECT pg_database_size(current_database())")
free=$(df -B1 --output=avail "$backups" | tail -1 | tr -d ' ')
[ "$free" -ge $((size * 3)) ] || warn "not enough free disk for the backup: need $((size * 3)) bytes, have $free"
dump="$backups/old-rakazo-archive-$ts.pgdump"
stopped=no
restored=no

undo() { # any failure after the old app stopped: keep the copy aside, start the old Rakazo again, carry on
  local status=$?
  trap - EXIT
  [ "$status" = 0 ] && return 0
  echo "::warning title=Old Rakazo archive::failed (exit $status); the old Rakazo install is left as it was" >&2
  if [ "$restored" = yes ]; then
    printf 'ALTER DATABASE "%s" RENAME TO "%s_failed_%s";\n' "$db" "$db" "$ts" | psql_new -d postgres || true
    echo "The copy in the hub Postgres was renamed ${db}_failed_$ts (kept for checking)" >&2
  fi
  if [ "$stopped" = yes ] && [ -n "$apps" ]; then
    printf '%s\n' "$apps" | xargs docker start >/dev/null || true
  fi
  exit 0
}
trap undo EXIT

if [ -n "$apps" ]; then
  echo "Stopping the old Rakazo app containers before the copy"
  printf '%s\n' "$apps" | xargs docker stop -t 30 >/dev/null
  stopped=yes
fi

echo "Backing up the old Rakazo database to $dump"
docker exec "$old" sh -c 'exec pg_dump -U "$POSTGRES_USER" -Fc -d "$1"' _ "$old_db" >"$dump"
chmod 600 "$dump"
[ -s "$dump" ] || {
  echo "the backup is empty" >&2
  exit 1
}
docker exec -i "$old" pg_restore -l >/dev/null <"$dump"
count_tables psql_old "$old_db" >"$dump.counts"
tables=$(wc -l <"$dump.counts")
rows=$(awk -F'|' '{s += $2} END {print s + 0}' "$dump.counts")
echo "Backed up $tables tables, $rows rows"

printf 'CREATE DATABASE %s;\n' "$db" | psql_new -d postgres
restored=yes
echo "Restoring it into the hub Postgres as $db"
docker exec -i "$new" pg_restore -U postgres -d "$db" --no-owner --no-acl --exit-on-error <"$dump"

count_tables psql_new "$db" >"$dump.counts.new"
if ! diff -u "$dump.counts" "$dump.counts.new"; then
  echo "the copy differs from the original (lines above)" >&2
  exit 1
fi
echo "Copy matches the original: $tables tables, $rows rows, every checksum equal"

mkdir -p "$(dirname "$marker")"
printf '%s backup %s, %s tables, %s rows\n' "$ts" "$dump" "$tables" "$rows" >"$marker"
by_label | xargs docker update --restart=no >/dev/null
docker stop "$old" >/dev/null
trap - EXIT
echo "Old Rakazo install stopped and kept (all five containers and their data volume); its data is in $db"
