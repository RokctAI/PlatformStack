#!/usr/bin/env bash
# Switch the server's firewall on and keep it only when everything still answers from here (server-firewall.yml).
# Sourced login: platform/scripts/vps_ssh.sh must be loadable from the repo root. Argument: nothing, or close-others.
# Every RUN is a login of its own, so the one after firewall-on proves that a new login gets in.
set -euo pipefail

answers() { timeout 10 bash -c "exec 3<>/dev/tcp/$SSH_HOST/$1" 2>/dev/null; }
. "${VPS_SSH:-platform/scripts/vps_ssh.sh}"
# 25 can't be tried from GitHub, whose own network stops it; the drill does (test_server_firewall.py)
doors() {
  for p in 80 443 587; do
    if answers "$p"; then echo "$p"; fi
  done
}

before=$(doors)
[ -n "$before" ] || {
  echo "::error title=Server firewall::Nothing answers from here before the change; not started."
  exit 1
}
RUN firewall-on "$@"
back() {
  echo "::error title=Server firewall::$1 Switching it off again; if this can't reach the server, it goes off by itself within 5 minutes."
  RUN firewall-off || true
  exit 1
}
after=$(doors)
[ "$after" = "$before" ] || back "A website or mail port stopped answering."
RUN server-check >/tmp/firewall-look || back "A new login does not get in."
grep -qx 'firewall on: yes' /tmp/firewall-look || back "The server says that its firewall is not on."
hub=0
RUN hub-check >/dev/null || hub=$?
[ "$hub" -le 1 ] || back "The hub could not be looked at."
RUN firewall-keep || back "It could not be kept."
echo "our doors that answer from outside: $(paste -sd' ' - <<<"$after")"
