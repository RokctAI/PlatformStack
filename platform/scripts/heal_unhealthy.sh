#!/bin/sh
# Restarts containers that Docker marks unhealthy (Ray 2026-12-19: the front door and every container come back by
# themselves). Docker's restart policy (unless-stopped) brings back a container that crashed, but not one that hangs:
# a hung container keeps running and only shows "unhealthy". Installed by deploy-master as /usr/local/sbin/rokct-heal
# and run every minute by /etc/cron.d/rokct-heal. Uses only the docker CLI already on the host (no new image).
# Logs to /var/log/rokct-heal.log.
# - Leaves a container alone for its first GRACE seconds after it started: a deploy's new hub or engine is checked and
#   rolled back by the deploy itself, and a container just restarted gets time to come up before it is judged again.
# - At most MAX restarts per container in WINDOW seconds. After that it is logged and left: a restart that keeps
#   failing will not fix it, and a restart loop would hide the cause.
# - Only containers whose restart policy is unless-stopped or always (meant to stay up). Label rokct.heal=off opts out.
# - Leaves alone what the running update is replacing (pulsar_deploy_run.sh, "One update at a time", writes whose turn it
#   is), or it could restart the old container of a website while its new one comes. Never longer than LEAVE seconds after
#   that update began, so a slow or stuck one doesn't stop the healing. The front door is never left alone: with it every
#   website is down.
set -u
GRACE=${ROKCT_HEAL_GRACE:-600}
MAX=${ROKCT_HEAL_MAX:-3}
WINDOW=${ROKCT_HEAL_WINDOW:-21600}
LEAVE=${ROKCT_HEAL_LEAVE:-900}
TURNS=${ROKCT_TURNS:-/run/rokct-turns}
STATE=${ROKCT_HEAL_STATE:-/var/lib/rokct-heal}
LOG=${ROKCT_HEAL_LOG:-/var/log/rokct-heal.log}
mkdir -p "$STATE"
# One run at a time: a slow restart must not overlap the next minute's run.
exec 9>"$STATE/.lock"
flock -n 9 || exit 0
log() { echo "$(date -u +%FT%TZ) $*" >>"$LOG"; }
now=$(date +%s)

being_updated() { # <container name>: true while the update that has its turn may be replacing it; says whose turn in $who
  who=
  IFS='|' read -r who began _ 2>/dev/null <"$TURNS/now" || return 1
  case "$began" in '' | *[!0-9]*) return 1 ;; esac
  age=$(($(date +%s) - began))
  [ "$age" -ge 0 ] && [ "$age" -lt "$LEAVE" ] || return 1
  case "$who" in # the names that turn_of gives; any other turn replaces no container
  "the update of website "?*) case "$1" in *"site-${who#the update of website }"-[0-9]*) return 0 ;; esac ;;
  "the update of all websites") case "$1" in *site-*-[0-9]*) return 0 ;; esac ;;
  "the hub update")
    # not a customer's own containers, <name>-app: the hub update doesn't touch them
    case "$1" in *site-*-[0-9]* | *rokct-ingress*) ;; *rokct-* | *-[0-9] | *-[0-9][0-9]) return 0 ;; esac
    ;;
  esac
  return 1
}

for id in $(docker ps -q --filter health=unhealthy); do
  info=$(docker inspect -f '{{.Name}}|{{.HostConfig.RestartPolicy.Name}}|{{.State.StartedAt}}|{{index .Config.Labels "rokct.heal"}}' "$id" 2>/dev/null) || continue
  name=${info%%|*}
  name=${name#/}
  rest=${info#*|}
  policy=${rest%%|*}
  rest=${rest#*|}
  started=${rest%%|*}
  optout=${rest#*|}
  case "$policy" in unless-stopped | always) ;; *) continue ;; esac
  [ "$optout" = off ] && continue
  since=$(date -d "$started" +%s 2>/dev/null) || continue
  [ $((now - since)) -lt "$GRACE" ] && continue
  # Restarts of this container inside the window (one epoch per line), older ones dropped.
  hist="$STATE/$name"
  kept=$(awk -v cut=$((now - WINDOW)) '$1 >= cut' "$hist" 2>/dev/null || true)
  count=$(printf '%s' "$kept" | grep -c . || true)
  if [ "$count" -ge "$MAX" ]; then
    printf '%s\n' "$kept" >"$hist"
    log "$name unhealthy, left alone: already restarted $count times in $((WINDOW / 3600))h"
    continue
  fi
  if being_updated "$name"; then
    log "$name unhealthy, left alone for now: $who is at work"
    continue
  fi
  if docker restart -t 20 "$id" >/dev/null 2>&1; then
    log "$name was unhealthy: restarted"
  else
    log "$name was unhealthy: restart failed"
  fi
  {
    [ -n "$kept" ] && printf '%s\n' "$kept"
    echo "$now"
  } >"$hist"
done
exit 0
