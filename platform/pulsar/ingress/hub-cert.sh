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

# hub-cert service (platform/docker-compose.yml): the hub domain's certificate (and the mail host's) by webroot through rokct-ingress,
# retried every 10 minutes until DNS points here, then `certbot renew` twice a day. rokct-ingress picks it up.
set -eu
: "${SITE_NAME:?set SITE_NAME}"
if [ -n "${LETSENCRYPT_EMAIL:-}" ]; then
  who="--email $LETSENCRYPT_EMAIL"
else
  who="--register-unsafely-without-email"
fi
# shellcheck disable=SC2086
until certbot certonly --webroot -w /var/www/acme --non-interactive --agree-tos --keep-until-expiring \
  --cert-name "$SITE_NAME" -d "$SITE_NAME" $who; do
  sleep 600
done
# The mail host's certificate (hub-mail offers SMTP AUTH over TLS only), same webroot: the ingress answers ACME
# challenges for any name pointed here. Tried every 10 minutes until its DNS points here, without holding up
# the hub certificate's renewals.
mail_cert() {
  [ -n "${MAIL_HOSTNAME:-}" ] && [ ! -f "/etc/letsencrypt/live/$MAIL_HOSTNAME/fullchain.pem" ] || return 0
  # shellcheck disable=SC2086
  certbot certonly --webroot -w /var/www/acme --non-interactive --agree-tos --keep-until-expiring \
    --cert-name "$MAIL_HOSTNAME" -d "$MAIL_HOSTNAME" $who || true
}
# Next.js site certificates (platform/sites/routes/routes.list), same webroot; each tried until its DNS points here.
site_certs() {
  [ -f /rokct/routes/routes.list ] || return 0
  grep -v '^#' /rokct/routes/routes.list | while read -r dom _; do
    [ -n "$dom" ] && [ ! -f "/etc/letsencrypt/live/$dom/fullchain.pem" ] || continue
    # shellcheck disable=SC2086
    certbot certonly --webroot -w /var/www/acme --non-interactive --agree-tos --keep-until-expiring \
      --cert-name "$dom" -d "$dom" $who || true
  done
}
# Business addresses on the one Pulsar site (BUSINESS_BASE_DOMAIN; one "<abbr>.<base>" per line in BUSINESS_HOSTS_FILE,
# which scripts/business_addresses.sh keeps from the hub's own list), same webroot, one certificate each. Only names on
# that list and right under the base domain are ever asked for: a made-up address costs nothing.
#
# The certificate authority's limits (letsencrypt.org/docs/rate-limits, read 2026-12-22): 50 new certificates a week for
# the whole base domain (a renewal does not count), 5 failed checks an hour for one name. So:
# - an address is asked for only once it reaches this server (a file in the webroot, read back over its public name),
#   which costs nothing at the authority: a missing DNS record is looked at again every minute, not failed;
# - after a refusal it waits 15 minutes, then 30, 1 hour, 2, 6: never more than 3 in an hour;
# - at most BUSINESS_CERTS_PER_WEEK new ones in 7 days, which leaves room for the hub, mail and the sites;
# - when the authority says it is too much, nobody asks again for an hour.
# State (counts and times only) in $CERT_STATE: "issued" and "pause", and per address "<refusals> <misses> <next try>".
CERT_STATE=/etc/letsencrypt/rokct-business
WEBROOT=/var/www/acme
note() { echo "hub-cert: $*"; }
reaches_us() {
  mkdir -p "$WEBROOT/.well-known/acme-challenge"
  tok=rokct-$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')
  echo "$tok" >"$WEBROOT/.well-known/acme-challenge/$tok"
  got=$(wget -q -T 10 -O - "http://$1/.well-known/acme-challenge/$tok" 2>/dev/null | head -c 64) || got=""
  rm -f "$WEBROOT/.well-known/acme-challenge/$tok"
  [ "$got" = "$tok" ]
}
issued_this_week() { awk -v cut=$(($(date +%s) - 604800)) '$1 >= cut' "$CERT_STATE/issued" 2>/dev/null | grep -c . || true; }
business_cert() { # one address, already checked
  dom=$1 try="$CERT_STATE/try-$1" now=$(date +%s) refused=0 missed=0 next=0
  [ ! -f "$try" ] || read -r refused missed next <"$try" || true
  [ "$now" -ge "${next:-0}" ] || return 0
  tried=$((tried + 1))
  # After an hour of misses it is asked for all the same: the server may just not be able to reach its own address.
  if [ "$missed" -lt 60 ] && ! reaches_us "$dom"; then
    [ "$missed" -gt 0 ] || note "a new business address does not reach this server yet (DNS); looking again every minute"
    echo "$refused $((missed + 1)) $((now + 60))" >"$try"
    return 0
  fi
  # shellcheck disable=SC2086
  out=$(timeout 180 certbot certonly --webroot -w "$WEBROOT" --non-interactive --agree-tos --keep-until-expiring \
    --cert-name "$dom" -d "$dom" $who 2>&1) || true
  now=$(date +%s)
  if [ -f "/etc/letsencrypt/live/$dom/fullchain.pem" ]; then
    echo "$now" >>"$CERT_STATE/issued"
    rm -f "$try"
    note "a new business address has its certificate"
    return 0
  fi
  case "$out" in
  *"Another instance of Certbot"*) # the server agent's certbot was busy; the authority was not asked
    echo "$refused $missed $((now + 30))" >"$try"
    return 0
    ;;
  *rateLimited* | *"too many"*)
    note "the certificate authority says it is too much for now; asking again in an hour"
    echo $((now + 3600)) >"$CERT_STATE/pause"
    tried=99 # ends this round
    return 0
    ;;
  esac
  refused=$((refused + 1))
  case $refused in 1) wait=900 ;; 2) wait=1800 ;; 3) wait=3600 ;; 4) wait=7200 ;; *) wait=21600 ;; esac
  echo "$refused 0 $((now + wait))" >"$try"
  note "no certificate for a business address (refusal $refused); next try in $((wait / 60)) minutes. The reason:"
  printf '%s\n' "$out" | grep -E '^ *(Type|Detail):' | head -4 || true
}
business_certs() {
  base="${BUSINESS_BASE_DOMAIN:-}"
  list="${BUSINESS_HOSTS_FILE:-/rokct/routes/businesses.list}"
  [ -n "$base" ] && [ -f "$list" ] || return 0
  mkdir -p "$CERT_STATE"
  pause=$(cat "$CERT_STATE/pause" 2>/dev/null || echo 0)
  [ "$(date +%s)" -ge "${pause:-0}" ] || return 0
  tried=0
  # Read from the file, not a pipe, so the counters stay in this shell.
  while read -r dom _; do
    case "$dom" in
    *[!a-z0-9.-]* | "" | -* | *-."$base") continue ;; # a certificate can't hold any other character
    esac
    label="${dom%."$base"}"
    [ "$label" != "$dom" ] && [ -n "$label" ] || continue
    case "$label" in *.*) continue ;; esac
    [ ! -f "/etc/letsencrypt/live/$dom/fullchain.pem" ] || continue
    if [ "$(issued_this_week)" -ge "${BUSINESS_CERTS_PER_WEEK:-40}" ]; then
      [ -n "${full:-}" ] || note "WARNING: this week's new certificates are used up; the next business addresses wait"
      full=1
      return 0
    fi
    full=""
    business_cert "$dom"
    # A few at a time, so mail, sites and renewals never wait long.
    [ "$tried" -lt 5 ] || return 0
  done <"$list"
}
# So a restart waits for the certificate being asked for, and no longer.
trap 'exit 0' TERM INT
n=0
while :; do
  business_certs
  if [ $((n % 60)) = 0 ]; then # every 10 minutes
    mail_cert
    site_certs
  fi
  sleep 10
  n=$((n + 1))
  if [ "$n" -ge 4320 ]; then # twice a day; certbot's own random wait (up to 8 minutes) would hold up new addresses
    n=0
    certbot renew -q --no-random-sleep-on-renew || true
  fi
done
