#!/usr/bin/env bash
# The server makes its own room and says so (Ray 2026-12-27: "You might not be there when server fill up"). Nobody has to
# look: rokct-room.timer runs this every ten minutes.
#   make_room.sh        fuller than ROOM_WARN_PERCENT: the hub's admin gets one email. Fuller than ROOM_ACT_PERCENT: it
#                       makes room, the cheapest and safest first, and stops as soon as ROOM_DOWN_TO_PERCENT is reached:
#                         1. what is left of building images (it is made anew when needed)
#                         2. images that no container uses, long logs (scripts/daily_clean.sh; the way back for a day stays)
#                         3. the oldest photos and files, to cold storage (cold.py), only with COLD_MOVE=yes
#                       Then one email says what it did, or that it could not get far enough.
#   make_room.sh look   for "Hub check" and each deploy, whose logs are public: yes/no and percents. Exits 1 when it needs
#                       a look.
# It never deletes a business's data, a database, a backup, a volume or a container. Messages stay on the server: they are
# small (agent queue, "old messages to cold storage").
# Settings in /etc/rokct/room.env, from Occultation production.env (install.sh): ROOM (on; warn: only the emails; off),
# ROOM_WARN_PERCENT (75), ROOM_ACT_PERCENT (85), ROOM_DOWN_TO_PERCENT (75), COLD_MOVE (no).
set -Eeuo pipefail
umask 077
LC_ALL=C
export LC_ALL
SETTINGS=${ROKCT_ROOM_ENV:-/etc/rokct/room.env}
STATE=${ROKCT_ROOM_STATE:-/var/lib/rokct-room}
DISK=${ROKCT_ROOM_DISK:-/var/lib/docker}
CLEAN=${ROKCT_ROOM_CLEAN:-/etc/cron.daily/rokct-docker-clean}
LOCK=${ROKCT_DEPLOY_LOCK:-/run/rokct-deploy.lock}
TURNS=${ROKCT_TURNS:-/run/rokct-turns}
COLD=${ROKCT_COLD_CONTAINER:-rokct-cold}
HUB_APP_PREFIX=platform-app-
AGAIN=3       # days before the same thing is emailed again
AGAIN_STUCK=1 # and when it could not make enough room
REST=3600     # seconds between two tries at making room, unless it is really tight
TIGHT=95

log() { printf 'rokct-room: %s\n' "$*"; }
setting() { # <name> <default>
  local v
  v=$(grep -m1 "^$1=" "$SETTINGS" 2>/dev/null | cut -d= -f2- | tr -d '\r" ') || true
  printf '%s' "${v:-$2}"
}
percent() { # <name> <default>: a wrong number is the default, never no watch at all
  local v
  v=$(setting "$1" "$2")
  if [[ "$v" =~ ^[0-9]{1,2}$ ]] && [ "$v" -ge 30 ]; then echo "$v"; else echo "$2"; fi
}
ROOM=$(setting ROOM on)
case "$ROOM" in on | warn | off) ;; *) ROOM=on ;; esac
WARN=$(percent ROOM_WARN_PERCENT 75)
ACT=$(percent ROOM_ACT_PERCENT 85)
DOWN=$(percent ROOM_DOWN_TO_PERCENT 75)
[ "$ACT" -gt "$WARN" ] || ACT=$((WARN + 10 > 95 ? 95 : WARN + 10))
[ "$DOWN" -lt "$ACT" ] || DOWN=$((ACT - 5))

NOW=$(date +%s)
mkdir -p -m 0700 "$STATE"
measure() { # FULL (percent, of the space or of the number of files), USED, FREE (bytes)
  local files
  read -r USED FREE FULL files < <(df -B1 --output=used,avail,pcent,ipcent "$DISK" | tail -1 | tr -d '%') || return 1
  [[ "$USED$FREE$FULL" =~ ^[0-9]+$ ]] || return 1
  # a disk can be out of files with bytes left
  if [[ "$files" =~ ^[0-9]+$ ]] && [ "$files" -gt "$FULL" ]; then FULL=$files; fi
}
gb() { awk -v b="$1" 'BEGIN { printf "%.1f", b / 1e9 }'; }
kept() { cat "$STATE/$1" 2>/dev/null || true; }
age_of() { # <file> -> seconds since the time in it; nothing when there is none
  local at
  at=$(head -n 1 "$STATE/$1" 2>/dev/null) || return 0
  [[ "$at" =~ ^[0-9]{9,11}$ ]] || return 0
  echo $((at < NOW ? NOW - at : 0))
}

measure || {
  log "the disk can't be read"
  exit 1
}

if [ "$*" = look ]; then
  rc=0
  echo "disk: $FULL percent full"
  last=$(age_of looked)
  echo "the server watches its own disk: $([ "$ROOM" = off ] && echo "no, switched off" || echo yes)"
  if [ "$ROOM" != off ] && [ -n "$(age_of installed)" ] && [ "$(age_of installed)" -gt 3600 ] && [ "${last:-999999}" -gt 3600 ]; then
    echo "it looked in the last hour: no"
    rc=1
  fi
  away=no
  if [ "$(docker inspect -f '{{.State.Running}}' "$COLD" 2>/dev/null)" = true ]; then
    echo "cold storage answers: $(timeout 60 docker exec "$COLD" python3 /room/cold.py try >/dev/null 2>&1 && echo yes || echo no)"
    away=$(setting COLD_MOVE no)
  fi
  echo "old photos and files may move to cold storage: $away"
  [ "$FULL" -lt "$ACT" ] || rc=1
  [ "$(kept missing)" = "" ] || {
    echo "a file is missing in cold storage: yes"
    rc=1
  }
  echo "needs a look: $([ $rc -eq 0 ] && echo nothing || echo the disk)"
  exit $rc
fi
[ $# -eq 0 ] || {
  log "takes nothing, or look"
  exit 2
}
[ "$ROOM" != off ] || exit 0

exec 8>"$STATE/lock"
flock -n 8 || exit 0 # the run before is still at work
echo "$NOW" >"$STATE/looked" 2>/dev/null || true

# One line a day, for how fast it grows; two months of them.
today=$(date +%F)
if ! grep -q "^$today " "$STATE/days" 2>/dev/null; then
  { { tail -n 60 "$STATE/days" 2>/dev/null || true; } && echo "$today $NOW $USED"; } >"$STATE/days.new" && mv "$STATE/days.new" "$STATE/days" || true
fi 2>/dev/null
pace() { # "At the pace of the last weeks it is full in about N days." when that can be told
  awk -v now="$NOW" -v used="$USED" -v free="$FREE" '
    now - $2 >= 6 * 86400 && now - $2 <= 30 * 86400 && !at { at = $2; was = $3 }
    END { if (at && used > was) { days = free / ((used - was) / ((now - at) / 86400)); if (days < 1000) printf "At the pace of the last weeks it is full in about %d days. ", days } }' \
    "$STATE/days" 2>/dev/null || true
}
size_of() { # <volume> [folder in it] -> GB
  local at
  at=$(docker volume inspect -f '{{.Mountpoint}}' "$1" 2>/dev/null) || return 0
  [ -d "$at/${2:-}" ] || return 0
  gb "$(timeout 300 nice -n 19 du -sxB1 "$at/${2:-}" 2>/dev/null | cut -f1)"
}
fills() { # what takes the room, for the email
  local images
  images=$(docker system df --format '{{.Type}}: {{.Size}}' 2>/dev/null | grep -E '^(Images|Build Cache)' | tr '\n' ',' | sed 's/,$//; s/,/, /g') || images=
  printf 'What takes the room: %s, chat photos and files %s GB, the hub and its files %s GB, the folders Sticks work in %s GB, databases %s GB. ' \
    "${images:-images not known}" "$(size_of sticks-engine_sticks-engine-data artifacts)" "$(size_of platform_pulsar-hub-data)" \
    "$(size_of sticks-engine_sticks-engine-data home)" "$(size_of platform_control-db-data)"
}

tell() { # <kind> <days before it is said again> <title> <words>
  local hub last
  last=$(age_of "told-$1")
  if [ -n "$last" ] && [ "$last" -lt $(($2 * 86400 - 1800)) ]; then return 0; fi
  hub=$(docker ps --filter "name=^$HUB_APP_PREFIX" --format '{{.Names}}' 2>/dev/null | head -1) || hub=
  if [ -n "$hub" ] && timeout 120 docker exec -i -u pulsar "$hub" python - "$1" "$3" "$4" <<'PY'; then
import os, sys
from pulsar import db, error_capture
from pulsar.ignition import pulsar_api

env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
url = pulsar_api.db_url(os.environ.get("IGNITION_ROOT", "/srv/pulsar"), env)
error_capture.tell_person(pulsar_api.make_registry(db.connect(url)).store, "server room " + sys.argv[1], sys.argv[2],
                          sys.argv[3], where="platform/room")
PY
    echo "$NOW" >"$STATE/told-$1" 2>/dev/null || true
    rm -f "$STATE/untold-$1"
    log "told the hub's admin: $1"
  else
    printf '%s\n' "$2" "$3" "$4" >"$STATE/untold-$1" 2>/dev/null || true
    log "the hub's admin could not be told; the next look tries again" # ten minutes from now
  fi
}
# What could not be told, an update restarted the hub for example, also when the disk has room again by now.
for f in "$STATE"/untold-*; do
  [ -s "$f" ] || continue
  mapfile -t said <"$f"
  tell "${f##*/untold-}" "${said[0]}" "${said[1]}" "${said[2]}"
done

# Once a week: is everything that went away still there?
if [ "$(docker inspect -f '{{.State.Running}}' "$COLD" 2>/dev/null)" = true ]; then
  last=$(age_of checked)
  if [ -z "$last" ] || [ "$last" -gt $((7 * 86400)) ]; then
    if said=$(timeout 3000 docker exec "$COLD" python3 /room/cold.py check 2>/dev/null); then
      echo "$NOW" >"$STATE/checked"
      rm -f "$STATE/missing"
    elif grep -q '"missing": [1-9]' <<<"$said"; then
      echo "$NOW" >"$STATE/checked"
      echo yes >"$STATE/missing"
      tell missing "$AGAIN" "A file is missing in cold storage" "$(sed 's/.*"missing": \([0-9]*\).*/\1/' <<<"$said") of the old photos and files that the server moved to cold storage can't be found there. A copy from before the move may still be in the nightly backups, so somebody who looks after the server should look at it today."
    fi # an answer that never came is no lost file; the next look asks again
  fi
fi

if [ "$FULL" -lt "$WARN" ]; then
  # Five percent under it, so that a disk just at the line doesn't write every day.
  [ "$FULL" -ge $((WARN - 5)) ] || rm -f "$STATE"/told-warn "$STATE"/told-room "$STATE"/told-stuck
  exit 0
fi
if [ "$FULL" -lt "$ACT" ] || [ "$ROOM" = warn ]; then
  if [ "$ROOM" = warn ]; then
    then_="It makes no room by itself, because that is switched off (ROOM=warn). "
  else
    then_="Nothing needs doing now: at $ACT percent it starts to make room by itself. "
  fi
  tell warn "$AGAIN" "The server's disk is $FULL percent full" \
    "The server's disk is $FULL percent full, $(gb "$FREE") GB is free. $then_$(pace)$(fills)"
  exit 0
fi

last=$(age_of tried)
if [ -n "$last" ] && [ "$last" -lt "$REST" ] && [ "$FULL" -lt "$TIGHT" ]; then exit 0; fi
echo "$NOW" >"$STATE/tried" 2>/dev/null || true
was=$FULL free_was=$FREE did=() why=
log "the disk is $FULL percent full: making room"
fits() { measure && [ "$FULL" -le "$DOWN" ]; }

# 1 and 2 in turn with the updates, as the daily clean-up does: an update's new image belongs to no container yet.
clean() { # <images and logs too: yes|no>
  mkdir -p -m 0700 "$TURNS"
  # shellcheck disable=SC2016 # read by the inner shell
  flock -E 75 -o -w 300 "$LOCK" timeout --kill-after=60 1200 bash -c '
    echo "making room on the disk|$(date +%s)|1200" >"$1/now"
    trap '\''rm -f "$1/now"'\'' EXIT
    docker builder prune -af >/dev/null 2>&1 || true
    [ "$2" = no ] || ROKCT_TURN=held ROKCT_KEEP_PREVIOUS=yes "$3" || true' clean "$TURNS" "$1" "$CLEAN" 8>&-
}
for step in no yes; do
  fits && break
  before=$FREE rc=0
  clean "$step" || rc=$?
  if [ $rc -eq 75 ]; then
    why="an update was running, so old images were left alone for now. "
    break
  fi
  measure || true
  [ "$FREE" -le $((before + (USED + FREE) / 1000)) ] ||
    did+=("$([ "$step" = no ] && echo "leftovers of updates" || echo "images nobody uses") ($(gb $((FREE - before))) GB)")
done

# 3. The oldest photos and files.
if ! fits; then
  if [ "$(setting COLD_MOVE no)" != yes ]; then
    why+="Old photos and files stay, because moving them to cold storage is not switched on yet. "
  elif [ "$(docker inspect -f '{{.State.Running}}' "$COLD" 2>/dev/null)" != true ]; then
    why+="Old photos and files stay, because cold storage is not running. "
  else
    want=$(((USED + FREE) / 100 * (FULL - DOWN) + 1))
    said=$(timeout 7200 docker exec "$COLD" python3 /room/cold.py move --bytes "$want" --apply 2>/dev/null) || true
    n=$(sed -n 's/.*"moved": \([0-9]*\).*/\1/p' <<<"$said")
    b=$(sed -n 's/.*"moved_bytes": \([0-9]*\).*/\1/p' <<<"$said")
    stop=$(sed -n 's/.*"stopped": "\([^"]*\)".*/\1/p' <<<"$said")
    [ "${n:-0}" -eq 0 ] || did+=("$n old photos and files moved to cold storage ($(gb "$b") GB), they still open")
    if [ -z "$n" ]; then why+="Cold storage gave no answer. "; elif [ -n "$stop" ]; then why+="Moving stopped: $stop. "; fi
  fi
fi

measure || true
list=$(printf '%s; ' "${did[@]:-nothing that could go}")
list=${list%; }
log "from $was to $FULL percent: $list"
if [ "$FULL" -ge "$ACT" ]; then
  tell stuck "$AGAIN_STUCK" "The server's disk is $FULL percent full and needs you" \
    "The server's disk is $FULL percent full, only $(gb "$FREE") GB is free, and the server can't make enough room by itself. Taken away: $list. $why$(pace)It needs a larger disk, or something has to go. Nothing of a business was deleted. $(fills)"
else
  rm -f "$STATE/told-stuck"
  [ "$FREE" -le $((free_was + (USED + FREE) / 1000)) ] || tell room 1 "The server made room on its disk" \
    "The server's disk was $was percent full, so it made room by itself. It is $FULL percent full now, $(gb "$FREE") GB is free. Taken away: $list. ${why}Nothing of a business was deleted. $(pace)"
fi
