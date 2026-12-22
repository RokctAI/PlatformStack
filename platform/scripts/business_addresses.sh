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
# Keeps sites/routes/businesses.list the same as the hub's own list of businesses (queue item 381), so a business that
# signs up on the one site gets its https certificate by itself: hub-cert asks for one certificate per address on that
# list, and rokct-ingress serves https for it (pulsar/ingress/hub-cert.sh, entrypoint.sh). Installed by the deploy as
# /usr/local/sbin/rokct-business-addresses and run every minute by /etc/cron.d/rokct-business-addresses.
#
# - Does nothing until the one-site switch has been made (PULSAR_MULTI_TENANT=1 in platform/.env), and nothing while a
#   switch or its way back runs.
# - Only the hub decides which addresses exist (python -m pulsar.engine_spaces hosts). That command is a whole Python
#   start, so it runs only when the businesses in the database changed, and once an hour to be sure. The database is
#   asked every 10 seconds, one small read.
#   That command never waits more than 2 seconds for the hub's tables, so it can't hold up the hub.
# - A hub that does not answer, or answers nothing, changes nothing: the list as it is stays.
# - A business that is switched off leaves the list, and its address is served without https as an unknown one.
#
#   rokct-business-addresses           one minute of the above
#   rokct-business-addresses once      one look, now
#   rokct-business-addresses status    counts only: how many addresses, with a certificate, waiting, about to expire
set -u
PLATFORM=${BUSINESS_ADDRESSES_PLATFORM:-/home/frappe/PlatformStack/platform}
STATE=${BUSINESS_ADDRESSES_STATE:-/var/lib/rokct-business-addresses}
LOG=${BUSINESS_ADDRESSES_LOG:-/var/log/rokct-business-addresses.log}
CERTS=${BUSINESS_ADDRESSES_CERTS:-/etc/letsencrypt/live}
SWITCH_LOCK=${BUSINESS_ADDRESSES_SWITCH_LOCK:-/run/rokct-one-site.lock}
DB=${HUB_DB_CONTAINER:-platform-db-1}
PROJECT=${COMPOSE_PROJECT_NAME:-platform}
PAUSE=${BUSINESS_ADDRESSES_PAUSE:-10}
RUN=${BUSINESS_ADDRESSES_RUN:-50}
LIST=sites/routes/businesses.list

cd "$PLATFORM" 2>/dev/null || exit 0
env_of() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -1; }
on() { [ "$(env_of PULSAR_MULTI_TENANT)" = 1 ]; }
on || exit 0
base=$(env_of BUSINESS_BASE_DOMAIN)
[[ "$base" =~ ^[a-z0-9]([a-z0-9.-]{1,118})[a-z0-9]$ ]] || exit 0
site=$(env_of SITE_NAME)
site=${site:-platform.$base}
[[ "$site" =~ ^[a-z0-9.-]{1,120}$ ]] || exit 0

if [ "${1:-}" = status ]; then
  all=0 good=0 soon=0
  while read -r host; do
    [ -n "$host" ] || continue
    all=$((all + 1))
    [ -f "$CERTS/$host/fullchain.pem" ] || continue
    good=$((good + 1))
    openssl x509 -checkend 1209600 -noout -in "$CERTS/$host/fullchain.pem" >/dev/null 2>&1 || soon=$((soon + 1))
  done < <(cat "$LIST" 2>/dev/null)
  echo "business addresses: $all, with a certificate: $good, waiting: $((all - good)), ending within 14 days: $soon"
  exit 0
fi

mkdir -p "$STATE"
exec 9>"$STATE/.lock"
flock -n 9 || exit 0
log() { echo "$(date -u +%FT%TZ) $*" >>"$LOG"; } # counts, never an address
switch_runs() { ! (flock -n 7) 7>>"$SWITCH_LOCK"; }

# The hub's Business rows, as one short fingerprint; empty when they can't be read.
rows() {
  [ -n "$hub_db" ] || return 0
  docker exec "$DB" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d "$hub_db" -c \
    "SELECT count(*) || ' ' || md5(coalesce(string_agg(name || coalesce(data::text, ''), ',' ORDER BY name), '')) FROM \"tabPulsar Document\" WHERE tenant = '_platform' AND doctype = 'Business'" 2>/dev/null
}
hub() { docker ps -q --filter "label=com.docker.compose.project=$PROJECT" --filter label=com.docker.compose.service=app --filter health=healthy | head -1; }

refresh() {
  local app now last fp tmp n
  on || return 0
  ! switch_runs || return 0
  now=$(date +%s)
  last=$(cat "$STATE/at" 2>/dev/null || echo 0)
  fp=$(rows)
  if [ -s "$LIST" ] && [ $((now - last)) -lt 3600 ]; then
    if [ -n "$fp" ]; then
      [ "$fp" != "$(cat "$STATE/rows" 2>/dev/null)" ] || return 0
    else
      [ $((now - last)) -ge 300 ] || return 0 # the rows can't be read: ask the hub itself, less often
    fi
  fi
  app=$(hub)
  [ -n "$app" ] || return 0
  tmp=$LIST.new
  if ! docker exec -u 999:999 -e PULSAR_MULTI_TENANT=1 -e "PULSAR_TENANT_BASE_DOMAIN=$base" -e "IGNITION_SITE=$site" \
    -e HOME=/srv/pulsar -e "PGOPTIONS=-c lock_timeout=2000" "$app" python -m pulsar.engine_spaces hosts >"$STATE/hosts" 2>/dev/null; then
    [ -f "$STATE/failed" ] || log "the hub did not give its list; the old list stays"
    : >"$STATE/failed"
    return 0
  fi
  rm -f "$STATE/failed"
  # Only names a certificate can hold, right under the base domain.
  grep -xE "[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.${base//./\\.}" "$STATE/hosts" | sort -u >"$tmp" || true
  if [ ! -s "$tmp" ]; then
    rm -f "$tmp"
    return 0
  fi
  if cmp -s "$tmp" "$LIST"; then
    rm -f "$tmp"
  elif on && ! switch_runs; then
    chmod 0644 "$tmp"
    mv "$tmp" "$LIST"
    n=$(wc -l <"$LIST")
    log "the list changed: $n business addresses"
  else
    rm -f "$tmp"
    return 0
  fi
  echo "$fp" >"$STATE/rows"
  echo "$now" >"$STATE/at"
}

hub_db=""
app=$(hub)
if [ -n "$app" ]; then
  hub_db=$(docker exec "$app" cat "/srv/pulsar/sites/$site/site_config.json" 2>/dev/null |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["db_name"])' 2>/dev/null)
  [[ "$hub_db" =~ ^[a-z0-9_]{1,63}$ ]] || hub_db=""
fi
refresh
[ "${1:-}" != once ] || exit 0
end=$((SECONDS + RUN))
while [ $((SECONDS + PAUSE)) -lt $end ]; do
  sleep "$PAUSE"
  refresh
done
exit 0
