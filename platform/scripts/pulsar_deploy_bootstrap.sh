#!/usr/bin/env bash
# One-time, idempotent setup of the pulsar account on the Master VPS. Run as root over the admin login by
# vps_ssh.sh, with a directory argument holding pulsar_deploy.pub, pulsar_deploy_run.sh and
# deploy_master_control_plane.sh (the directory is removed on exit). Does:
#   - creates the pulsar user when missing (an existing account of that name is adopted), password locked;
#   - installs its public key with the "restrict" option (no port forwarding, agent forwarding or pty);
#   - installs the wrapper /usr/local/sbin/pulsar-deploy-run and the control-plane script under
#     /usr/local/lib/pulsar-deploy, both root-owned, copied from the repo;
#   - installs the one sudoers line, checked with visudo first.
# It does NOT disable the admin account's password login; that is a later step, after key deploys have worked.
set -euo pipefail

SRC=${1:?usage: pulsar_deploy_bootstrap.sh <dir>}
trap 'rm -rf "$SRC"' EXIT

DEPLOY_USER=pulsar
SUDOERS_LINE='pulsar ALL=(root) NOPASSWD: /usr/local/sbin/pulsar-deploy-run *'
WRAPPER=/usr/local/sbin/pulsar-deploy-run
LIB_DIR=/usr/local/lib/pulsar-deploy

ssh-keygen -l -f "$SRC/pulsar_deploy.pub" >/dev/null

# Create the account only when it is missing. An account made by something else (same name) is adopted as it is:
# its home stays, and only its password lock, its login shell (ssh runs the wrapper through it) and our key line change.
id -u "$DEPLOY_USER" >/dev/null 2>&1 || useradd --create-home --shell /bin/bash "$DEPLOY_USER"
usermod -p '!' "$DEPLOY_USER"
case "$(getent passwd "$DEPLOY_USER" | cut -d: -f7)" in
"" | /bin/false | /usr/bin/false | /sbin/nologin | /usr/sbin/nologin) usermod -s /bin/bash "$DEPLOY_USER" ;;
esac
HOME_DIR=$(getent passwd "$DEPLOY_USER" | cut -d: -f6)
install -d -m 0700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$HOME_DIR/.ssh"
# Our key line is replaced (idempotent); any other key already in authorized_keys is kept.
KEY_BODY=$(awk '{print $2}' "$SRC/pulsar_deploy.pub")
AUTH="$HOME_DIR/.ssh/authorized_keys"
{
  if [ -f "$AUTH" ]; then grep -vF -- "$KEY_BODY" "$AUTH" || true; fi
  printf 'restrict %s\n' "$(head -1 "$SRC/pulsar_deploy.pub")"
} >"$SRC/authorized_keys"
install -m 0600 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$SRC/authorized_keys" "$AUTH"

install -m 0755 -o root -g root "$SRC/pulsar_deploy_run.sh" "$WRAPPER"
install -d -m 0755 -o root -g root "$LIB_DIR"
install -m 0755 -o root -g root "$SRC/deploy_master_control_plane.sh" "$LIB_DIR/control-plane.sh"

printf '%s\n' "$SUDOERS_LINE" >"$SRC/sudoers"
visudo -cf "$SRC/sudoers" >/dev/null
install -m 0440 -o root -g root "$SRC/sudoers" /etc/sudoers.d/pulsar-deploy

echo "pulsar account ready (key login, restricted wrapper)"
