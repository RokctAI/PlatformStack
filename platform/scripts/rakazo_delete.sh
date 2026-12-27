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
# Deletes the old stand-alone Rakazo install for good (Ray 2026-12-27: "Yes, delete them", asked about its five switched-off
# containers "with their old chats"). Run from platform/ by deploy_master_control_plane.sh once the new hub is up. It takes:
#   - the containers of compose project "rakazo", all stopped since scripts/rakazo_archive.sh,
#   - the volumes that belong to that project and that no other container uses,
#   - the database rakazo_archive in the hub Postgres (the first Sticks and chats).
# Everything is looked at first, and nothing is changed when one thing is off: a container that runs or has another name,
# no whole nightly copy lately, or a hub Postgres that doesn't answer. No other old container, database or backup file is
# touched: those wait for "clear-old" (scripts/fresh_start.sh), and the clean start's way back needs nothing of this.
# Its marker (rakazo_archive.sh made it) goes last, so a run that was cut off is finished by the next deploy, and once it
# is through later deploys do nothing. It never blocks a deploy.
set -uo pipefail

project=rakazo
db=rakazo_archive
marker=${RAKAZO_ARCHIVE_MARKER:-/etc/rokct/rakazo-archived}
hub_pg=platform-db-1
state=${ROKCT_BACKUP_STATE:-/var/lib/rokct-backup}
copy_age=93600 # 26 hours, as platform/backup/look.sh: one night and the time a copy takes

stays() {
  echo "::warning title=Old Rakazo install::not deleted: $*"
  exit 0
}
sql() { docker exec "$hub_pg" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d postgres -c "$1" 2>/dev/null; }

[ -f "$marker" ] || exit 0

# ---- look -----------------------------------------------------------------------------------------------------------
ids=$(docker ps -aq --no-trunc --filter "label=com.docker.compose.project=$project") || stays "its containers could not be looked up"
[ "$(wc -w <<<"$ids")" -le 5 ] || stays "there are more containers than its five"
names="" volumes=""
for id in $ids; do
  facts=$(docker inspect -f '{{.Name}} {{.State.Status}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$id" 2>/dev/null) ||
    stays "a container could not be read"
  read -r name status label service <<<"$facts"
  name=${name#/}
  [ "$label" = "$project" ] || stays "a container has another label"
  [[ "$name" =~ ^rakazo-(api|web|worker|supervisor|postgres)-[0-9]+$ ]] && [ "${BASH_REMATCH[1]}" = "$service" ] ||
    stays "a container has a name that is not one of its five"
  case "$status" in exited | created | dead) ;; *) stays "$name is not switched off" ;; esac
  names="$names $name"
  mounts=$(docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' "$id" 2>/dev/null) || stays "a container could not be read"
  volumes="$volumes $mounts"
done
gone=""
for v in $(tr ' ' '\n' <<<"$volumes" | sort -u); do
  owner=$(docker volume inspect -f '{{index .Labels "com.docker.compose.project"}}' "$v" 2>/dev/null) || stays "a volume could not be read"
  # A volume without a name of its own (64 letters and digits) belongs to the container that made it.
  [ "$owner" = "$project" ] || [[ "$v" =~ ^[0-9a-f]{64}$ ]] || {
    echo "Kept: volume $v, which isn't the old install's own"
    continue
  }
  users=$(docker ps -aq --no-trunc --filter "volume=$v") || stays "a volume's containers could not be looked up"
  if [ -n "$(grep -vxF "$ids" <<<"$users")" ]; then
    echo "Kept: volume $v, which another container uses too"
    continue
  fi
  gone="$gone $v"
done
there=$(sql "SELECT count(*) FROM pg_database WHERE datname = '$db'") && [[ "$there" =~ ^[01]$ ]] || stays "the hub Postgres did not answer"
good=$(head -n 1 "$state/backup-good" 2>/dev/null) && [[ "$good" =~ ^[0-9]{9,11}$ ]] && [ "$(cat "$state/backup-last" 2>/dev/null)" = yes ] &&
  [ $(($(date +%s) - good)) -le $copy_age ] || stays "there is no whole nightly copy of the last 26 hours"

# ---- delete ---------------------------------------------------------------------------------------------------------
if [ "$there" = 1 ]; then
  # Without FORCE: a database that somebody is connected to stays, and everything with it.
  sql "DROP DATABASE $db" >/dev/null || stays "the database $db could not be deleted, somebody may be connected to it"
  echo "Deleted: database $db"
fi
for name in $names; do
  docker rm "$name" >/dev/null 2>&1 || stays "$name could not be deleted; the next deploy goes on from here"
  echo "Deleted: container $name"
done
for v in $gone; do
  docker volume rm "$v" >/dev/null 2>&1 || stays "volume $v could not be deleted"
  echo "Deleted: volume $v"
done
rm -f "$marker"
echo "The old Rakazo install is gone: $(wc -w <<<"$names") containers, $(wc -w <<<"$gone") volumes, $there database"
exit 0
