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

# Master VPS ingress (platform/docker-compose.yml service ingress, container rokct-ingress). The one owner of 80/443.
# - /etc/nginx/conf.d is the host's: the server agent writes tenant and custom-domain vhosts there
#   (custom-<domain>.conf) and reloads with `docker exec rokct-ingress nginx -s reload`.
# - This script writes 00-hub.conf for SITE_NAME -> HUB_UPSTREAM: HTTP with the ACME webroot until the hub-cert
#   service has a certificate in /etc/letsencrypt/live/SITE_NAME, then HTTPS. It re-checks every 10 seconds and
#   reloads nginx when the file changed, so a new certificate is in use at once (a new business waits for it).
# - With BUSINESS_BASE_DOMAIN set (e.g. usesticks.com), every business address <abbr>.<base> goes to the same hub
#   upstream with its Host kept: one Pulsar site serves every business and picks the business from the address
#   (Ray 2026-12-18, one site for all tenants; core pulsar/tenant_hosts.py). Exact names (SITE_NAME, the Next.js
#   sites, the server agent's vhosts) still win over this pattern. Each business address in BUSINESS_HOSTS_FILE gets
#   its own certificate in /etc/letsencrypt/live/<address> from hub-cert; plain HTTP is served until it exists. The
#   list is kept by the server itself (scripts/business_addresses.sh), so it follows every sign-up.
set -eu
: "${SITE_NAME:?set SITE_NAME}"
UPSTREAM="${HUB_UPSTREAM:-http://app:8000}"
# The server's shared Sticks engine docker, public at https://SITE_NAME/sticks-engine/ for STICKS_ENGINE_URL.
ENGINE_UPSTREAM="${HUB_ENGINE_UPSTREAM:-http://sticks-engine:3100}"
WEBROOT="${ACME_WEBROOT:-/var/www/acme}"
CONF=/etc/nginx/conf.d/00-hub.conf
SITES_CONF=/etc/nginx/conf.d/10-sites.conf
ROUTES="${SITES_ROUTES:-/rokct/routes/routes.list}"
mkdir -p "$WEBROOT" /etc/nginx/conf.d /var/cache/nginx/sites

render() {
  live="/etc/letsencrypt/live/$SITE_NAME"
  # HSTS is sent only where the site is served over HTTPS (set $hsts is the include for the locations below).
  hsts=""
  if [ -f "$live/fullchain.pem" ] && [ -f "$live/privkey.pem" ]; then hsts="include /etc/nginx/hsts.conf;"; fi
  # Docker DNS at request time (valid=1s: a 30s cache kept sending traffic to a restarted container's old IP
  # for ~20s after each deploy). A recreated app or engine container gets a new IP, and a name resolved once at
  # start would keep pointing at the old one (502 after each deploy).
  proxy="    resolver 127.0.0.11 valid=1s;
    set \$hub_up $UPSTREAM;
    set \$engine_up $ENGINE_UPSTREAM;
    location /sticks-engine/ {
        include /etc/nginx/limits_engine.conf;
        rewrite ^/sticks-engine/(.*)\$ /\$1 break;
        proxy_pass \$engine_up;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \"upgrade\";
        proxy_read_timeout 300s;
        client_max_body_size 50m;
    }
    # The hub's front page: a public status page (status/index.html) reading /api/method/status.
    location = / { root /rokct/status; try_files /index.html =404; add_header Cache-Control no-store; include /etc/nginx/security_headers.conf; $hsts }
    # Sign-in and sign-up: rate limited per client address (zone auth, 01-security.conf).
    location ~ ^/api/method/(login|sign_up|register_user|verify_phone_code|verify_email_code|send_phone_verification_code)\$ {
        limit_req zone=auth burst=20 nodelay;
        limit_req zone=sign_in burst=60 nodelay;
        include /etc/nginx/limits_hub.conf;
        proxy_pass \$hub_up;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        client_max_body_size 50m;
    }
    location / {
        include /etc/nginx/limits_hub.conf;
        proxy_pass \$hub_up;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        client_max_body_size 50m;
    }"
  acme="    location ^~ /.well-known/acme-challenge/ { root $WEBROOT; }"
  echo "# managed by rokct-ingress; do not edit"
  # unknown hosts get no site
  # The certificate check is answered over https too: Cloudflare may send it there ("Always Use HTTPS"), and an address
  # without a certificate of its own lands at the first https server, the hub's (agent queue item 381).
  echo "server { listen 80 default_server; server_name _;
$acme
    location / { return 444; } }"
  if [ -f "$live/fullchain.pem" ] && [ -f "$live/privkey.pem" ]; then
    echo "server { listen 80; server_name $SITE_NAME;
$acme
    location / { return 301 https://\$host\$request_uri; } }"
    echo "server { listen 443 ssl; server_name $SITE_NAME;
    ssl_certificate $live/fullchain.pem;
    ssl_certificate_key $live/privkey.pem;
    include /etc/nginx/security_headers.conf;
    include /etc/nginx/hsts.conf;
$acme
$proxy
}"
  else
    echo "server { listen 80; server_name $SITE_NAME;
$acme
$proxy
}"
  fi
  # after the hub's blocks, so the default server for 443 stays the hub's
  business_blocks "$acme"
}

# Every business address <abbr>.BUSINESS_BASE_DOMAIN -> the hub upstream, Host kept (see the header). Plain HTTP for
# any business address (the label pattern is core's business key pattern, pulsar/tenancy.py); HTTPS, with its own
# certificate named in the file, for each address in BUSINESS_HOSTS_FILE whose certificate hub-cert has issued. A
# certificate path with a variable in it would be read by the nginx workers, which cannot read /etc/letsencrypt/live.
business_blocks() {
  [ -n "${BUSINESS_BASE_DOMAIN:-}" ] || return 0
  case "$BUSINESS_BASE_DOMAIN" in
  *[!a-z0-9.-]* | .* | *. | *..*)
    echo "ingress: BUSINESS_BASE_DOMAIN is not a domain name; business addresses not served" >&2
    return 0
    ;;
  esac
  base_re=$(printf '%s' "$BUSINESS_BASE_DOMAIN" | sed 's/\./\\./g')
  bproxy="    resolver 127.0.0.11 valid=1s;
    set \$hub_up $UPSTREAM;
    location ~ ^/api/method/(login|sign_up|register_user|verify_phone_code|verify_email_code|send_phone_verification_code)\$ {
        limit_req zone=auth burst=20 nodelay;
        limit_req zone=sign_in burst=60 nodelay;
        include /etc/nginx/limits_hub.conf;
        proxy_pass \$hub_up;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        client_max_body_size 50m;
    }
    location / {
        include /etc/nginx/limits_hub.conf;
        proxy_pass \$hub_up;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        client_max_body_size 50m;
    }"
  list="${BUSINESS_HOSTS_FILE:-/rokct/routes/businesses.list}"
  if [ -f "$list" ]; then
    grep -v '^#' "$list" | while read -r dom _; do
      case "$dom" in *[!a-z0-9_.-]* | "") continue ;; esac
      label="${dom%."$BUSINESS_BASE_DOMAIN"}"
      [ "$label" != "$dom" ] && [ -n "$label" ] || continue
      case "$label" in *.* | [!a-z0-9]*) continue ;; esac
      blive="/etc/letsencrypt/live/$dom"
      [ -f "$blive/fullchain.pem" ] && [ -f "$blive/privkey.pem" ] || continue
      echo "server { listen 80; server_name $dom;
$1
    location / { return 301 https://\$host\$request_uri; } }"
      echo "server { listen 443 ssl; server_name $dom;
    ssl_certificate $blive/fullchain.pem;
    ssl_certificate_key $blive/privkey.pem;
    include /etc/nginx/security_headers.conf;
    include /etc/nginx/hsts.conf;
$1
$bproxy
}"
    done
  fi
  echo "server { listen 80; server_name \"~^[a-z0-9][a-z0-9_-]{0,62}\\.$base_re\$\";
$1
$bproxy
}"
}

# Next.js sites (platform/sites/routes/routes.list, "<domain> <upstream>" per line): same HTTP-then-HTTPS shape as the
# hub, certificates issued by hub-cert under /etc/letsencrypt/live/<domain>.
render_sites() {
  echo "# managed by rokct-ingress from sites/routes.list; do not edit"
  [ -f "$ROUTES" ] || return 0
  # Static sites: one copy per language under /srv/sites/<name>/<en|af>, picked by the rk-lang cookie.
  echo "map \$http_cookie \$site_lang { default en; \"~(^|;\\s*)rk-lang=af(;|\$)\" af; }"
  # Shared page cache for every Next.js site. Their root layouts read cookies (session, language), so Next renders
  # every page on every hit with no-store; bots crawling public pages cost a full render each (rokct.ai was the top
  # resource user on Vercel with few real visits). Signed-out GET/HEAD pages are cached 5 minutes per host, path and
  # rk-lang (as $site_lang: nginx has no $cookie_ variable for a hyphenated name, so $cookie_rk_lang was always
  # empty and one language was served to everyone); signed-in requests, /api/ and answers that set a cookie are never cached.
  # Expired pages are served at once while nginx refetches them behind the scenes (background update) and kept 7 days
  # unused, so a language switch or repeat visit never waits on a full render (Ray 2026-12-13: slow language switch).
  echo "proxy_cache_path /var/cache/nginx/sites levels=1:2 keys_zone=sites:20m max_size=1g inactive=7d use_temp_path=off;"
  echo "map \$http_cookie \$site_signed_in { default 0; \"~*(authjs|next-auth)\\.session-token\" 1; }"
  # Access log for the Sites (one line per request, stdout, read with docker logs): client, method and path (no query), status,
  # bytes, cache result and user agent. The format string has no backslashes: nginx reads the quotes as they are.
  echo "log_format sitelog '\$remote_addr \"\$request_method \$uri\" \$status \$body_bytes_sent \"\$upstream_cache_status\" \"\$http_user_agent\"';"
  # Rate limit per client address for the Sites: 20 requests a second, burst 100 served at once. Over the limit: 429
  # (limit_req_status is set in 01-security.conf). /api/ has the wide limit of 01-security.conf (zone sites_calls).
  echo "limit_req_zone \$binary_remote_addr zone=sites_rl:10m rate=20r/s;"
  grep -v '^#' "$ROUTES" | while read -r dom up; do
    [ -n "$dom" ] && [ -n "$up" ] || continue
    live="/etc/letsencrypt/live/$dom"
    hsts=""
    if [ -f "$live/fullchain.pem" ] && [ -f "$live/privkey.pem" ]; then hsts="include /etc/nginx/hsts.conf;"; fi
    # A site is told the address it was asked at in both headers a Next.js server reads it from (agent queue item 797).
    # Docker DNS at request time, so a stopped or missing site never stops nginx from starting.
    case "$up" in
    static:*)
      proxy="    root /srv/sites/${up#static:}/\$site_lang;
    location / { try_files \$uri \$uri/ \$uri/index.html =404; }
    error_page 404 /404.html;"
      ;;
    *)
      proxy="    resolver 127.0.0.11 valid=1s;
    set \$site_up $up;
    location /api/ {
        include /etc/nginx/limits_sites.conf;
        proxy_pass \$site_up;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_buffering off;
        client_max_body_size 50m;
    }
    # /funding (Ray 2026-12-15: the list page was rendered on every hit, ~364 KB each, 5.33 GB out in a day).
    # Its anonymous pages set Auth.js cookies (csrf, callback-url) on every response, which disabled the shared cache
    # below. Here those Set-Cookie headers are dropped from the cached copy, and the page is cached 10 minutes per host,
    # path, query string and rk-lang. Signed-in requests (session cookie) still bypass the cache, as everywhere else.
    location ^~ /funding {
        limit_req zone=sites_rl burst=100 nodelay;
        access_log /dev/stdout sitelog;
        proxy_pass \$site_up;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_cache sites;
        proxy_cache_key \$scheme\$host\$request_uri:\$site_lang:\$http_rsc:\$http_next_router_state_tree:\$http_next_router_prefetch;
        proxy_ignore_headers Cache-Control Expires Vary Set-Cookie;
        proxy_hide_header Set-Cookie;
        proxy_cache_valid 200 10m;
        proxy_cache_bypass \$site_signed_in;
        proxy_no_cache \$site_signed_in;
        proxy_cache_use_stale error timeout updating http_502 http_503;
        proxy_cache_background_update on;
        proxy_cache_lock on;
        add_header X-Site-Cache \$upstream_cache_status always;
        include /etc/nginx/security_headers.conf;
        $hsts
        client_max_body_size 50m;
    }
    location / {
        limit_req zone=sites_rl burst=100 nodelay;
        access_log /dev/stdout sitelog;
        proxy_pass \$site_up;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_cache sites;
        proxy_cache_key \$scheme\$host\$request_uri:\$site_lang:\$http_rsc:\$http_next_router_state_tree:\$http_next_router_prefetch;
        proxy_ignore_headers Cache-Control Expires Vary;
        proxy_cache_valid 200 301 302 404 5m;
        proxy_cache_bypass \$site_signed_in;
        proxy_no_cache \$site_signed_in \$upstream_http_set_cookie;
        proxy_cache_use_stale error timeout updating http_502 http_503;
        proxy_cache_background_update on;
        proxy_cache_lock on;
        add_header X-Site-Cache \$upstream_cache_status always;
        include /etc/nginx/security_headers.conf;
        $hsts
        client_max_body_size 50m;
    }"
      ;;
    esac
    acme="    location ^~ /.well-known/acme-challenge/ { root $WEBROOT; }"
    if [ -f "$live/fullchain.pem" ] && [ -f "$live/privkey.pem" ]; then
      echo "server { listen 80; server_name $dom;
$acme
    location / { return 301 https://\$host\$request_uri; } }"
      echo "server { listen 443 ssl; server_name $dom;
    ssl_certificate $live/fullchain.pem;
    ssl_certificate_key $live/privkey.pem;
    include /etc/nginx/security_headers.conf;
    include /etc/nginx/hsts.conf;
$acme
$proxy
}"
    else
      echo "server { listen 80; server_name $dom;
$acme
$proxy
}"
    fi
  done
}

swap() {
  if cmp -s "$1.new" "$1"; then
    rm -f "$1.new"
    return 1
  fi
  mv "$1.new" "$1"
}

write() {
  changed=1
  render >"$CONF.new"
  swap "$CONF" && changed=0
  render_sites >"$SITES_CONF.new"
  swap "$SITES_CONF" && changed=0
  return $changed
}

# Security (public check 2026-12-11): hide versions, modern TLS only, and the standard security headers.
# add_header is not inherited into a location that has its own add_header, so those locations include the snippet too.
cat >/etc/nginx/security_headers.conf <<'SEC'
add_header X-Frame-Options SAMEORIGIN always;
add_header X-Content-Type-Options nosniff always;
add_header Referrer-Policy strict-origin-when-cross-origin always;
add_header Permissions-Policy "camera=(), geolocation=(), payment=(), usb=(), microphone=(self)" always;
add_header Content-Security-Policy $csp_policy always;
SEC
# HSTS on its own snippet: included only in the HTTPS server blocks and in the HTTPS locations (see $hsts above).
cat >/etc/nginx/hsts.conf <<'SEC'
add_header Strict-Transport-Security "max-age=31536000" always;
SEC
# What one visitor address may do at the hub, the engine and the sites' /api/ (the zones are in 01-security.conf).
for zone in hub engine sites; do
  cat >/etc/nginx/limits_$zone.conf <<SEC
limit_req zone=${zone}_calls burst=400 nodelay;
limit_req zone=ours burst=4000 nodelay;
limit_req zone=big burst=40 nodelay;
limit_conn conns 600;
limit_conn ours_conns 4000;
limit_conn big_conns 20;
SEC
done
cat >/etc/nginx/conf.d/01-security.conf <<'SEC'
server_tokens off;
# Room for many business addresses and long ones: with nginx's own 64 one address over about 50 characters makes the
# whole config invalid ("could not build server_names_hash"), which would take every site down at the next restart.
server_names_hash_bucket_size 128;
server_names_hash_max_size 8192;
proxy_hide_header X-Powered-By;
# The ingress sets these for every host; drop the app's own copy so browsers see one header, not two.
proxy_hide_header Content-Security-Policy;
proxy_hide_header X-Frame-Options;
# Content-Security-Policy, enforced on every host. Scripts are same-origin plus inline (Next.js bootstrap);
# the only exception is 'unsafe-eval' for rokct.ai, whose validation library probes for eval at load time.
# Checked with a browser crawl of the public pages (2026-12-11): zero violations under this policy.
map $host $csp_policy {
    default "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; img-src 'self' https: data: blob:; connect-src 'self' https: wss:; media-src 'self' https: blob:; frame-src 'self' https:; worker-src 'self' blob:; form-action 'self' https:; frame-ancestors 'self'; object-src 'none'; base-uri 'self'";
    rokct.ai "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; img-src 'self' https: data: blob:; connect-src 'self' https: wss:; media-src 'self' https: blob:; frame-src 'self' https:; worker-src 'self' blob:; form-action 'self' https:; frame-ancestors 'self'; object-src 'none'; base-uri 'self'";
}
# Behind the Cloudflare proxy every request arrives from a Cloudflare address. Take the visitor's address from
# CF-Connecting-IP, trusted only from Cloudflare's ranges (www.cloudflare.com/ips, 2026-12-15), so the auth rate
# limit, the access log and the hub's intrusion alerts see the real visitor. Direct (DNS-only) traffic is unchanged.
set_real_ip_from 173.245.48.0/20;
set_real_ip_from 103.21.244.0/22;
set_real_ip_from 103.22.200.0/22;
set_real_ip_from 103.31.4.0/22;
set_real_ip_from 141.101.64.0/18;
set_real_ip_from 108.162.192.0/18;
set_real_ip_from 190.93.240.0/20;
set_real_ip_from 188.114.96.0/20;
set_real_ip_from 197.234.240.0/22;
set_real_ip_from 198.41.128.0/17;
set_real_ip_from 162.158.0.0/15;
set_real_ip_from 104.16.0.0/13;
set_real_ip_from 104.24.0.0/14;
set_real_ip_from 172.64.0.0/13;
set_real_ip_from 131.0.72.0/22;
set_real_ip_from 2400:cb00::/32;
set_real_ip_from 2606:4700::/32;
set_real_ip_from 2803:f800::/32;
set_real_ip_from 2405:b500::/32;
set_real_ip_from 2405:8100::/32;
set_real_ip_from 2a06:98c0::/29;
set_real_ip_from 2c0f:f248::/32;
real_ip_header CF-Connecting-IP;
# One visitor address (agent queue item 593: a fair share for everybody, whoever else is calling at
# the same moment). Wide enough for an office, a school or a phone network that shares one address: 60 people who sign
# in at one moment pass. Our own containers (the sites' servers, who ask for all their visitors at once, and visitors
# Docker shows us under its own address) have a much wider limit. Signing in has its own, slower one; the hub itself holds
# up whoever guesses passwords (core pulsar/sign_in_tries.py), so that one only keeps the checking of them cheap.
# What a location counts is in /etc/nginx/limits_<hub|engine|sites>.conf.
geo $our_own { default 0; 127.0.0.0/8 1; 10.0.0.0/8 1; 172.16.0.0/12 1; 192.168.0.0/16 1; }
map $our_own $visitor { 0 $binary_remote_addr; default ""; }
map $our_own $ours { 1 $binary_remote_addr; default ""; }
# Sends a megabyte or more, or doesn't say how much.
map "$content_length:$http_transfer_encoding" $big_visitor { "~^\d{7,}:" $visitor; "~:.+" $visitor; default ""; }
limit_req_zone $visitor zone=hub_calls:10m rate=50r/s;
limit_req_zone $visitor zone=engine_calls:10m rate=50r/s;
limit_req_zone $visitor zone=sites_calls:10m rate=50r/s;
limit_req_zone $ours zone=ours:1m rate=1000r/s;
limit_req_zone $big_visitor zone=big:10m rate=5r/s;
limit_conn_zone $visitor zone=conns:10m;
limit_conn_zone $ours zone=ours_conns:1m;
limit_conn_zone $big_visitor zone=big_conns:10m;
# Signing in: 60 people of one office at one moment. Signing up and codes (each may send a message) stay at 20 a minute.
map $uri $signs_in { /api/method/login $binary_remote_addr; default ""; }
map $uri $signs_up { /api/method/login ""; default $binary_remote_addr; }
limit_req_zone $signs_in zone=sign_in:10m rate=120r/m;
limit_req_zone $signs_up zone=auth:10m rate=20r/m;
limit_req_status 429;
limit_conn_status 429;
# Who connects and then says nothing is let go after 15 seconds (nginx's own: 60).
client_header_timeout 15s;
reset_timedout_connection on;
ssl_protocols TLSv1.2 TLSv1.3;
ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;
ssl_prefer_server_ciphers on;
SEC
# The container's own health check (docker-compose.yml ingress healthcheck): a quiet answer on the loopback only, so
# a hung nginx shows as unhealthy and rokct-heal (scripts/heal_unhealthy.sh) restarts it. Not reachable from outside.
cat >/etc/nginx/conf.d/02-health.conf <<'SEC'
server {
    listen 127.0.0.1:8099;
    access_log off;
    location = /healthz { return 200 "ok\n"; }
    location / { return 404; }
}
SEC
# Request times in the access log (stability check 2026-12-13: slow requests could not be counted). Adds rt= (whole
# request) and urt= (upstream answer) to the image's "main" format, which every server block logs with.
# shellcheck disable=SC2016
if grep -q 'rt=\$request_time' /etc/nginx/nginx.conf; then
  :
elif grep -q '"\$http_x_forwarded_for"'"'"';' /etc/nginx/nginx.conf; then
  sed -i 's/"\$http_x_forwarded_for"'"'"';/"$http_x_forwarded_for" rt=$request_time urt=$upstream_response_time'"'"';/' /etc/nginx/nginx.conf
else
  echo "ingress: nginx.conf main log format not found; request times not logged" >&2
fi
# Connections the front door holds at once: nginx's own 1,024 a process are few for a busy day (item 593).
if grep -q 'worker_connections  *1024;' /etc/nginx/nginx.conf; then
  sed -i 's/worker_connections  *1024;/worker_connections 8192;/; s/^events {/worker_rlimit_nofile 20000;\n\nevents {/' /etc/nginx/nginx.conf
fi
rm -f /etc/nginx/conf.d/default.conf
write || true
(
  pending=""
  while sleep "${RECHECK:-10}"; do
    if write; then pending=1; fi
    # Still pending when nginx refuses it (say a certificate that is only half written): asked again next time.
    if [ -n "$pending" ] && nginx -t >/dev/null 2>&1; then
      nginx -s reload
      pending=""
    fi
    # renewed certificates keep the same paths: reload every 12 hours regardless
    n=$((${n:-0} + 1))
    if [ "$n" -ge 4320 ]; then
      n=0
      nginx -s reload
    fi
  done
) &
exec nginx -g 'daemon off;'
