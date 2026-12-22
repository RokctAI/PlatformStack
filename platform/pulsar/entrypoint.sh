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

# Entrypoint of the Pulsar-engine images (platform/pulsar/Dockerfile).
#   PULSAR_ROLE        hub | tenant (set by the image target)
#   PULSAR_SITE        a site to make on first start when it does not exist (the hub's control site; optional on a
#                      tenant docker, where the server agent's create_site adds sites)
#   PULSAR_SITE_EXTRA  JSON merged into that site's site_config.json when it is made (app_role, tenant_domain, ...)
#   PULSAR_CONF_<KEY>  written into PULSAR_SITE's site_config.json as <key> (lowercased) on every start; an empty
#                      value removes the key (payment gateway and OVH keys from production.env, set by deploy-master)
#   IGNITION_DB_HOST / IGNITION_DB_PORT / IGNITION_DB_ROOT_USER / IGNITION_DB_ROOT_PASSWORD   the Postgres superuser
#   STICKS_*           the link to the server's shared Sticks engine, worked out by sticks_link when its volume is
#                      mounted at /sticks-engine (STICKS_LINK=0 turns that off); any value set here wins
#   IGNITION_ADMIN_PASSWORD   the Administrator password of a site made here and of the API login
# serve: waits for Postgres, makes PULSAR_SITE if missing, then serves the site (IGNITION_SITE, else the only one;
# a tenant docker with no site yet waits until create_site makes one). worker | scheduler run the job processes.
# all runs serve, worker and scheduler together in one container (the hub).
# Anything else runs `python -m pulsar.ignition <args>`.
# The image starts as root only for the step below; everything else runs as the pulsar user (uid/gid 999).
# Root hands ROOT to pulsar once: a volume made by an older image is root-owned, and files already pulsar's are left
# alone (-h: a symlink is never followed out of ROOT).
if [ "$(id -u)" = 0 ]; then
  ROOT_DIR="${IGNITION_ROOT:-/srv/pulsar}"
  mkdir -p "$ROOT_DIR"
  find "$ROOT_DIR" \( ! -uid 999 -o ! -gid 999 \) -exec chown -h 999:999 {} + ||
    echo "pulsar: could not hand every file under $ROOT_DIR to pulsar" >&2
  HOME=/srv/pulsar exec setpriv --reuid=pulsar --regid=pulsar --init-groups "$0" "$@"
fi
set -eu
umask 027
ROOT="${IGNITION_ROOT:-/srv/pulsar}"
mkdir -p "$ROOT/sites" "$ROOT/logs" "$ROOT/run"
[ -f "$ROOT/sites/common_site_config.json" ] || printf '{"db_type": "postgres"}\n' >"$ROOT/sites/common_site_config.json"
[ -f "$ROOT/sites/apps.txt" ] || : >"$ROOT/sites/apps.txt"
ign() { python -m pulsar.ignition --root "$ROOT" "$@"; }

wait_db() {
  python - <<'PY'
import os, sys, time
import psycopg
for _ in range(120):
    try:
        psycopg.connect(host=os.environ.get("IGNITION_DB_HOST", "127.0.0.1"), port=int(os.environ.get("IGNITION_DB_PORT", "5432")),
                        user=os.environ.get("IGNITION_DB_ROOT_USER", "postgres"),
                        password=os.environ.get("IGNITION_DB_ROOT_PASSWORD", ""), dbname="postgres", connect_timeout=3).close()
        sys.exit(0)
    except Exception:
        time.sleep(1)
sys.exit("pulsar: postgres did not answer")
PY
}

make_site() {
  site="$1"
  [ -f "$ROOT/sites/$site/site_config.json" ] && return 0
  persona=tenant
  [ "${PULSAR_ROLE:-tenant}" = hub ] && persona=control
  ign new-site "$site" --persona "$persona" --engine pulsar
  if [ -n "${PULSAR_SITE_EXTRA:-}" ]; then
    SITE_DIR="$ROOT/sites/$site" python - <<'PY'
import json, os
path = os.path.join(os.environ["SITE_DIR"], "site_config.json")
conf = json.load(open(path))
conf.update(json.loads(os.environ["PULSAR_SITE_EXTRA"]))
tmp = "%s.%d.tmp" % (path, os.getpid())  # serve, worker and scheduler start together
with open(tmp, "w") as fh:
    json.dump(conf, fh, indent=1)
os.replace(tmp, path)
PY
  fi
}

apply_conf_env() {
  site="$1"
  [ -f "$ROOT/sites/$site/site_config.json" ] || return 0
  env | grep -q '^PULSAR_CONF_' || return 0
  SITE_DIR="$ROOT/sites/$site" python - <<'PY'
import json, os
path = os.path.join(os.environ["SITE_DIR"], "site_config.json")
conf = json.load(open(path))
for k, v in os.environ.items():
    if k.startswith("PULSAR_CONF_") and len(k) > 12:
        key = k[12:].lower()
        if v.strip():
            conf[key] = v.strip()
        else:
            conf.pop(key, None)
tmp = "%s.%d.tmp" % (path, os.getpid())  # serve, worker and scheduler start together
with open(tmp, "w") as fh:
    json.dump(conf, fh, indent=1)
os.replace(tmp, path)
PY
}

first_site() {
  for d in "$ROOT"/sites/*/; do
    [ -f "${d}site_config.json" ] && grep -q '"pulsar_engine"' "${d}site_config.json" && {
      basename "$d"
      return 0
    }
  done
  return 1
}

# The server's shared Sticks engine (Ray 2026-12-07: one engine docker per server; no docker bundles one). A tenant
# docker holds only its own caller key, at /run/secrets/engine_secret (minted by the server agent); the hub, which is
# ours, may instead mount the engine's volume read-only at /sticks-engine. With either, this docker is linked: Pulsar
# calls the engine at STICKS_ENGINE_URL and listens for its calls on the docker network (STICKS_PULSAR_LISTEN), and
# tells it that address (STICKS_PULSAR_ADVERTISE) when a tenant registers. Anything set in the environment wins.
# STICKS_LINK=0 turns this off.
sticks_link() {
  [ "${STICKS_LINK:-1}" = 0 ] && return 0
  if [ -z "${STICKS_ENGINE_SECRET_FILE:-}" ]; then
    if [ -s /run/secrets/engine_secret ]; then
      STICKS_ENGINE_SECRET_FILE=/run/secrets/engine_secret
    else
      STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret
    fi
  fi
  # The engine makes its secret on its first start: wait for it a little when its volume is mounted.
  if [ -d /sticks-engine ]; then
    for _ in $(seq 1 30); do
      [ -s "$STICKS_ENGINE_SECRET_FILE" ] && break
      sleep 2
    done
  fi
  [ -s "$STICKS_ENGINE_SECRET_FILE" ] || return 0
  : "${STICKS_ENGINE_URL:=http://sticks-engine:3100}" "${STICKS_PULSAR_LISTEN:=0.0.0.0:8001}"
  export STICKS_ENGINE_SECRET_FILE STICKS_ENGINE_URL STICKS_PULSAR_LISTEN
}

# One site for every business (PULSAR_MULTI_TENANT, core pulsar.tenancy): serve runs PULSAR_SITE itself instead of
# picking a site by the Host header, because every business address is this one site. By Host the web still answered, but
# the Sticks engine's calls for a business address (<abbr>.<base>) found no site of that name and were refused.
case "$(printf %s "${PULSAR_MULTI_TENANT:-}" | tr 'A-Z' 'a-z')" in
1 | true | yes)
  IGNITION_SITE="${IGNITION_SITE:-${PULSAR_SITE:-}}"
  export IGNITION_SITE
  ;;
esac

cmd="${1:-serve}"
case "$cmd" in
all)
  # The hub's web, job worker and scheduler in ONE container (Ray 2026-12-18: the server runs Postgres, the engine and
  # Pulsar). serve starts first and makes or migrates the site; worker and scheduler start once it answers. If any of
  # the three stops, the others are stopped too and the container exits, so Docker restarts all three together.
  # The scheduler runs under a lock on the shared volume: during a deploy's switch two hub containers run side by side
  # for a moment, and only the one holding the lock runs scheduled jobs, so nothing runs twice.
  shift || true
  "$0" serve "$@" &
  web=$!
  # Asked by the site's own name: with one site for every business, 127.0.0.1 is nobody's address and answers 404.
  until python -c "import os,sys,urllib.request as u; h=os.environ.get('PULSAR_SITE'); sys.exit(0 if u.urlopen(u.Request('http://127.0.0.1:${PULSAR_PORT:-8000}/api/method/ping', headers={'Host': h} if h else {}), timeout=4).status == 200 else 1)" 2>/dev/null; do
    kill -0 "$web" 2>/dev/null || exit 1
    sleep 3
  done
  # worker and scheduler run the hub's own site, as their own containers did (IGNITION_SITE).
  IGNITION_SITE="${IGNITION_SITE:-${PULSAR_SITE:-}}" "$0" worker &
  jobs=$!
  IGNITION_SITE="${IGNITION_SITE:-${PULSAR_SITE:-}}" flock "$ROOT/run/scheduler.lock" "$0" scheduler &
  sched=$!
  trap 'kill "$web" "$jobs" "$sched" 2>/dev/null' TERM INT
  while kill -0 "$web" 2>/dev/null && kill -0 "$jobs" 2>/dev/null && kill -0 "$sched" 2>/dev/null; do sleep 2; done
  echo "pulsar: one of web, worker or scheduler stopped; stopping the others" >&2
  kill "$web" "$jobs" "$sched" 2>/dev/null || true
  wait || true
  exit 1
  ;;
serve | worker | scheduler)
  shift || true
  wait_db
  [ -n "${PULSAR_SITE:-}" ] && make_site "$PULSAR_SITE" && apply_conf_env "$PULSAR_SITE"
  # Every image update may bring new DocTypes or columns (SDK doctype_specs.json): an existing site only got them
  # at new-site, so the hub ran without tables like Error Log. serve migrates its site on each start (worker and
  # scheduler start together and wait on serve's site, so only one runs it). Never drops; a failure is loud, not fatal.
  if [ "$cmd" = serve ] && [ -n "${PULSAR_SITE:-}" ]; then
    ign migrate "$PULSAR_SITE" --engine pulsar || echo "ERROR: ign migrate $PULSAR_SITE failed; new tables or columns are missing" >&2
  fi
  if [ -z "${IGNITION_SITE:-}" ]; then
    until site="$(first_site)"; do sleep 5; done
    # serve with no IGNITION_SITE serves every site by Host header (a shared tenant docker);
    # worker and scheduler run one site
    if [ "$cmd" != serve ]; then
      IGNITION_SITE="$site"
      export IGNITION_SITE
    fi
  fi
  if [ -z "${IGNITION_ADMIN_PASSWORD:-}" ] && [ -z "${IGNITION_API_TOKEN:-}" ]; then
    # a tenant docker that the server agent fills has no env login; serve still needs one, so it gets a
    # random token nobody knows (logins go through the site's stored users, set by new-site)
    IGNITION_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
    export IGNITION_API_TOKEN
  fi
  # The shared Sticks engine (sticks_link above); worker and scheduler call it too (credits, Stick tokens).
  sticks_link
  case "$cmd" in
  serve) exec python -m pulsar.ignition --root "$ROOT" serve --engine pulsar --host 0.0.0.0 --port "${PULSAR_PORT:-8000}" "$@" ;;
  *) exec python -m pulsar.ignition --root "$ROOT" "$cmd" --engine pulsar "$@" ;;
  esac
  ;;
*)
  exec python -m pulsar.ignition --root "$ROOT" "$@"
  ;;
esac
