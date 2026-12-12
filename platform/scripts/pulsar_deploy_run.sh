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
  *) die "file not allowed: $1" ;;
  esac
  ;;
# Hub mail, passwords and PLATFORM_DOMAIN/TENANT_DOMAIN into platform/.env, as KEY=VALUE lines on stdin.
merge-hub-env)
  PY=$(
    cat <<'PYEOF'
import os, re, sys
allowed = re.compile(r'^(SMTP_(SERVER|PORT|USERNAME|PASSWORD)|DB_PASSWORD|ADMIN_PASSWORD|ADMIN_EMAIL|PORTABILLING_(URL|USERNAME|PASSWORD)|EMAIL_ENCRYPTION_KEY|SITE_NAME|TENANT_DOMAIN|MONOREPO_PAT)$')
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
ghcr-login)
  [ $# -eq 1 ] || die "ghcr-login needs the GitHub actor"
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}$ ]] || die "bad GitHub actor name"
  docker login ghcr.io -u "$1" --password-stdin >/dev/null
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
  [ $# -eq 1 ] || die "site-up needs a site name"
  [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "bad site name"
  cd "$ROOT_DIR" && docker compose --profile sites pull -q "site-$1" && docker compose --profile sites up -d "site-$1" && docker image prune -f >/dev/null
  ;;
# Every Next.js site service: pull and start, a failed one is reported and the rest continue.
sites-up)
  cd "$ROOT_DIR" && for svc in $(docker compose --profile sites config --services | grep '^site-'); do
    (docker compose --profile sites pull -q "$svc" && docker compose --profile sites up -d "$svc") || echo "::warning title=Sites runner::$svc failed to pull or start"
  done
  docker image prune -f >/dev/null
  ;;
# The hub and engine deploy: the root-owned copy installed from the repo, run from the shipped tree.
control-plane)
  cd "$ROOT_DIR" && bash "$CONTROL_PLANE"
  ;;
*) die "unknown action: ${action:-(none)}" ;;
esac
