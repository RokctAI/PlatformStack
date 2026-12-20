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
set -u
GRACE=${ROKCT_HEAL_GRACE:-600}
MAX=${ROKCT_HEAL_MAX:-3}
WINDOW=${ROKCT_HEAL_WINDOW:-21600}
STATE=${ROKCT_HEAL_STATE:-/var/lib/rokct-heal}
LOG=${ROKCT_HEAL_LOG:-/var/log/rokct-heal.log}
mkdir -p "$STATE"
# One run at a time: a slow restart must not overlap the next minute's run.
exec 9>"$STATE/.lock"
flock -n 9 || exit 0
log() { echo "$(date -u +%FT%TZ) $*" >>"$LOG"; }
now=$(date +%s)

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
