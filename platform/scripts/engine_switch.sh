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
#  4. If the new engine never gets healthy: put the old image back, start it again and POST /internal/resume, so
#     the server ends where it began. The database is not restored by itself: the error names the dump and the
#     restore command, because restoring overwrites anything written since.
# An older engine without the drain routes answers 404; the switch then goes ahead as before.
set -euo pipefail

compose=(docker compose -f docker-compose.sticks-engine.yml --env-file sticks-engine.env)
name=rokct-sticks-engine
max="${ENGINE_DRAIN_MAX:-600}"
env_file=sticks-engine.env
db=sticks_shared
backups=${ENGINE_SWITCH_BACKUPS:-/var/backups/rokct}
keep=${ENGINE_SWITCH_KEEP:-3}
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

wait_healthy() { # seconds -> 0 when healthy
  local end=$((SECONDS + $1)) h
  while [ $SECONDS -lt $end ]; do
    h=$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo gone)
    [ "$h" = healthy ] && return 0
    sleep 3
  done
  return 1
}

old_image=$(docker inspect -f '{{.Image}}' "$name" 2>/dev/null || true)
engine_image=$("${compose[@]}" config --images | grep -m1 sticks-engine || true)
"${compose[@]}" pull

if [ -n "$old_image" ] && [ "$(docker image inspect -f '{{.Id}}' "$engine_image" 2>/dev/null)" != "$old_image" ]; then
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
if wait_healthy 180; then
  engine_call POST /internal/resume >/dev/null
  echo "New engine healthy and resumed"
  exit 0
fi

echo "::error title=Engine not healthy::the new engine did not become healthy; rolling back"
docker logs --tail 80 "$name" 2>&1 | tail -80 || true
if [ -n "$dump" ]; then
  echo "The engine database from before this switch is in $dump. If the old engine fails on it, stop the engine and" \
    "restore it with: docker exec -i $(db_container) pg_restore -U postgres --clean --if-exists -d $db <$dump"
fi
if [ -n "$old_image" ] && [ -n "$engine_image" ]; then
  docker tag "$old_image" "$engine_image"
  "${compose[@]}" up -d --no-deps sticks-engine 2>/dev/null || "${compose[@]}" up -d
  if wait_healthy 180; then
    engine_call POST /internal/resume >/dev/null
    echo "Old engine restored and resumed"
  fi
fi
exit 1
