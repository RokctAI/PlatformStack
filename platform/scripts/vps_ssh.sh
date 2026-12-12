# Sourced by deploy jobs (build.yml deploy-master, deploy-site.yml). Needs SECRET_SSH_KEY, SECRET_SSH_HOST and
# Occultation checked out at overrides/occultation. Sets ENV_FILE, SSH_HOST, SSH_MODE and defines:
#   RUN <action> [args...]  one deploy action on the Master VPS, as root, through the restricted wrapper
#                           /usr/local/sbin/pulsar-deploy-run (stdin passed through). Never prints a secret.
#   ADMIN_RUN "<command>"   a shell command as root over the admin login. Only the bootstrap uses it.
# Two logins. The deploy login is user pulsar with MASTER_VPS_DEPLOY_KEY_B64 (key only, no password). It is
# tried first, and must run the wrapper whose hash matches the repo. If it cannot be used, the admin login
# (MASTER_VPS_USER + MASTER_VPS_PASSWORD, or the admin key) is used with a warning, and the pulsar account
# is bootstrapped over it. Without a deploy key, the admin login is used as before.
DEPLOY_USER=pulsar
WRAPPER=/usr/local/sbin/pulsar-deploy-run
SSH_KEY="$SECRET_SSH_KEY"
SSH_USER=root
SSHPASS=""
SSH_HOST="$SECRET_SSH_HOST"
DEPLOY_KEY_B64=""

# Read from .env/production.env inside checked out overrides/occultation if present
ENV_FILE="overrides/occultation/.env/production.env"
if [ -f "$ENV_FILE" ]; then
  echo "🔍 Scanning $ENV_FILE for Host and SSH Key credentials..."

  FILE_HOST=$(grep -E "^(MASTER_VPS_HOST|CONTROL_VPS_IP|VPS_HOST|VPS_IP)=" "$ENV_FILE" | head -1 | cut -d'=' -f2- | tr -d "'\"\r")
  case "$FILE_HOST" in your_*) FILE_HOST="" ;; esac # template placeholder, not a host
  if [ -n "$FILE_HOST" ]; then
    SSH_HOST="$FILE_HOST"
    echo "✅ Found Host IP in production.env"
  fi

  FILE_KEY=$(grep -E "^(MASTER_VPS_SSH_KEY|CONTROL_VPS_SSH_KEY|VPS_SSH_KEY|SSH_KEY)=" "$ENV_FILE" | head -1 | cut -d'=' -f2- | tr -d "'\"\r")
  # MASTER_VPS_SSH_KEY_B64: the whole key file as one line of base64 (base64 -w0 <keyfile>); wins when set.
  FILE_KEY_B64=$(grep -E "^MASTER_VPS_SSH_KEY_B64=" "$ENV_FILE" | head -1 | cut -d'=' -f2- | tr -d "'\"\r ")
  if [ -n "$FILE_KEY_B64" ]; then
    FILE_KEY=$(printf '%s' "$FILE_KEY_B64" | base64 -d 2>/dev/null || true)
    [ -n "$FILE_KEY" ] || echo "::warning title=Master VPS SSH key::MASTER_VPS_SSH_KEY_B64 is not valid base64."
  fi
  # Only a real private key in the file wins; a placeholder or fingerprint there must
  # not hide a valid MASTER_VPS_SSH_KEY Actions secret.
  if printf '%s' "$FILE_KEY" | grep -q "PRIVATE KEY"; then
    SSH_KEY="$FILE_KEY"
    echo "✅ Found SSH Key in production.env"
  elif [ -n "$FILE_KEY" ]; then
    echo "::warning title=Master VPS SSH key::The SSH key in production.env is not a private key; using the MASTER_VPS_SSH_KEY Actions secret instead."
  fi
  # Admin login: MASTER_VPS_USER (default root) + MASTER_VPS_PASSWORD.
  FILE_USER=$(grep -E "^MASTER_VPS_USER=" "$ENV_FILE" | head -1 | cut -d'=' -f2- | tr -d "'\"\r ")
  [ -n "$FILE_USER" ] && SSH_USER="$FILE_USER"
  SSHPASS=$(grep -E "^MASTER_VPS_PASSWORD=" "$ENV_FILE" | head -1 | cut -d'=' -f2- | sed "s/\r$//; s/^'\(.*\)'$/\1/; s/^\"\(.*\)\"$/\1/")
  export SSHPASS
  [ -n "$SSHPASS" ] && echo "::add-mask::$SSHPASS"
  # Deploy login: the private key for pulsar, one line of base64 (base64 -w0 <keyfile>).
  DEPLOY_KEY_B64=$(grep -E "^MASTER_VPS_DEPLOY_KEY_B64=" "$ENV_FILE" | head -1 | cut -d'=' -f2- | tr -d "'\"\r ")
fi

# --- Honest gate: missing/invalid credentials FAIL the job loudly. ---
# (Never print key or host values here — names only.)
MISSING=""
if [ -z "$SSH_HOST" ]; then
  MISSING="MASTER_VPS_HOST"
fi
if [ -z "$SSH_KEY" ] && [ -z "$SSHPASS" ] && [ -z "$DEPLOY_KEY_B64" ]; then
  MISSING="${MISSING:+$MISSING and }MASTER_VPS_DEPLOY_KEY_B64, MASTER_VPS_SSH_KEY_B64 or MASTER_VPS_PASSWORD"
fi
if [ -n "$MISSING" ]; then
  echo "::error title=Master VPS deploy cannot run::$MISSING not found in Actions secrets or Occultation .env/production.env. Set the missing value(s) so merges to main actually deploy. This job fails RED on purpose until then."
  exit 1
fi

# Host key: trusted on first use, then checked on every deploy.
KH="$GITHUB_WORKSPACE/.vps-known-hosts/master"
mkdir -p "$(dirname "$KH")"
touch "$KH"
if ! ssh-keygen -F "$SSH_HOST" -f "$KH" >/dev/null 2>&1; then
  ssh-keyscan -T 15 -t ed25519,ecdsa,rsa "$SSH_HOST" 2>/dev/null >>"$KH"
  if ! ssh-keygen -F "$SSH_HOST" -f "$KH" >/dev/null 2>&1; then
    echo "::error title=Master VPS host key::Could not read the VPS host key (ssh-keyscan). Is the host reachable on port 22?"
    exit 1
  fi
  echo "🆕 Master VPS host key saved (first deploy to this host); later deploys check it."
fi
HOST_OPTS="-o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KH"

# Admin login, set up on first use: the admin key goes to ~/.ssh/id_rsa, else the password goes to sshpass.
ADMIN_SSH=""
admin_login() {
  [ -n "$ADMIN_SSH" ] && return 0
  if [ -z "$SSH_KEY" ] && [ -z "$SSHPASS" ]; then
    echo "::error title=Master VPS admin login::No admin key or MASTER_VPS_PASSWORD is set, and the deploy key login is not usable. Set MASTER_VPS_PASSWORD or the admin key so the pulsar account can be set up."
    exit 1
  fi
  if [ -n "$SSH_KEY" ]; then
    mkdir -p ~/.ssh
    # Support single-line env-file storage: expand literal \n sequences into newlines.
    printf '%b\n' "$SSH_KEY" >~/.ssh/id_rsa
    chmod 600 ~/.ssh/id_rsa
    if ! grep -q "PRIVATE KEY" ~/.ssh/id_rsa; then
      printf '%s\n' "::error title=Master VPS deploy cannot run::MASTER_VPS_SSH_KEY is not valid private key material (no PEM 'PRIVATE KEY' header found). Store the full private key (multiline, or single-line with \\n escapes) in the Actions secret or in Occultation .env/production.env."
      exit 1
    fi
    if ! ssh-keygen -y -f ~/.ssh/id_rsa >/dev/null 2>&1; then
      echo "::error title=Master VPS deploy cannot run::MASTER_VPS_SSH_KEY is not valid private key material (ssh-keygen could not parse it). Check for truncation, wrong quoting, or a passphrase-protected key."
      exit 1
    fi
    ADMIN_SSH="ssh $HOST_OPTS"
  else
    sudo apt-get install -y -qq sshpass >/dev/null
    ADMIN_SSH="sshpass -e ssh $HOST_OPTS -o PubkeyAuthentication=no"
    echo "🔑 Using password login for the Master VPS"
  fi
}

# Every remote command is one wrapper action (its arguments quoted for the remote shell). Stdin is passed through.
RUN() {
  local q="" a
  for a in "$@"; do q="$q $(printf '%q' "$a")"; done
  if [ "$SSH_MODE" = deploy ]; then
    $DEPLOY_SSH "$DEPLOY_USER@$SSH_HOST" "sudo -n $WRAPPER$q"
  elif [ "$SSH_USER" = root ]; then
    $ADMIN_SSH "$SSH_USER@$SSH_HOST" "$WRAPPER$q"
  else
    $ADMIN_SSH "$SSH_USER@$SSH_HOST" "sudo -n $WRAPPER$q"
  fi
}

ADMIN_RUN() {
  if [ "$SSH_USER" = root ]; then
    $ADMIN_SSH "$SSH_USER@$SSH_HOST" "$1"
  else
    $ADMIN_SSH "$SSH_USER@$SSH_HOST" "sudo -n bash -c $(printf '%q' "$1")"
  fi
}

# Deploy login: the key from MASTER_VPS_DEPLOY_KEY_B64. Usable only if the key parses and the wrapper on the
# server reports the hash of the repo's wrapper and control-plane script (so a stale wrapper is refreshed first).
SSH_MODE=admin
DEPLOY_KEY_FILE=""
if [ -n "$DEPLOY_KEY_B64" ]; then
  DEPLOY_KEY_FILE=$(mktemp)
  chmod 600 "$DEPLOY_KEY_FILE"
  printf '%s' "$DEPLOY_KEY_B64" | base64 -d >"$DEPLOY_KEY_FILE" 2>/dev/null || true
  if ! grep -q "PRIVATE KEY" "$DEPLOY_KEY_FILE" || ! ssh-keygen -y -f "$DEPLOY_KEY_FILE" >/dev/null 2>&1; then
    echo "::warning title=Master VPS deploy key::MASTER_VPS_DEPLOY_KEY_B64 is not a valid private key; using the admin login."
    rm -f "$DEPLOY_KEY_FILE"
    DEPLOY_KEY_FILE=""
  fi
fi
if [ -n "$DEPLOY_KEY_FILE" ]; then
  EXPECTED_VERSION=""
  if [ -f platform/scripts/pulsar_deploy_run.sh ] && [ -f platform/scripts/deploy_master_control_plane.sh ]; then
    EXPECTED_VERSION=$(cat platform/scripts/pulsar_deploy_run.sh platform/scripts/deploy_master_control_plane.sh | sha256sum | cut -d' ' -f1)
  fi
  GOT_VERSION=$(ssh -i "$DEPLOY_KEY_FILE" -o IdentitiesOnly=yes -o BatchMode=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no $HOST_OPTS \
    "$DEPLOY_USER@$SSH_HOST" "sudo -n $WRAPPER version" 2>/dev/null) || GOT_VERSION=""
  if [ -n "$EXPECTED_VERSION" ] && [ "$GOT_VERSION" = "$EXPECTED_VERSION" ]; then
    SSH_MODE=deploy
    echo "🔐 Deploying as $DEPLOY_USER (key login, restricted wrapper)"
  else
    echo "::warning title=Master VPS deploy login::Key login as $DEPLOY_USER is not usable yet (login refused, or the wrapper on the VPS is not the repo version). Deploying over the admin login and refreshing the $DEPLOY_USER account."
  fi
fi

if [ "$SSH_MODE" = deploy ]; then
  DEPLOY_SSH="ssh -i $DEPLOY_KEY_FILE -o IdentitiesOnly=yes -o BatchMode=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no $HOST_OPTS"
else
  admin_login
  # Bootstrap over the admin login, every time it is used (idempotent): the wrapper, control-plane script,
  # sudoers line and the pulsar account, all from the repo. Deploys then run through the wrapper.
  tar -C platform/scripts -cz pulsar_deploy_bootstrap.sh pulsar_deploy_run.sh deploy_master_control_plane.sh pulsar_deploy.pub |
    ADMIN_RUN 'd=$(mktemp -d) && tar -xz -C "$d" && bash "$d/pulsar_deploy_bootstrap.sh" "$d"'
fi
