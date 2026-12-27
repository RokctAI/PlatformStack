#!/usr/bin/env bash
# Starts cold storage (cold.py, service "cold" of docker-compose.yml) once a bucket is set (deploy step, run from platform/).
# Its settings, COLD_ENDPOINT, COLD_BUCKET, COLD_ACCESS_KEY, COLD_SECRET_KEY and COLD_REGION, come from Occultation
# production.env through .env and go to cold.env, which only this service reads. Without them nothing starts, unless files
# are away already: then the old settings stay, so that those still open. Moves nothing: that is COLD_MOVE (make_room.sh).
# Never blocks a deploy.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
umask 077
name=${ROKCT_COLD_CONTAINER:-rokct-cold}
warn() {
  echo "::warning title=Cold storage::$1"
  exit 0
}
new=$(grep -E '^COLD_(ENDPOINT|BUCKET|ACCESS_KEY|SECRET_KEY|REGION|AGE_DAYS|MIN_KB)=' .env 2>/dev/null)
has() { grep -q "^$1=." <<<"$new"; }
if has COLD_ENDPOINT && has COLD_BUCKET && has COLD_ACCESS_KEY && has COLD_SECRET_KEY; then
  old=$(grep -E '^COLD_(ENDPOINT|BUCKET)=' cold.env 2>/dev/null | sort)
  if [ -n "$old" ] && [ "$old" != "$(grep -E '^COLD_(ENDPOINT|BUCKET)=' <<<"$new" | sort)" ]; then
    away=$(timeout 300 docker exec "$name" python3 /room/cold.py count 2>/dev/null | sed -n 's/.*"away": \([0-9]*\).*/\1/p')
    [ "${away:-unknown}" = 0 ] || warn "another bucket is set, but files are still in the old one (${away:-not known how many}). The old one stays. Bring them home first: docker exec $name python3 /room/cold.py back --apply"
  fi
  printf '%s\n' "$new" >cold.env.new && mv cold.env.new cold.env || warn "its settings could not be written"
elif [ ! -s cold.env ]; then
  echo "Cold storage: no bucket is set, so old photos and files stay on the server"
  exit 0
fi
said=$(timeout 300 docker compose --profile cold up -d --no-deps cold 2>&1) || {
  printf '%s\n' "$said" | tail -3
  warn "it did not start. Files that are away open again when it does"
}
for _ in $(seq 20); do
  if said=$(timeout 60 docker exec "$name" python3 /room/cold.py try 2>/dev/null); then
    echo "Cold storage: $said"
    exit 0
  fi
  sleep 3
done
warn "the bucket does not take a file and give it back, so nothing is moved there"
