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
# Takes away the container of a service that is out of docker-compose.yml because nothing uses it (Ray 2026-12-27
# "Remove what we don't use"). Compose leaves such a container running, and it would start again with the server.
#   drop_unused_service.sh <service>
# Run from platform/ by deploy_master_control_plane.sh. Only a container that carries both compose labels goes: this
# project's, and exactly this service's. It stays when the service is still in the compose files, when the front door's
# live settings name it, for redis also when anybody is connected to it, or when one of these can't be read. Volumes and images are not touched here (the daily clean-up takes
# an image that no container uses). It never blocks a deploy: a problem is a warning, and the next deploy tries again.
set -uo pipefail

svc=${1:?which service}
front=${ROKCT_FRONT_DOOR:-rokct-ingress}

stays() {
  echo "::warning title=Unused container::$svc stays: $*"
  exit 0
}

shape=$(docker compose --profile '*' config --format json 2>/dev/null) || stays "the compose files could not be read"
facts=$(python3 -c 'import json, sys
d = json.load(sys.stdin)
print(d["name"], "yes" if sys.argv[1] in d["services"] else "no")' "$svc" <<<"$shape" 2>/dev/null) || stays "the compose files could not be read"
read -r proj listed <<<"$facts"
[ -n "$proj" ] && [ "$listed" = no ] || stays "it is still in the compose files"

ids=$(docker ps -aq --filter "label=com.docker.compose.project=$proj" --filter "label=com.docker.compose.service=$svc") ||
  stays "its container could not be looked up"
[ -n "$ids" ] || exit 0

# Every address the front door sends visitors to, as nginx itself reads it.
doors=$(docker exec "$front" nginx -T 2>/dev/null) && [ -n "$doors" ] || stays "the front door's settings could not be read"
if grep -qE "(^|[^A-Za-z0-9_-])$svc([^A-Za-z0-9_-]|\$)" <<<"$doors"; then stays "the front door sends visitors to it"; fi

if [ "$svc" = redis ]; then
  # The look itself is one connection.
  for id in $ids; do
    n=$(docker exec "$id" redis-cli info clients 2>/dev/null | tr -d '\r' | sed -n 's/^connected_clients://p')
    [ "$n" = 1 ] || stays "somebody is connected to it, or it could not be asked"
  done
fi

for id in $ids; do
  echo "$svc: the front door doesn't name it. In and out over its network since it started: $(docker stats --no-stream --format '{{.NetIO}}' "$id" 2>/dev/null || echo unknown)"
  if docker rm -f "$id" >/dev/null 2>&1; then echo "$svc: its container is gone"; else stays "its container could not be removed"; fi
done
exit 0
