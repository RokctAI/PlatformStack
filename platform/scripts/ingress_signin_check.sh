#!/bin/sh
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

# Runs the REAL ingress (the compose's pinned nginx image + platform/pulsar/ingress/entrypoint.sh) in front of a stub
# hub and a stub engine, then runs signin_smoke.py through it. A route the ingress blocks, rewrites wrongly or sends
# to the wrong service (PlatformStack #554 404'd /sticks-engine/internal and broke app sign-in on the live hub)
# fails this before it merges. Needs docker. Run from the repo root.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
image=$(sed -n '/^  ingress:/,/^  [a-z]/s/^ *image: *//p' "$root/platform/docker-compose.yml" | head -1)
[ -n "$image" ] || {
  echo "no ingress image in docker-compose.yml"; exit 1
}
net=signin-check-$$
work=$(mktemp -d)
cleanup() {
  docker rm -f signin-ingress app sticks-engine >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
mkdir -p "$work/routes" "$work/status" "$work/static" "$work/conf.d" "$work/le" "$work/acme"
touch "$work/routes/routes.list"
echo ok >"$work/status/index.html"
docker network create "$net" >/dev/null
for role in hub engine; do
  name=app
  port=8000
  [ "$role" = engine ] && name=sticks-engine && port=3100
  docker run -d --name "$name" --network "$net" -e ROLE=$role -e PORT=$port \
    -v "$here/tests/signin_stub.py:/stub.py:ro" python:3.12-alpine python /stub.py >/dev/null
done
docker run -d --name signin-ingress --network "$net" -p 8080:80 --entrypoint /bin/sh \
  -e SITE_NAME=localhost -e HUB_UPSTREAM=http://app:8000 \
  -v "$root/platform/pulsar/ingress/entrypoint.sh:/rokct/entrypoint.sh:ro" \
  -v "$work/status:/rokct/status:ro" -v "$work/routes:/rokct/routes:ro" -v "$work/static:/srv/sites:ro" \
  -v "$work/conf.d:/etc/nginx/conf.d" -v "$work/le:/etc/letsencrypt:ro" -v "$work/acme:/var/www/acme:ro" \
  "$image" /rokct/entrypoint.sh >/dev/null
ok=
for i in $(seq 30); do
  curl -s -o /dev/null http://localhost:8080/ && ok=1 && break
  sleep 1
done
[ -n "$ok" ] || {
  echo "ingress did not start"
  docker logs signin-ingress; exit 1
}
printf 'ADMIN_EMAIL=ci@example.org\nADMIN_PASSWORD=ci-only\n' >"$work/ci.env"
if ! python3 "$here/signin_smoke.py" --no-report --env-file "$work/ci.env" --hub http://localhost:8080; then
  echo "--- ingress config ---"
  cat "$work/conf.d/00-hub.conf" || true
  echo "--- ingress log ---"
  docker logs signin-ingress 2>&1 | tail -40
  exit 1
fi
