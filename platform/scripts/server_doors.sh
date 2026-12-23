#!/usr/bin/env bash
# Last step of every deploy (build.yml, deploy-master): are the server's firewall and the block on password guessers on?
# A new server gets both here, the firewall with its safety catch (server_firewall_on.sh). One that was switched off by hand,
# or by the catch, stays off and is named in the log. Everything here is a warning: it never stops a deploy.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "${VPS_SSH:-platform/scripts/vps_ssh.sh}"
warn() { echo "::warning title=Server doors::$*"; }

state=$(RUN doors-state) || { warn "Could not look whether the server's firewall is on." && exit 0; }
of() { awk -v what="$1" '$1 == what { print $2 " " $3 }' <<<"$state"; }

case "$(of firewall)" in
"on yes") RUN firewall-refresh || warn "The firewall is on, but its doors could not be brought up to date." ;;
"new "*) bash "$HERE/server_firewall_on.sh" || warn "The firewall of this new server could not be switched on. The lines above say why." ;;
"on no") warn "The server's firewall should be on and is not. Actions, Server firewall, firewall-on." ;;
*) warn "The server's firewall is off, as it was left. Actions, Server firewall, firewall-on." ;;
esac
case "$(of guess-block)" in
"on yes") echo "password guessers at the server's own login are blocked: yes" ;;
"new "*) RUN guess-block-on || warn "The block on password guessers could not be switched on. The line above says why." ;;
"on no") warn "The block on password guessers should be on and is not. Actions, Server firewall, guess-block-on." ;;
*) warn "The block on password guessers is off, as it was left. Actions, Server firewall, guess-block-on." ;;
esac
exit 0
