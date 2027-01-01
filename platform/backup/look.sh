#!/usr/bin/env bash
# Did the nightly backup work? (agent queue item 900) The backup and its Sunday restore test write to the server's own
# journal only, so a night that failed went unseen.
#   look.sh        the "Hub check" workflow and each deploy (pulsar_deploy_run.sh backup-check). Their logs are public:
#                  yes/no, hours and days, never a name, a size or an error's text. Exits 1 when something needs a look.
#   look.sh tell   every morning at 08:00 (rokct-backup-look.timer), after the night's run is over: the hub's admin gets
#                  one email when something needs a look, the way the hub tells them everything only a person can settle
#                  (core pulsar.error_capture.tell_person), and the same thing again after TELL_AGAIN days at the earliest.
# It only reads: lib.sh `ended` writes down how each run ended. A run that was killed or never started leaves nothing
# there, so the age of the last good one is what counts.
set -Eeuo pipefail
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"

COPY_HOURS=26 # one night and the time a copy takes
SLOW_HOURS=33 # while tonight's run is still at work (6 hours at most, install.sh)
TEST_DAYS=8
TELL_AGAIN=3
TELL_WAIT=${ROKCT_BACKUP_TELL_WAIT:-300}
TOLD="$STATE_DIR/look-told"

[ $# -eq 0 ] || [ "$*" = tell ] || die "look.sh takes nothing, or tell"
NOW=$(date +%s)
wrong=() kinds=()
needs() { # <kind> <words>
  kinds+=("$1")
  wrong+=("$2")
}
age_of() { # <file> -> how many seconds ago the time in it was; nothing when there is none
  local at
  at=$(head -n 1 "$STATE_DIR/$1" 2>/dev/null) || return 0
  [[ "$at" =~ ^[0-9]{9,11}$ ]] || return 0
  echo $((at < NOW ? NOW - at : 0))
}
watched=$(age_of watched-since)
watched=${watched:-$((TEST_DAYS * 86400 + 1))} # never written down: not new, so nothing is forgiven

# --- the copy
limit=$COPY_HOURS running=no
if [ "$(systemctl is-active rokct-backup.service 2>/dev/null)" = activating ]; then
  limit=$SLOW_HOURS running=yes
  echo "a nightly run is at work now: yes"
fi
good=$(age_of backup-good)
if [ -n "$good" ]; then
  hours=$((good / 3600))
  echo "newest whole copy: $hours hours old"
  if [ "$good" -gt $((limit * 3600)) ]; then
    needs copy "the newest whole copy is $hours hours old"
  elif [ -z "$(env_value BACKUP_PASSPHRASE)" ] && [ -z "$(local_sets)" ]; then
    needs copy "the newest copy is gone from the server"
  fi
elif [ "$watched" -le $((limit * 3600)) ]; then
  echo "newest whole copy: not known yet, the first night is still to come"
else
  echo "newest whole copy: none"
  needs copy "there is no whole copy"
fi

# --- how the last runs ended
last() { # <backup|restore> -> yes, no, or nothing when none has run
  case "$(cat "$STATE_DIR/$1-last" 2>/dev/null)" in yes) echo yes ;; no) echo no ;; esac
}
night=$(last backup)
where=
if [ -e "$AT_FILE" ] && [ "$running" = no ]; then
  step=$(head -n 1 "$AT_FILE" 2>/dev/null) || step=
  step=${step//[^a-z-]/}
  where=${STEPS[${step:-none}]:-}
  [ "$night" = no ] || night=cut # it was killed, or the disk had no room left to say more
fi
case "$night" in
no) echo "last nightly run ended well: no" && needs night "the last nightly run did not end well" ;;
cut) echo "last nightly run ended well: no, it was cut off" && needs night "the last nightly run was cut off" ;;
*) echo "last nightly run ended well: ${night:-not known yet}" ;;
esac
case "$night" in no | cut) echo "where it stopped: ${where:-not known}" ;; esac
if [ -n "$(env_value BACKUP_PASSPHRASE)" ]; then echo "copies go to GitHub, locked: yes"; else echo "copies go to GitHub, locked: no, they stay on the server"; fi

opened=$(age_of restore-good)
if [ -n "$opened" ]; then
  days=$((opened / 86400))
  echo "a copy was opened again to test it: $days days ago"
  [ "$opened" -le $((TEST_DAYS * 86400)) ] || needs test "no copy was opened again for $days days"
elif [ "$watched" -le $((TEST_DAYS * 86400)) ]; then
  echo "a copy was opened again to test it: not known yet, that is each Sunday"
else
  echo "a copy was opened again to test it: never"
  needs test "no copy was ever opened again to test it"
fi
test=$(last restore)
echo "last restore test ended well: ${test:-not known yet}"
[ "$test" != no ] || needs test-ended "the last restore test did not end well"

# --- do they start by themselves
clock=yes
for t in rokct-backup.timer rokct-backup-restore-test.timer; do
  [ "$(systemctl is-active "$t" 2>/dev/null)" = active ] || clock=no
done
echo "both start by themselves: $clock"
[ "$clock" = yes ] || needs clock "the backup or its test no longer starts by itself"

all=$(printf '%s; ' "${wrong[@]:-nothing}")
all=${all%; }
echo "needs a look: $all"

if [ "$*" != tell ]; then
  [ ${#wrong[@]} -eq 0 ] || exit 1
  exit 0
fi

# --- tell the hub's admin
if [ ${#wrong[@]} -eq 0 ]; then
  rm -f "$TOLD"
  exit 0
fi
if [ "$(sed -n 2p "$TOLD" 2>/dev/null)" = "${kinds[*]}" ]; then
  before=$(age_of look-told)
  # an hour less, so the third morning counts as three days
  if [ -n "$before" ] && [ "$before" -lt $((TELL_AGAIN * 86400 - 3600)) ]; then
    echo "told already"
    exit 0
  fi
fi
WORDS="Something is wrong with the server's nightly backup: $all. ${where:+Where the last run stopped: $where. }Everything goes on working, but if the server broke now, \
there might be no fresh copy to go back to. Somebody who looks after the server should look at it today."
for try in 1 2 3; do
  hub=$(docker ps --filter "name=^$HUB_APP_PREFIX" --format '{{.Names}}' 2>/dev/null | head -1) || hub=
  if [ -n "$hub" ] && docker exec -i -u pulsar "$hub" python - "$WORDS" <<'PY'; then
import os, sys
from pulsar import db, error_capture
from pulsar.ignition import pulsar_api

env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
url = pulsar_api.db_url(os.environ.get("IGNITION_ROOT", "/srv/pulsar"), env)
error_capture.tell_person(pulsar_api.make_registry(db.connect(url)).store, "nightly backup", "The nightly backup needs a look",
                          sys.argv[1], where="platform/backup")
PY
    printf '%s\n%s\n' "$NOW" "${kinds[*]}" >"$TOLD"
    echo "told the hub's admin: yes"
    exit 0
  fi
  [ "$try" = 3 ] || sleep "$TELL_WAIT"
done
die "the hub's admin could not be told"
