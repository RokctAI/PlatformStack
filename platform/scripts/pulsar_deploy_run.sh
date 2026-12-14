#!/usr/bin/env bash
# pulsar-deploy-run: the only root entry point the deploy account uses on the Master VPS.
# Installed as /usr/local/sbin/pulsar-deploy-run (root, 0755) by pulsar_deploy_bootstrap.sh and reached only as
#   sudo -n /usr/local/sbin/pulsar-deploy-run <action> [args]
# (see the sudoers line in pulsar_deploy_bootstrap.sh). Each action is fixed and checks its arguments; an unknown
# action exits 2 before anything runs. Stdin is passed through to actions that take a file or a secret.
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
umask 022

WRAPPER=/usr/local/sbin/pulsar-deploy-run
CONTROL_PLANE=/usr/local/lib/pulsar-deploy/control-plane.sh
ROOT_DIR=/home/frappe/PlatformStack/platform

die() {
  echo "pulsar-deploy-run: $*" >&2
  exit 2
}

[ "$(id -u)" -eq 0 ] || {
  echo "pulsar-deploy-run: must run as root (through sudo)" >&2
  exit 1
}

action=${1:-}
[ $# -gt 0 ] && shift

# Registry login per pull: the GitHub actor as an argument, the token as the first line of stdin.
read_ghcr() {
  [ $# -eq 1 ] || die "$action needs the GitHub actor"
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$ ]] || die "bad GitHub actor name"
  GHCR_ACTOR=$1
  IFS= read -r GHCR_TOKEN || GHCR_TOKEN=
  export GHCR_ACTOR GHCR_TOKEN
}
# docker compose with a login that lasts one call: its own DOCKER_CONFIG, logged out and deleted afterwards.
ghcr_compose() {
  gd=$(mktemp -d) || return 1
  if [ -n "${GHCR_TOKEN:-}" ] && ! printf '%s\n' "$GHCR_TOKEN" | DOCKER_CONFIG="$gd" docker login ghcr.io -u "$GHCR_ACTOR" --password-stdin >/dev/null 2>&1; then
    echo '::error title=Registry login::could not log in to ghcr.io on the Master VPS' >&2
    gr=1
  else
    DOCKER_CONFIG="$gd" docker compose "$@"
    gr=$?
  fi
  DOCKER_CONFIG="$gd" docker logout ghcr.io >/dev/null 2>&1
  rm -rf "$gd"
  return $gr
}
export -f ghcr_compose

# The ingress page cache (rokct-ingress, X-Site-Cache) keeps pages up to 7 days and serves an expired one while it
# refreshes, so after a site deploy it would keep serving the old build's HTML (pointing at JS chunks the new
# container no longer has). Empty it once the new container has had a moment to start (2026-12-13: usesticks.com kept
# old pricing after sticks-web #97 deployed).
purge_site_cache() {
  sleep 8
  docker exec rokct-ingress sh -c 'rm -rf /var/cache/nginx/sites/*' 2>/dev/null || true
}

case "$action" in
# Hash of this wrapper and the control-plane script; the deploy compares it with the repo copy.
version)
  cat "$WRAPPER" "$CONTROL_PLANE" | sha256sum | cut -d' ' -f1
  ;;
prepare-static)
  mkdir -p "$ROOT_DIR/sites/static"
  ;;
# One file the deploy writes whole from stdin (values never printed). Only these names are allowed.
write-env)
  [ $# -eq 1 ] || die "write-env needs one file name"
  case "$1" in
  site-conf.env)
    umask 077
    mkdir -p "$ROOT_DIR" && cat >"$ROOT_DIR/site-conf.env.tmp" && mv "$ROOT_DIR/site-conf.env.tmp" "$ROOT_DIR/site-conf.env"
    ;;
  gateway.env | github-app.env | engine-hub.env)
    umask 077
    cat >"$ROOT_DIR/$1"
    ;;
    # Read-only mail check for the mail-ops workflow. This repo is public, so its run logs are too: every address is
  # masked to its domain (local part becomes ***) and no secret or message body is printed.
  mail-diag)
    mask() { sed -E 's/[A-Za-z0-9._%+=-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})/***@\1/g'; }
    cd "$ROOT_DIR" || exit 1
    id=$(docker compose ps -aq hub-mail 2>/dev/null)
    echo "== hub-mail container"
    [ -n "$id" ] && docker inspect -f 'state={{.State.Status}} started={{.State.StartedAt}} restarts={{.RestartCount}}' "$id" || echo "no hub-mail container"
    echo "== listening on 25/465/587"
    ss -ltnH '( sport = :25 or sport = :465 or sport = :587 )' | awk '{print $4}'
    echo "== firewall"
    (ufw status 2>/dev/null || echo "ufw not present") | grep -E 'Status|25|465|587' || true
    [ -n "$id" ] && [ "$(docker inspect -f '{{.State.Running}}' "$id")" = true ] || exit 0
    echo "== queue size"
    docker exec "$id" exim -bpc
    echo "== routing test per domain (catch-all)"
    for d in juvo.app rokct.ai supacharge.school usesticks.com; do
      printf '%s: ' "$d"
      docker exec "$id" exim -bt "diagnostic-probe@$d" 2>&1 | grep -E 'router =|Unrouteable|undeliverable' | head -1 | mask
    done
    L=/var/log/exim4
    echo "== last 7 days: deliveries, rejects, deferrals"
    docker exec "$id" sh -c "cat $L/mainlog* 2>/dev/null; zcat $L/mainlog*.gz 2>/dev/null" >/tmp/mail-diag.log || true
    printf 'received=%s delivered=%s rejected_rcpt=%s deferred=%s failed=%s\n' "$(grep -c ' <= ' /tmp/mail-diag.log)" "$(grep -c ' => ' /tmp/mail-diag.log)" \
      "$(grep -c 'rejected RCPT' /tmp/mail-diag.log)" "$(grep -c ' == ' /tmp/mail-diag.log)" "$(grep -c ' \*\* ' /tmp/mail-diag.log)"
    echo "== fetola mail to juvo.app"
    grep -i fetola /tmp/mail-diag.log | tail -20 | mask
    echo "== recent RCPT rejects"
    grep 'rejected RCPT' /tmp/mail-diag.log | tail -15 | mask
    echo "== recent failed or deferred forwards"
    grep -E ' (\*\*|==) ' /tmp/mail-diag.log | tail -15 | mask
    echo "== panic log"
    docker exec "$id" sh -c "tail -5 $L/paniclog 2>/dev/null" | mask
    rm -f /tmp/mail-diag.log
    ;;
  # Starts hub-mail only when it is not running; a running one is never touched (recreating it takes email down).
  mail-start)
    cd "$ROOT_DIR" || exit 1
    id=$(docker compose ps -q hub-mail 2>/dev/null)
    if [ -n "$id" ] && [ "$(docker inspect -f '{{.State.Running}}' "$id")" = true ]; then
      echo "hub-mail already running; left alone"
      exit 0
    fi
    id=$(docker compose ps -aq hub-mail 2>/dev/null)
    if [ -n "$id" ]; then docker start "$id"; else docker compose up -d --no-recreate hub-mail; fi
    ;;
  *) die "file not allowed: $1" ;;
  esac
  ;;
# Hub mail, passwords and PLATFORM_DOMAIN/TENANT_DOMAIN into platform/.env, as KEY=VALUE lines on stdin.
merge-hub-env)
  PY=$(
    cat <<'PYEOF'
import os, re, sys
allowed = re.compile(r'^(SMTP_(SERVER|PORT|USERNAME|PASSWORD)|DB_PASSWORD|ADMIN_PASSWORD|ADMIN_EMAIL|PORTABILLING_(URL|USERNAME|PASSWORD)|EMAIL_ENCRYPTION_KEY|SITE_NAME|TENANT_DOMAIN|MONOREPO_PAT|(GOOGLE_OAUTH|MS_GRAPH|QBO|XERO)_CLIENT_(ID|SECRET)|OAUTH_CALLBACK_BASE)$')
p = "/home/frappe/PlatformStack/platform/.env"
new = {}
for l in sys.stdin:
    if "=" not in l:
        continue
    k, v = l.rstrip("\n").split("=", 1)
    if not allowed.match(k):
        sys.stderr.write("merge-hub-env: key not allowed: " + k + "\n")
        sys.exit(2)
    new[k] = v
old = open(p).read().splitlines() if os.path.exists(p) else []
keep = [l for l in old if l.split("=", 1)[0] not in new]
os.umask(0o077)
open(p, "w").write("\n".join(keep + [k + "=" + v for k, v in new.items()]) + "\n")
os.chmod(p, 0o600)
PYEOF
  )
  python3 -c "$PY"
  ;;
extract-platform)
  mkdir -p "$ROOT_DIR" && tar -xz --no-same-owner -C "$ROOT_DIR"
  ;;
extract-sites-env)
  umask 077
  mkdir -p "$ROOT_DIR/sites" && tar -xz --no-same-owner -C "$ROOT_DIR/sites"
  ;;
auth-secrets)
  cd "$ROOT_DIR/sites" && umask 077 && for f in *.env; do
    n=${f%.env}
    [ -s ".auth_secret_$n" ] || openssl rand -base64 32 >".auth_secret_$n"
    grep -q '^AUTH_SECRET=' "$f" || echo "AUTH_SECRET=$(cat ".auth_secret_$n")" >>"$f"
  done
  ;;
# The server agent's registry token, in its own file it can read (not the hub's whole .env). Token on stdin.
write-ghcr-env)
  mkdir -p /etc/rokct && (umask 077 && sed -n '1s/^/MONOREPO_PAT=/p' >/etc/rokct/ghcr.env) &&
    if getent group rokct-agent >/dev/null; then chgrp rokct-agent /etc/rokct/ghcr.env && chmod 0640 /etc/rokct/ghcr.env; fi
  ;;
# A static site: a tarball of the built out/ directory on stdin, swapped in as one move.
static-install)
  [ $# -eq 1 ] || die "static-install needs a site name"
  [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "bad site name"
  s="$ROOT_DIR/sites/static"
  mkdir -p "$s/.new-$1" && tar -xz --no-same-owner -C "$s/.new-$1" && rm -rf "$s/.old-$1" && {
    if [ -d "$s/$1" ]; then mv "$s/$1" "$s/.old-$1"; fi
  } && mv "$s/.new-$1" "$s/$1"
  ;;
# One Next.js site: pull its image and start it.
site-up)
  [ $# -eq 2 ] || die "site-up needs a site name and the GitHub actor"
  [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "bad site name"
  site=$1 && read_ghcr "$2" &&
    cd "$ROOT_DIR" && ghcr_compose --profile sites pull -q "site-$site" && docker compose --profile sites up -d "site-$site" && docker image prune -f >/dev/null &&
    purge_site_cache
  ;;
# Every Next.js site service: pull and start, a failed one is reported and the rest continue.
sites-up)
  read_ghcr "$@" && cd "$ROOT_DIR" && for svc in $(docker compose --profile sites config --services | grep '^site-'); do
    (ghcr_compose --profile sites pull -q "$svc" && docker compose --profile sites up -d "$svc") || echo "::warning title=Sites runner::$svc failed to pull or start"
  done
  docker image prune -f >/dev/null
  purge_site_cache
  ;;
# The hub and engine deploy: the root-owned copy installed from the repo, run from the shipped tree.
control-plane)
  read_ghcr "$@" && cd "$ROOT_DIR" && bash "$CONTROL_PLANE"
  ;;
*) die "unknown action: ${action:-(none)}" ;;
esac
