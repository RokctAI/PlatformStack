#!/usr/bin/env bash
# Puts the whole server to rest before it is moved, so that its last copy holds everything and nothing new comes in after it
# (agent queue item 1147). The whole way, for somebody who has never done it, is in MOVE.md beside this file. Runs as root,
# by pulsar-deploy-run, which the "Move the server" workflow calls:
#   rest.sh look    does it rest, and could it? Changes nothing
#   rest.sh rest    stops everything but our Postgres, makes one more copy (backup.sh) and opens it again (restore_test.sh)
#   rest.sh wake    the way back: starts again what rest stopped
# Nothing is deleted by any of them. Containers that were stopped stay stopped when the server restarts, the backup's timers
# are off, and no update touches the server (pulsar_deploy_run.sh not_on_a_resting_server) until wake: an old server that
# went on beside the new one would answer people, send reminders and replace the new one's copies.
# rest can be run again after a fault or a lost connection: what is stopped stays so, and the copy is made once more.
# The repo is public and so are its run logs: counts, a day and fixed words only. The rest is in LOG, root only.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"

DB=platform-db-1
LIST=$RESTING.containers
LOG=${ROKCT_REST_LOG:-/var/log/rokct-rest.log}
MAIL_WAIT=${ROKCT_REST_MAIL_WAIT:-120}
GRACE=${ROKCT_REST_GRACE:-120} # seconds for a program to finish what it is doing
SAYS=${ROKCT_REST_SAYS:-30}
TIMERS=(rokct-backup.timer rokct-backup-restore-test.timer rokct-backup-look.timer)

say() { echo "rest: $*"; }
stop() {
  echo "::error title=Move the server::$*" >&2
  exit 1
}
trap 'echo "::error title=Move the server::stopped at line $LINENO; the rest is in $LOG on the server. Run rest again, or wake" >&2' ERR

case "${1:-}" in look | rest | wake) mode=$1 ;; *) stop "use look, rest or wake" ;; esac
docker info >/dev/null 2>&1 || stop "Docker does not answer on this server"
phase=$(sed -n 's/^phase=//p' "$RESTING" 2>/dev/null | tail -1) || phase=
running() { docker ps --format '{{.Names}}' | grep -vxF "$DB" || true; }
count() { grep -c . <<<"$1" || true; }
mails() { # how many mails wait to go out; nothing when the mail server doesn't say
  local id n
  id=$(docker ps -q --filter label=com.docker.compose.service=hub-mail | head -1)
  [ -n "$id" ] || return 0
  n=$(timeout 20 docker exec "$id" exim -bpc 2>/dev/null) || return 0
  [[ "$n" =~ ^[0-9]+$ ]] && echo "$n" || true
}
set_phase() {
  mkdir -p "$(dirname "$RESTING")"
  printf 'phase=%s\nat=%s\n' "$1" "$(date +%s)" >"$RESTING.tmp" && mv "$RESTING.tmp" "$RESTING"
}

if [ "$mode" = look ]; then
  ready=yes
  echo "this server rests: $(case "$phase" in '') echo no ;; resting) echo yes ;; *) echo "halfway: run rest again, or wake" ;; esac)"
  echo "programs that run, besides the database: $(count "$(running)")"
  echo "mails that wait to go out: $(n=$(mails) && echo "${n:-not known}")"
  if [ -z "$(env_value BACKUP_PASSPHRASE)" ]; then ready=no && echo "copies go to GitHub, locked: no"; else echo "copies go to GitHub, locked: yes"; fi
  [ "$(docker inspect -f '{{.State.Running}}' "$DB" 2>/dev/null)" = true ] || { ready=no && echo "the database runs: no"; }
  echo "it could rest and make its last copy: $ready"
  exit 0
fi

: >>"$LOG"
chmod 600 "$LOG"
# Never in the middle of an update, and none starts in between. backup.sh takes the same turn itself, so it is given back before.
mkdir -p -m 0700 "$TURNS"
exec 8>>"$TURN_LOCK"
flock -w "${ROKCT_REST_WAITS:-900}" 8 || stop "an update or a backup is still running; nothing changed. Try again later"

if [ "$mode" = wake ]; then
  [ -n "$phase" ] || stop "this server doesn't rest; nothing changed"
  bad=0
  while read -r name; do # the last that was stopped comes first: what answers people comes last
    [ -z "$name" ] || docker start "$name" >>"$LOG" 2>&1 8>&- || bad=$((bad + 1))
  done < <(tac "$LIST" 2>/dev/null)
  systemctl enable --now "${TIMERS[@]}" >>"$LOG" 2>&1 8>&- || say "the backup's timers did not start: run \"Nightly backup\", set up and back up now"
  [ $bad -eq 0 ] || stop "$bad programs did not start; the others run. Run wake again"
  rm -f "$RESTING" "$LIST"
  say "DONE. This server is awake: $(count "$(running)") programs run. Look at it with \"Hub check\" and \"Sign-in check\""
  exit 0
fi

# --- rest
load_secrets >/dev/null
[ "$OFFSITE" = yes ] || stop "BACKUP_PASSPHRASE is empty, so a copy would stay on this server; nothing changed"
[ "$(docker inspect -f '{{.State.Running}}' "$DB" 2>/dev/null)" = true ] || stop "the database does not run; nothing changed"
if [ "$phase" != resting ]; then
  # The list is written once: a second try finds fewer that run, and wake has to start all of them.
  if [ -z "$phase" ]; then
    mkdir -p "$(dirname "$LIST")"
    now=$(running)
    { grep -x 'rokct-ingress' <<<"$now" || true; } >"$LIST.tmp"
    { grep -vx 'rokct-ingress' <<<"$now" | grep -v 'hub-mail' || true; } >>"$LIST.tmp"
    { grep 'hub-mail' <<<"$now" || true; } >>"$LIST.tmp"
    mv "$LIST.tmp" "$LIST"
  fi
  set_phase stopping
  systemctl disable --now "${TIMERS[@]}" >>"$LOG" 2>&1 8>&- || true
  say "stopping $(grep -c . "$LIST") programs. From now on nobody reaches the websites, the app or the Sticks"
  # the front door first, so that nothing new comes in, and mail last
  while read -r name; do
    [ -n "$name" ] || continue
    if [[ "$name" == *hub-mail* ]]; then
      for ((i = 0; i < MAIL_WAIT; i += 5)); do
        n=$(mails)
        [ "${n:-0}" -gt 0 ] || break
        sleep 5
      done
      n=$(mails)
      say "mails that could not go out yet and stay on this server: ${n:-not known}"
    fi
    docker stop -t "$GRACE" "$name" >>"$LOG" 2>&1 8>&- || true
  done <"$LIST"
  left=$(running)
  [ -z "$left" ] || stop "$(count "$left") programs did not stop or came back. Run rest again, or wake"
  set_phase resting
fi
[ -z "$(running)" ] || stop "something runs beside the database again. Run wake, then rest"
say "everything is stopped, only the database runs"
exec 8>&-

# Apart from this connection, so a line that drops ends the words and not the work.
follow() { # <script>
  local pid
  setsid bash "$HERE/$1" </dev/null >>"$LOG" 2>&1 &
  pid=$!
  local n=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    n=$((n + 1))
    [ $((n % SAYS)) -ne 0 ] || say "still at work"
  done
  wait "$pid"
}
say "making the last copy"
if ! follow backup.sh || [ "$(cat "$STATE_DIR/backup-last" 2>/dev/null)" != yes ]; then
  step=$(head -n 1 "$AT_FILE" 2>/dev/null) || step=
  stop "the last copy was not made. Where it stopped: ${STEPS[${step:-none}]:-not known}. Run rest again, or wake"
fi
say "opening it again, to be sure"
follow restore_test.sh || stop "the last copy is made, but it could not be opened again. DON'T reinstall or give up this server. Run rest again, or wake"
say "DONE. This server rests, and its last copy ($(TZ=$BACKUP_TZ date +%F)) is at GitHub, locked, and was opened again. Go on with MOVE.md"
