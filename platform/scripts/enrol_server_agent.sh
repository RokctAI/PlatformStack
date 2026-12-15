#!/usr/bin/env bash
# One-command enrolment of the Master VPS with the control hub. Run as root on the VPS:
#   sudo bash /home/frappe/PlatformStack/platform/scripts/enrol_server_agent.sh
# It asks for a System Manager API key and secret of the control hub (the secret is typed hidden), issues a
# one-time enrolment token for this server through control:server_issue_enrolment_token, writes
# /etc/rokct/server-agent-enrol.env (0600), installs the agent (install_server_agent.sh), restarts it, and
# prints read-only checks. The token is never printed. After the agent has enrolled, the token file is removed.
#
# Env overrides: HUB_URL (default https://platform.usesticks.com, the control site per fix_control_plane_settings.py)
# and SERVER_NAME (default: this host's name; the hub records the server under this name).
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "enrol_server_agent: run with sudo" >&2
  exit 2
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
HUB_URL="${HUB_URL:-https://platform.usesticks.com}"
SERVER_NAME="${SERVER_NAME:-$(hostname)}"
ENROL_ENV=/etc/rokct/server-agent-enrol.env
STATE=/var/lib/rokct-agent/state.json

if grep -q server_id "$STATE" 2>/dev/null && systemctl is-active --quiet rokct-server-agent; then
  echo "enrol_server_agent: already enrolled and running; no new token issued"
else
  read -r -p "Hub System Manager API key: " HUB_KEY
  read -r -s -p "Hub System Manager API secret: " HUB_SECRET
  echo
  HUB_URL="$HUB_URL" SERVER_NAME="$SERVER_NAME" HUB_KEY="$HUB_KEY" HUB_SECRET="$HUB_SECRET" ENROL_ENV="$ENROL_ENV" \
    python3 -I - <<'PY'
import json, os, urllib.error, urllib.request

hub = os.environ["HUB_URL"].rstrip("/")
body = json.dumps({"cmd": "control:server_issue_enrolment_token",
                   "payload": {"server": os.environ["SERVER_NAME"], "expires_hours": 24}}).encode()
req = urllib.request.Request(hub + "/api/v1/method/rokct.platform.api", body, {
    "Content-Type": "application/json",
    "Authorization": "token %s:%s" % (os.environ["HUB_KEY"], os.environ["HUB_SECRET"]),
})
try:
    raw = urllib.request.urlopen(req, timeout=60).read()
except urllib.error.HTTPError as e:
    raise SystemExit("enrol_server_agent: the hub refused the token request (HTTP %s). Check the API key and secret "
                     "belong to a System Manager on the control hub." % e.code)
reply = json.loads(raw)
reply = reply.get("message", reply) if isinstance(reply, dict) else {}
token = reply.get("enrolment_token")
if not token:
    raise SystemExit("enrol_server_agent: the hub reply had no enrolment token")
path = os.environ["ENROL_ENV"]
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("HUB_URL=%s\nENROLMENT_TOKEN=%s\n" % (hub, token))
os.chmod(path, 0o600)
print("enrol_server_agent: enrolment file written for server %s (token not shown)" % reply.get("server"))

# Placement reads a Hosting Server record: make sure this host has one, with a cap of 2 tenant dockers.
body = json.dumps({"cmd": "control:server_ensure_hosting_server",
                   "payload": {"name": os.environ["SERVER_NAME"], "max_dockers": 2}}).encode()
req = urllib.request.Request(hub + "/api/v1/method/rokct.platform.api", body, {
    "Content-Type": "application/json",
    "Authorization": "token %s:%s" % (os.environ["HUB_KEY"], os.environ["HUB_SECRET"]),
})
try:
    reply = json.loads(urllib.request.urlopen(req, timeout=60).read())
    reply = reply.get("message", reply) if isinstance(reply, dict) else {}
    print("enrol_server_agent: Hosting Server %s %s, max_dockers %s" % (
        reply.get("name"), "created" if reply.get("created") else "confirmed", reply.get("max_dockers")))
except urllib.error.HTTPError as e:
    raise SystemExit("enrol_server_agent: the hub refused the Hosting Server step (HTTP %s)" % e.code)
PY
  unset HUB_KEY HUB_SECRET
  bash "$HERE/install_server_agent.sh"
  sleep 5
  if grep -q server_id "$STATE" 2>/dev/null; then
    rm -f "$ENROL_ENV"
    echo "enrol_server_agent: enrolled; the single-use token file was removed"
  else
    echo "enrol_server_agent: not enrolled yet; keeping $ENROL_ENV so the agent can retry. Check the journal below."
  fi
fi

systemctl restart rokct-server-agent
echo
echo "--- read-only checks ---"
systemctl is-active rokct-server-agent || true
journalctl -u rokct-server-agent --no-pager -n 30 || true
echo "tokens left in the agent config (0 means scrubbed):"
grep -c enrolment_token /etc/rokct/server-agent.json 2>/dev/null || echo "no agent config yet"
echo
