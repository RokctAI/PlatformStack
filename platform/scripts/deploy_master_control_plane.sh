#!/usr/bin/env bash
# Control-plane deploy on the Master VPS: the hub, the engine, the ingress, mail and the ports they own.
# Run as root by pulsar-deploy-run from /home/frappe/PlatformStack/platform, after the tree is shipped.
# Installed root-owned at /usr/local/lib/pulsar-deploy/control-plane.sh by pulsar_deploy_bootstrap.sh.
# Steps are chained with && as before: the first failing step ends the deploy with its exit status.
# Private GHCR images: no persistent login on the VPS. Each pull logs in with its own temporary DOCKER_CONFIG,
# pulls, then logs out and deletes that config. The wrapper passes the token in GHCR_TOKEN (read from stdin,
# never argv, never printed) and the GitHub actor in GHCR_ACTOR, and defines ghcr_compose.
type ghcr_compose >/dev/null 2>&1 || {
  echo "control-plane: run through pulsar-deploy-run" >&2
  exit 2
}
mkdir -p /etc/nginx/conf.d /etc/letsencrypt /var/www/acme /etc/rokct &&
  printf '%s\n' '# managed by PlatformStack deploy-master; rokct-ingress owns 80/443' \
    'SERVER_AGENT_NGINX=docker exec rokct-ingress nginx' \
    'SERVER_AGENT_CERTBOT=docker run --rm -v /etc/letsencrypt:/etc/letsencrypt -v /var/www/acme:/var/www/acme certbot/certbot:v2.11.0' \
    >/etc/rokct/server-agent.env &&
  chmod 0644 /etc/rokct/server-agent.env &&
  install -m 0755 scripts/daily_clean.sh /etc/cron.daily/rokct-docker-clean &&
  # A container that hangs keeps running and shows only "unhealthy", which Docker's restart policy never acts on:
  # rokct-heal restarts it (scripts/heal_unhealthy.sh, Ray 2026-12-19 "auto restart"), checked every minute.
  install -m 0755 scripts/heal_unhealthy.sh /usr/local/sbin/rokct-heal &&
  printf '%s\n' '# managed by PlatformStack deploy-master: restart unhealthy containers (scripts/heal_unhealthy.sh)' \
    '* * * * * root /usr/local/sbin/rokct-heal' >/etc/cron.d/rokct-heal &&
  chmod 0644 /etc/cron.d/rokct-heal &&
  # A new business's address on the one site gets its certificate by itself: the list of addresses follows the hub's
  # businesses (scripts/business_addresses.sh). Does nothing until the one-site switch has been made.
  install -m 0755 scripts/business_addresses.sh /usr/local/sbin/rokct-business-addresses &&
  printf '%s\n' '# managed by PlatformStack deploy-master: business addresses for certificates (scripts/business_addresses.sh)' \
    '* * * * * root /usr/local/sbin/rokct-business-addresses' >/etc/cron.d/rokct-business-addresses &&
  chmod 0644 /etc/cron.d/rokct-business-addresses &&
  (systemctl try-restart rokct-server-agent 2>/dev/null || true) &&
  # Install or upgrade the server agent that places tenant dockers (RokctAI/hardware). Non-fatal: a failure is a
  # warning, so the hub and mail still deploy; sign-up needs it to be running (see install_server_agent.sh).
  (bash scripts/install_server_agent.sh || echo '::warning title=Server agent::install_server_agent.sh failed; tenants cannot be placed on this host until it runs') &&
  (docker network create rokct_tenants 2>/dev/null || true) &&
  (docker network create rokct_models 2>/dev/null || true) &&
  (docker network create rokct_cold 2>/dev/null || true) &&
  (docker network inspect rokct_db >/dev/null 2>&1 || docker network create --internal rokct_db >/dev/null) &&
  (docker volume create sticks-engine_sticks-engine-data >/dev/null) &&
  # Keep the hub's current images as :previous for at least a day, for rollback (Ray 2026-12-08);
  # daily_clean.sh removes them only once the stamp is a day old.
  for img in $(docker compose config --images | grep ':latest$'); do docker tag $img ${img%:latest}:previous 2>/dev/null || true; done &&
  touch /etc/rokct/hub-previous.stamp &&
  ghcr_compose pull &&
  if systemctl list-unit-files exim4.service postfix.service 2>/dev/null | grep -qE '^(exim4|postfix)'; then
    echo 'Host mail server found: stopping it, hub-mail owns ports 25 and 587' &&
      (systemctl disable --now exim4 2>/dev/null || true) && (systemctl disable --now postfix 2>/dev/null || true)
  fi &&
  # Leave a running hub-mail alone unless its image or compose config changed: removing it on every
  # deploy took mail down each time (Ray 2026-12-12: a deploy that takes mail down needs his yes).
  docker compose build hub-mail &&
  mail_id=$(docker compose ps -q hub-mail 2>/dev/null || true) &&
  mail_keep=no &&
  if [ -n "$mail_id" ] &&
    [ "$(docker inspect -f '{{.State.Running}}' $mail_id 2>/dev/null)" = true ] &&
    [ "$(docker inspect -f '{{.Image}}' $mail_id)" = "$(docker image inspect -f '{{.Id}}' rokct/hub-mail:local)" ] &&
    [ "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.config-hash"}}' $mail_id)" = "$(docker compose config --hash hub-mail | awk '{print $2}')" ]; then
    mail_keep=yes && echo 'hub-mail unchanged: left running (mail stays up)'
  fi &&
  if [ "$mail_keep" = no ]; then (docker compose rm -sf hub-mail >/dev/null 2>&1 || true); fi &&
  if systemctl list-unit-files caddy.service nginx.service apache2.service 2>/dev/null | grep -qE '^(caddy|nginx|apache2)'; then
    echo 'Host web server found: stopping it, rokct-ingress owns ports 80 and 443' &&
      (systemctl disable --now caddy 2>/dev/null || true) && (systemctl disable --now nginx 2>/dev/null || true) && (systemctl disable --now apache2 2>/dev/null || true)
  fi &&
  webheld=$(ss -Hltnp 'sport = :80 or sport = :443' 2>/dev/null | grep -v docker-proxy || true) &&
  if [ -n "$webheld" ]; then
    echo '::error title=Web ports busy::Host ports 80/443 are held by another process; rokct-ingress cannot start:' &&
      echo "$webheld" && exit 1
  fi &&
  # First hub-mail start on a host that ran its own Exim: carry over the DKIM keys already published in
  # DNS and the SMTP login, so the hub does not mint new keys. Only when the volume has none yet.
  if [ "$mail_keep" = no ]; then
    docker compose run --rm --no-deps -v /etc/exim4:/host-exim4:ro --entrypoint sh hub-mail -c \
      'if [ ! -e /etc/exim4/dkim ] && [ -d /host-exim4/dkim ]; then cp -a /host-exim4/dkim /etc/exim4/dkim; [ -f /host-exim4/passwd ] && cp -a /host-exim4/passwd /etc/exim4/passwd; echo DKIM keys carried over from the host Exim; fi' &&
      held=$(ss -Hltnp 'sport = :25 or sport = :587' 2>/dev/null) &&
      if [ -n "$held" ]; then
        echo '::error title=Mail ports busy::Host ports 25/587 are held by another process; hub-mail cannot start:' &&
          echo "$held" && exit 1
      fi
  fi &&
  docker compose up -d db &&
  for i in $(seq 60); do
    docker compose exec -T db pg_isready -U postgres >/dev/null 2>&1 && break
    sleep 2
  done &&
  DBPW=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["db"]["environment"]["POSTGRES_PASSWORD"])') &&
  printf '%s\n' "ALTER USER postgres PASSWORD :'pw';" | docker compose exec -T db psql -q -U postgres -v pw="$DBPW" >/dev/null &&
  echo 'Postgres password matches DB_PASSWORD (an existing volume keeps its old one otherwise)' &&
  # The shared engine first: a new hub links itself at start only when it can read the engine's
  # engine_secret, so the engine (which sets that file's permissions) must be up before the hub switch.
  for n in rokct_tenants rokct_models rokct_cold; do docker network inspect $n >/dev/null 2>&1 || docker network create $n >/dev/null; done &&
  (test -s sticks-engine.env || printf 'STICKS_DB_PASSWORD=%s\n' $(openssl rand -hex 24) >sticks-engine.env) &&
  chmod 600 sticks-engine.env &&
  (grep -q '^STICKS_GATEWAY_KEY=' sticks-engine.env || printf 'STICKS_GATEWAY_KEY=%s\n' $(openssl rand -hex 32) >>sticks-engine.env) &&
  # Every hub database backed up and read back before anything changes (scripts/hub_db_backup.sh).
  echo "Containers running before this deploy: $(docker ps -q | wc -l)" &&
  bash scripts/hub_db_backup.sh &&
  # One Postgres per server (Ray 2026-12-18): the engine's database moves into the hub Postgres once, backed up
  # and checked table by table first; every deploy keeps the engine on the hub password (scripts/engine_db_move.sh).
  DBPW="$DBPW" bash scripts/engine_db_move.sh &&
  # The old stand-alone Rakazo install: its data is kept in the hub Postgres as rakazo_archive, then its five
  # containers are stopped and kept (scripts/rakazo_archive.sh; Ray 2026-12-18 "Prepare it"). Never blocks a deploy.
  bash scripts/rakazo_archive.sh &&
  # The Sticks' own web search, before the engine so that it starts with it. Never blocks a deploy (scripts/search_up.sh).
  (timeout --kill-after=30 660 bash scripts/search_up.sh || echo '::warning title=Search::search_up.sh stopped; Sticks search the web as they did') &&
  # Drain, switch, health-check and roll back the shared engine (scripts/engine_switch.sh).
  bash scripts/engine_switch.sh &&
  # Containers of services now folded into the hub container (Ray 2026-12-18: three containers). Compose leaves a
  # removed service's container running, so they are removed by their compose labels (below).
  proj=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])') &&
  # No-downtime hub switch (Ray 2026-12-08): start the new hub beside the old one, wait until it is
  # healthy, then remove the old one. The ingress resolves app by DNS per request (valid=1s), so it sends
  # traffic to whichever is up. If the new one never gets healthy it is removed and the old one keeps serving.
  # An update that was cut off can leave two hubs beside each other, and then every next one stopped here. The healthy one
  # that runs longest stays, because that one served; the other goes (agent queue item 707).
  hubs=$(docker compose ps -q app) &&
  if [ "$(wc -w <<<"$hubs")" -gt 1 ]; then
    serves=$(printf '%s\n' "$hubs" | xargs docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} {{.State.StartedAt}} {{.Id}}' |
      sort -k2 | awk '$1 == "healthy" && !id { id = $3 } { last = $3 } END { print id ? id : last }') &&
      echo 'Two hubs left by an update that was cut off: keeping the one that served' &&
      printf '%s\n' "$hubs" | grep -vxF "$serves" | xargs -r docker rm -f >/dev/null
  fi &&
  old=$(docker compose ps -q app) &&
  if [ -n "$old" ]; then
    docker compose up -d --no-deps --no-recreate --scale app=2 app &&
      new=$(docker compose ps -q app | grep -v "$old" | head -1) &&
      ok= && for i in $(seq 90); do
      h=$(docker inspect -f '{{.State.Health.Status}}' "$new" 2>/dev/null || echo gone)
      [ "$h" = healthy ] && ok=1 && break
      [ "$h" = unhealthy ] || [ "$h" = gone ] && break
      sleep 4
    done &&
      if [ -z "$ok" ]; then
        echo '::error title=Hub not healthy::The new hub did not become healthy; the old one keeps serving' &&
          docker logs --tail 80 "$new" 2>&1 | tail -80
        docker rm -f "$new" >/dev/null
        exit 1
      fi &&
      # The job worker and scheduler now run inside the hub container (entrypoint `all`): their old containers go
      # once the new hub is healthy and before the old hub stops, so scheduled jobs never run twice.
      for svc in app-worker app-scheduler; do
        ids=$(docker ps -aq --filter "label=com.docker.compose.project=$proj" --filter "label=com.docker.compose.service=$svc")
        if [ -n "$ids" ]; then
          echo "Removing the old $svc container (it now runs inside the hub)"
          printf '%s\n' "$ids" | xargs docker rm -f >/dev/null
        fi
      done &&
      docker stop -t 20 "$old" >/dev/null && docker rm "$old" >/dev/null &&
      docker compose up -d --no-deps --no-recreate --scale app=1 app
  fi &&
  for svc in app-worker app-scheduler; do
    ids=$(docker ps -aq --filter "label=com.docker.compose.project=$proj" --filter "label=com.docker.compose.service=$svc")
    if [ -n "$ids" ]; then
      echo "Removing the old $svc container (it now runs inside the hub)"
      printf '%s\n' "$ids" | xargs docker rm -f >/dev/null
    fi
  done &&
  docker compose up -d &&
  # Out of docker-compose.yml because nothing uses them (Ray 2026-12-27 "Remove what we don't use"): the older copy of
  # Juvo's website, and Redis, left from the old Frappe hub. Compose leaves their containers running. Redis's volume stays.
  for svc in juvo-shell redis; do bash scripts/drop_unused_service.sh $svc || true; done &&
  # The old Rakazo install goes for good, once (scripts/rakazo_delete.sh; Ray 2026-12-27 "Yes, delete them").
  (bash scripts/rakazo_delete.sh || true) &&
  # The hub admin's password follows the settings (scripts/admin_password.sh). A new server's hub took it when it was
  # made. Only here, with the old hub gone, and never at a hub's own start: a hub that is put back changes nothing.
  if [ -n "$old" ]; then (bash scripts/admin_password.sh || true); fi &&
  # VPS backup timers (platform/backup): warns and carries on, so a backup problem never blocks a hub deploy.
  (bash backup/install.sh .env || echo '::warning title=VPS backups::backup install failed; see the step log') &&
  # The server watches its own disk and makes room (platform/room, Ray 2026-12-27); cold storage once a bucket is set.
  (bash room/install.sh .env || echo '::warning title=Disk::the watch over the disk was not set up; see the step log') &&
  (bash room/cold_up.sh || true) &&
  echo 'Restarting rokct-ingress so it reads the shipped ingress script and the new container addresses' &&
  docker compose restart ingress &&
  # hub-cert's script is mounted too, and a running shell keeps the old one. It ends by itself once it is not asking.
  docker compose restart -t 60 hub-cert &&
  # What runs on the server after this deploy (Ray 2026-12-19 "Count them live").
  echo "Containers running now: $(docker ps -q | wc -l) (stopped and kept: $(docker ps -aq --filter status=exited | wc -l))" &&
  docker ps --format '{{.Names}}\t{{.Status}}' | sort &&
  echo "Stopped and kept, by name:" &&
  docker ps -a --filter status=exited --filter status=created --filter status=dead --format '{{.Names}}\t{{.Status}}' | sort
