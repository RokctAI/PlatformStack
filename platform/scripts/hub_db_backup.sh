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
# Back up every database in the hub Postgres before a deploy changes anything (Ray 2026-12-19 "Merge 664": back up and
# read the backup back first, as with the engine moves). Deploy step, run from platform/ by
# deploy_master_control_plane.sh once the hub Postgres is up and before any other step. Each database goes to
# /var/backups/rokct/hub-before-deploy-<time>/<database>.pgdump (root only) and must read back with pg_restore -l.
# If any backup can't be made or doesn't read back, the deploy stops here and nothing on the server has changed.
# The newest 3 sets are kept; older ones are removed.
set -euo pipefail

pg=${HUB_DB_CONTAINER:-platform-db-1}
backups=${HUB_DB_BACKUPS:-/var/backups/rokct}
keep=${HUB_DB_BACKUPS_KEEP:-3}

stop() {
  echo "::error title=Hub backup::$1; the deploy stops before changing anything" >&2
  exit 1
}

psql_hub() { docker exec -i "$pg" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres "$@"; }
dbs=$(psql_hub -d postgres -c "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1") ||
  stop "cannot list the databases in $pg"
[ -n "$dbs" ] || {
  echo "No databases in $pg yet: nothing to back up"
  exit 0
}
size=$(psql_hub -d postgres -c "SELECT sum(pg_database_size(datname)) FROM pg_database WHERE NOT datistemplate") ||
  stop "cannot measure the databases in $pg"
mkdir -p "$backups" && chmod 700 "$backups" || stop "cannot make $backups"
free=$(df -B1 --output=avail "$backups" | tail -1 | tr -d ' ')
[ "$free" -ge $((size * 3)) ] || stop "not enough free disk in $backups: need $((size * 3)) bytes, have $free"

set_dir="$backups/hub-before-deploy-$(date -u +%Y%m%dT%H%M%SZ)"
(umask 077 && mkdir -p "$set_dir")
count=0
while read -r db; do
  [ -n "$db" ] || continue
  dump="$set_dir/$db.pgdump"
  (umask 077 && docker exec "$pg" pg_dump -U postgres -Fc -d "$db" >"$dump") || stop "pg_dump of $db failed"
  [ -s "$dump" ] || stop "the backup of $db is empty"
  docker exec -i "$pg" pg_restore -l <"$dump" >/dev/null 2>&1 || stop "the backup of $db does not read back"
  count=$((count + 1))
done <<<"$dbs"
echo "Hub Postgres backed up before the deploy: $count databases in $set_dir, each read back"

find "$backups" -maxdepth 1 -type d -name 'hub-before-deploy-*' | sort -r | tail -n +"$((keep + 1))" |
  while read -r old; do rm -rf -- "$old"; done
