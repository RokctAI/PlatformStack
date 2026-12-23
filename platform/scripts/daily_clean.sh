#!/bin/sh
# Daily VPS cleanup (Ray 2026-12-08), installed by deploy-master as /etc/cron.daily/rokct-docker-clean.
# Never touches volumes, containers or data. Logs to /var/log/rokct-docker-clean.log.
exec >>"${ROKCT_CLEAN_LOG:-/var/log/rokct-docker-clean.log}" 2>&1
# Never while an update runs (agent queue item 707): the image it has just pulled belongs to no container yet, so it
# would be removed here before it starts. Takes its turn as the updates do (pulsar_deploy_run.sh): waits half an hour at
# most, else tomorrow; an update waits for it no longer than 20 minutes.
LOCK=${ROKCT_DEPLOY_LOCK:-/run/rokct-deploy.lock}
TURNS=${ROKCT_TURNS:-/run/rokct-turns}
if [ "${ROKCT_TURN:-}" != held ]; then
  rc=0
  ROKCT_TURN=held flock -E 75 -o -w "${ROKCT_CLEAN_WAIT:-1800}" "$LOCK" timeout --kill-after=60 1200 "$0" || rc=$?
  [ $rc -ne 75 ] || echo "== $(date -u +%FT%TZ) not cleaned today: an update was running"
  exit 0
fi
mkdir -p -m 0700 "$TURNS" && echo "the daily clean-up|$(date +%s)|1200" >"$TURNS/now"
trap 'rm -f "$TURNS/now"' EXIT
echo "== $(date -u +%FT%TZ) before: $(df -h / | awk 'NR==2{print $3" used, "$4" free"}')"
# The hub's previous images (tagged :previous by each deploy) are kept at least a day for rollback (Ray).
STAMP=/etc/rokct/hub-previous.stamp
keep_previous=1
if [ ! -f "$STAMP" ] || [ -n "$(find "$STAMP" -mmin +1440)" ]; then keep_previous=0; fi
# Remove images no container uses (running or stopped). A stopped stack keeps its containers, so its images stay.
used=$(docker ps -aq | xargs -r docker inspect -f '{{.Image}}' | sort -u)
for id in $(docker images -q --no-trunc | sort -u); do
  echo "$used" | grep -qx "$id" && continue
  if [ "$keep_previous" = 1 ] && docker image inspect -f '{{join .RepoTags " "}}' "$id" | grep -q ':previous'; then continue; fi
  docker rmi -f "$id" >/dev/null 2>&1 && echo "removed $id"
done
# Build cache beyond 4 GB.
docker builder prune -f --keep-storage 4GB | tail -1
# Container logs: docker's default json-file driver never rotates, so cap each at 100 MB.
for f in /var/lib/docker/containers/*/*-json.log; do
  [ -f "$f" ] && [ "$(stat -c %s "$f")" -gt 104857600 ] && echo "truncated $f" && truncate -s 0 "$f"
done
journalctl --vacuum-time=14d >/dev/null 2>&1 || true
echo "   after: $(df -h / | awk 'NR==2{print $3" used, "$4" free"}')"
