#!/usr/bin/env bash
# Switch the shared Sticks engine to a newly pulled image without dropping work (deploy step, run from platform/).
#  1. Drain the running engine (POST /internal/drain, whole engine): routines and queued runs are held, not skipped.
#  2. Wait until it is idle (GET /internal/idle -> idle:true), at most ENGINE_DRAIN_MAX seconds (default 600);
#     after that switch anyway. The new engine's boot pass picks up held work.
#  2b. Back up the engine database (sticks_shared, in the Postgres that STICKS_DB_HOST in sticks-engine.env names) to
#     /var/backups/rokct/engine-before-switch-<time>.pgdump on the host and check that the dump reads back. If the
#     backup can't be made (no database, too little disk, pg_dump fails, the dump doesn't read back) the switch
#     stops here: the old engine is resumed and the deploy fails. The newest ENGINE_SWITCH_KEEP (default 3) of these
#     dumps are kept; other files in the folder are never touched. A new engine can change the database as it boots,
#     so this dump is what puts the data back if the old image has to come back (queue item 82, Hermes 1.0 notes).
#  3. Start the new image and wait for its health check.
#     The drain flag is kept in the engine database, so the new engine boots still draining: once it is healthy,
#     POST /internal/resume lets work in again (without it every app write answers 503 "moving").
#  3b. Watch the new engine for ENGINE_WATCH seconds (default 60; 0 turns the watch off) after it takes work: an engine
#     that passes its health check and then crashes on its first routine or app call would otherwise stay live and
#     restart in a loop. If in that time the container restarts, stops or turns unhealthy, work is drained again and
#     the switch is undone as in step 4. Work done in that minute stays in the database: the old engine starts on it as
#     it is, and step 5 saves it to engine-after-failed-switch-<time>.pgdump before any restore (queue item 199).
#  4. If the new engine never gets healthy, or fails the watch: put the old image back, start it again and POST /internal/resume, so
#     the server ends where it began, and the deploy fails. The new image is written down as failed
#     (ENGINE_SWITCH_STATE, default /etc/rokct/engine-bad-image).
#  5. If the old engine can't get healthy either (the new one may have changed the database as it booted), the
#     engine is stopped, the database as it is now is saved to engine-after-failed-switch-<time>.pgdump (so nothing
#     is lost), the step-2b dump is restored and the old engine starts again. Nothing restores in any other case:
#     a healthy old engine keeps the database as it is. If the safety dump can't be made, nothing is restored and
#     the error names the restore command.
#  6. A later deploy that pulls the same failed image doesn't try it again for ENGINE_BAD_HOLD_HOURS (default 24):
#     no drain, no switch, the old engine keeps running, and the step passes with an error note so the hub, ingress
#     and backups still deploy (before this, every deploy drained the engine for up to 10 minutes and then stopped
#     the whole deploy on the same bad image). A new pin builds a new image and is tried at once (queue item 90).
# An older engine without the drain routes answers 404; the switch then goes ahead as before.
set -euo pipefail

compose=(docker compose -f docker-compose.sticks-engine.yml --env-file sticks-engine.env)
name=rokct-sticks-engine
max="${ENGINE_DRAIN_MAX:-600}"
env_file=sticks-engine.env
db=sticks_shared
backups=${ENGINE_SWITCH_BACKUPS:-/var/backups/rokct}
keep=${ENGINE_SWITCH_KEEP:-3}
health_wait=${ENGINE_HEALTH_WAIT:-180}
watch=${ENGINE_WATCH:-60}
case "$watch" in "" | *[!0-9]*) watch=60 ;; esac
bad_file=${ENGINE_SWITCH_STATE:-/etc/rokct/engine-bad-image}
bad_hold=${ENGINE_BAD_HOLD_HOURS:-24}
case "$bad_hold" in "" | *[!0-9]*) bad_hold=24 ;; esac
case "$keep" in "" | *[!0-9]* | 0) keep=1 ;; esac # never deletes the dump it just made
dump=

engine_call() { # method path -> prints the body; never fails the script
  docker exec "$name" sh -c 'curl -fsS -m 10 -X "$1" -H "Authorization: Bearer $(cat /data/secrets/engine_secret)" \
    "http://127.0.0.1:${PORT:-3100}$2"' _ "$1" "$2" 2>/dev/null || true
}

db_container() { # the container of the Postgres the engine uses (STICKS_DB_HOST, as the compose file reads it)
  local host
  host=$(sed -n 's/^STICKS_DB_HOST=//p' "$env_file" 2>/dev/null | tail -1)
  case "${host:-platform-db}" in
  platform-db) echo platform-db-1 ;;
  postgres) echo sticks-engine-postgres-1 ;;
  *) return 1 ;;
  esac
}

stop_switch() { # reason: no backup, so no switch; the old engine takes work again
  echo "::error title=Engine backup::$1; not switching the engine (the old one keeps running)" >&2
  [ -n "$dump" ] && rm -f "$dump"
  engine_call POST /internal/resume >/dev/null
  exit 1
}

backup_engine_db() { # pg_dump of the engine database before the switch; stops the switch if it can't
  local pg size free listing
  pg=$(db_container) || stop_switch "STICKS_DB_HOST in $env_file names no Postgres this script knows"
  [ "$(docker inspect -f '{{.State.Running}}' "$pg" 2>/dev/null)" = true ] || stop_switch "$pg is not running"
  [ "$(docker exec "$pg" psql -X -U postgres -At -c "SELECT count(*) FROM pg_database WHERE datname = '$db'" 2>/dev/null)" = 1 ] ||
    stop_switch "no $db database in $pg"
  mkdir -p "$backups" && chmod 700 "$backups" || stop_switch "cannot make $backups"
  size=$(docker exec "$pg" psql -X -U postgres -At -c "SELECT pg_database_size('$db')" 2>/dev/null) || stop_switch "cannot read the size of $db"
  free=$(df -B1 --output=avail "$backups" 2>/dev/null | tail -1 | tr -d ' ' || true)
  [ "${free:-0}" -ge $((size * 3)) ] || stop_switch "not enough free disk in $backups: need $((size * 3)) bytes, have ${free:-0}"
  dump="$backups/engine-before-switch-$(date -u +%Y%m%dT%H%M%SZ).pgdump"
  echo "Backing up $db from $pg to $dump"
  (umask 077 && docker exec "$pg" pg_dump -U postgres -Fc -d "$db" >"$dump") || stop_switch "pg_dump of $db failed"
  listing=$(docker exec -i "$pg" pg_restore -l <"$dump" 2>/dev/null || true)
  grep -q 'TABLE DATA' <<<"$listing" || stop_switch "the dump of $db does not read back"
  chmod 600 "$dump"
  # Keep the newest $keep of this script's own dumps; nothing else in the folder.
  find "$backups" -maxdepth 1 -type f -name 'engine-before-switch-*.pgdump' | sort -r | tail -n +"$((keep + 1))" |
    while read -r old; do rm -f "$old"; done
  echo "Engine database backed up ($(du -h "$dump" | cut -f1))"
}

restore_engine_db() { # engine stopped; save the database as it is, then put back the dump from before the switch
  local pg now listing
  pg=$(db_container) || return 1
  "${compose[@]}" stop sticks-engine >/dev/null 2>&1 || true
  now="$backups/engine-after-failed-switch-$(date -u +%Y%m%dT%H%M%SZ).pgdump"
  echo "Saving $db as it is now to $now before restoring"
  if ! (umask 077 && docker exec "$pg" pg_dump -U postgres -Fc -d "$db" >"$now"); then
    echo "::error title=Engine restore::could not save $db as it is now; not restoring" >&2
    rm -f "$now"
    return 1
  fi
  listing=$(docker exec -i "$pg" pg_restore -l <"$now" 2>/dev/null || true)
  if ! grep -q 'TABLE DATA' <<<"$listing"; then
    echo "::error title=Engine restore::the dump of $db as it is now does not read back; not restoring" >&2
    return 1
  fi
  chmod 600 "$now"
  echo "Restoring $db from $dump"
  docker exec -i "$pg" pg_restore -U postgres --clean --if-exists --single-transaction -d "$db" <"$dump" || {
    echo "::error title=Engine restore::pg_restore failed; $db is as it was (one transaction)" >&2
    return 1
  }
  echo "Engine database restored to before the switch ($now holds what it was)"
}

wait_healthy() { # seconds -> 0 when healthy
  local end=$((SECONDS + $1)) h
  while [ $SECONDS -lt $end ]; do
    h=$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo gone)
    [ "$h" = healthy ] && return 0
    sleep 3
  done
  return 1
}

watch_engine() { # seconds, restart count before it took work -> 0 when the engine stays up that long: no restart,
  # still running, not unhealthy (prints why it failed on stdout, progress on stderr)
  local end=$((SECONDS + $1)) first=$2 now restarts running health
  if [ "$first" = gone ]; then
    echo "the engine container is gone"
    return 1
  fi
  echo "Watching the new engine for $1s after it took work" >&2
  while :; do
    now=$(docker inspect -f '{{.RestartCount}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' \
      "$name" 2>/dev/null || echo gone)
    read -r restarts running health <<<"$now"
    if [ "$restarts" = gone ]; then
      echo "the engine container is gone"
      return 1
    elif [ "$restarts" != "$first" ]; then
      echo "the engine restarted ($((restarts - first)) times) after it took work"
      return 1
    elif [ "$running" != true ]; then
      echo "the engine stopped after it took work"
      return 1
    elif [ "$health" = unhealthy ]; then
      echo "the engine turned unhealthy after it took work"
      return 1
    fi
    [ $SECONDS -ge $end ] && return 0
    sleep 3
  done
}

# Stopped at the update's time limit (pulsar_deploy_run.sh): never leave the engine drained, it would take no work until
# the next deploy.
trap 'trap - TERM; echo "The engine switch was stopped; the engine takes work again" >&2; wait_healthy 40 || true; engine_call POST /internal/resume >/dev/null; exit 143' TERM

old_image=$(docker inspect -f '{{.Image}}' "$name" 2>/dev/null || true)
engine_image=$("${compose[@]}" config --images | grep -m1 sticks-engine || true)
"${compose[@]}" pull
new_image=$(docker image inspect -f '{{.Id}}' "$engine_image" 2>/dev/null || true)

if [ -n "$old_image" ] && [ -n "$new_image" ] && [ "$new_image" != "$old_image" ] && [ -f "$bad_file" ] &&
  [ "$(cut -d' ' -f1 "$bad_file")" = "$new_image" ] && [ -z "$(find "$bad_file" -mmin +$((bad_hold * 60)))" ]; then
  # The same image failed its switch (health check or watch) less than $bad_hold hours ago: keep the old engine, don't drain it.
  docker tag "$old_image" "$engine_image"
  echo "::error title=Engine pin skipped::$engine_image ($new_image) failed its switch at" \
    "$(cut -d' ' -f2 "$bad_file"); the engine stays on $old_image. It is tried again after ${bad_hold}h, or at once" \
    "when the pin moves to a new image (or delete $bad_file on the server)."
  exit 0
fi

if [ -n "$old_image" ] && [ "$new_image" != "$old_image" ]; then
  if [ -n "$(engine_call POST /internal/drain)" ]; then
    echo "Engine draining; waiting up to ${max}s for running work to finish"
    end=$((SECONDS + max))
    until engine_call GET /internal/idle | grep -q '"idle": *true'; do
      if [ $SECONDS -ge $end ]; then
        echo "::warning title=Engine drain::still busy after ${max}s; switching anyway (held work resumes on the new engine)"
        break
      fi
      sleep 5
    done
  else
    echo "Engine has no drain route (older pin); switching without draining"
  fi
  backup_engine_db
fi

"${compose[@]}" up -d
if wait_healthy "$health_wait"; then
  restarts_before=$(docker inspect -f '{{.RestartCount}}' "$name" 2>/dev/null || echo gone) # read before it takes work
  engine_call POST /internal/resume >/dev/null
  # Watched only after a real switch: with no old image (first start) or the same image there is nothing to go back to.
  if [ -z "$old_image" ] || [ "$new_image" = "$old_image" ] || [ "$watch" = 0 ] || why=$(watch_engine "$watch" "$restarts_before"); then
    rm -f "$bad_file"
    echo "New engine healthy and resumed"
    exit 0
  fi
  echo "::error title=Engine failed after taking work::$why; draining again and rolling back"
  engine_call POST /internal/drain >/dev/null
else
  echo "::error title=Engine not healthy::the new engine did not become healthy; rolling back"
fi
docker logs --tail 80 "$name" 2>&1 | tail -80 || true
if [ -n "$new_image" ] && [ "$new_image" != "$old_image" ]; then
  mkdir -p "$(dirname "$bad_file")" && echo "$new_image $(date -u +%FT%TZ)" >"$bad_file" || true
fi
if [ -n "$old_image" ] && [ -n "$engine_image" ]; then
  docker tag "$old_image" "$engine_image"
  "${compose[@]}" up -d --no-deps sticks-engine 2>/dev/null || "${compose[@]}" up -d
  if wait_healthy "$health_wait"; then
    engine_call POST /internal/resume >/dev/null
    echo "Old engine restored and resumed"
  elif [ -n "$dump" ]; then
    echo "::error title=Old engine not healthy::the old engine did not start on the database the new one left;" \
      "restoring the database from before the switch"
    if restore_engine_db; then
      "${compose[@]}" up -d --no-deps sticks-engine 2>/dev/null || "${compose[@]}" up -d
      if wait_healthy "$health_wait"; then
        engine_call POST /internal/resume >/dev/null
        echo "Old engine restored on the database from before the switch, and resumed"
      else
        echo "::error title=Engine down::the old engine is still not healthy after the restore" >&2
      fi
    else
      echo "The engine database from before this switch is in $dump. Restore it by hand with:" \
        "docker exec -i $(db_container) pg_restore -U postgres --clean --if-exists -d $db <$dump"
    fi
  fi
fi
exit 1
