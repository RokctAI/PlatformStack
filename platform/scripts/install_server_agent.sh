#!/usr/bin/env bash
# Installs or upgrades the ROKCT server agent (RokctAI/hardware hosting/server_agent) on the Master VPS.
# Called from deploy_master_control_plane.sh. Without this, rokct-server-agent is never installed, the hub
# has no server to place tenants on, and sign-up ends in "No Capacity".
#
# First install needs /etc/rokct/server-agent-enrol.env (root, 0600), with two lines:
#   HUB_URL=https://<control hub base URL>
#   ENROLMENT_TOKEN=<one-time token from control:server_issue_enrolment_token>
# The agent scrubs the token from its config after it enrols. Without that file and with no agent installed,
# this step only prints a notice and exits 0, so the deploy carries on. Values are never printed.
# Once installed, every deploy upgrades the agent code in place and keeps its state and config.
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "install_server_agent: must run as root" >&2
  exit 2
fi

UNIT=rokct-server-agent.service
ENROL_ENV=/etc/rokct/server-agent-enrol.env
GHCR_ENV=/etc/rokct/ghcr.env
HARDWARE_REPO=https://github.com/RokctAI/hardware.git
HARDWARE_REF="${SERVER_AGENT_HARDWARE_REF:-main}"

installed=no
if systemctl list-unit-files "$UNIT" 2>/dev/null | grep -q "^$UNIT"; then
  installed=yes
fi

if [ "$installed" = no ] && [ ! -f "$ENROL_ENV" ]; then
  echo "install_server_agent: $UNIT is not installed and $ENROL_ENV is missing; skipping (see the script header)"
  exit 0
fi

if [ ! -f "$GHCR_ENV" ]; then
  echo "install_server_agent: $GHCR_ENV is missing, so the agent cannot clone RokctAI/hardware" >&2
  exit 1
fi
GIT_TOKEN=$(sed -n 's/^MONOREPO_PAT=//p' "$GHCR_ENV" | head -1)
if [ -z "$GIT_TOKEN" ]; then
  echo "install_server_agent: MONOREPO_PAT is not set in $GHCR_ENV" >&2
  exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git -c "http.extraHeader=Authorization: Basic $(printf 'x-access-token:%s' "$GIT_TOKEN" | base64 -w0)" \
  clone -q --depth 1 --branch "$HARDWARE_REF" "$HARDWARE_REPO" "$work/hardware"
unset GIT_TOKEN

if [ "$installed" = yes ]; then
  echo "install_server_agent: upgrading $UNIT from RokctAI/hardware@$HARDWARE_REF (state and config kept)"
  bash "$work/hardware/hosting/server_agent/install.sh"
else
  # shellcheck disable=SC1090
  . "$ENROL_ENV"
  if [ -z "${HUB_URL:-}" ] || [ -z "${ENROLMENT_TOKEN:-}" ]; then
    echo "install_server_agent: $ENROL_ENV must set HUB_URL and ENROLMENT_TOKEN" >&2
    exit 1
  fi
  echo "install_server_agent: installing $UNIT from RokctAI/hardware@$HARDWARE_REF"
  bash "$work/hardware/hosting/server_agent/install.sh" --hub-url "$HUB_URL" \
    --enrolment-token "$ENROLMENT_TOKEN" --server-id "$(hostname)"
  unset ENROLMENT_TOKEN
fi

systemctl is-active --quiet "$UNIT" && echo "install_server_agent: $UNIT is running" || {
  echo "install_server_agent: $UNIT is not active; check journalctl -u $UNIT" >&2
  exit 1
}
