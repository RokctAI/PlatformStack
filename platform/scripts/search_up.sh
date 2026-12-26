#!/usr/bin/env bash
# Starts the Sticks' own web search (SearXNG) and only then tells the engine to use it (deploy step, run from platform/,
# before engine_switch.sh; agent queue item 302, Ray 2026-12-26 "Yes, put it live").
#  1. Fetches the image, pinned by its digest, and starts the service "search" of docker-compose.sticks-engine.yml.
#  2. Waits until it is healthy and answers the way the engine asks (json).
#  3. Writes search.env (WEB_PROVIDER, WEB_SEARCH_URL), which the engine reads when it starts.
# When any of that fails, search.env is left empty and the engine searches as it did before, so the update goes on: the
# deploy only shows a warning. What was searched for is never printed here, and the container keeps no log.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
env_file=sticks-engine.env
out=search.env
name=rokct-search
wait_s=${SEARCH_WAIT:-120}
compose=(docker compose -f docker-compose.sticks-engine.yml --env-file "$env_file" --profile search)
umask 077

without() { # reason: the engine keeps the search it had before
  : >"$out"
  echo "::warning title=Search::$1. Sticks search the web as before; the rest of the update goes on."
  exit 0
}

grep -q '^STICKS_SEARCH_SECRET=.' "$env_file" 2>/dev/null ||
  printf 'STICKS_SEARCH_SECRET=%s\n' "$(openssl rand -hex 32)" >>"$env_file" || without "its key could not be written"
timeout 300 "${compose[@]}" pull -q search >/dev/null 2>&1 || true # the image may be here already: starting it decides
said=$(timeout 120 "${compose[@]}" up -d --no-deps search 2>&1) || {
  printf '%s\n' "$said" | tail -3 # docker's own words: nobody has searched for anything yet
  without "our own search did not start"
}
end=$((SECONDS + wait_s))
until [ "$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null)" = healthy ]; do
  [ $SECONDS -lt $end ] || without "our own search did not become healthy"
  sleep 3
done
# One question, as the engine asks it. Sources that turn us away for the moment are no reason to leave it out.
found=$(timeout 40 docker exec -i "$name" python3 - <<'PY' 2>/dev/null
import json, urllib.request
d = json.load(urllib.request.urlopen("http://127.0.0.1:8080/search?q=South+Africa&format=json", timeout=30))
print(len(d["results"]))
PY
) || without "our own search gives no usable answer"
[[ "$found" =~ ^[0-9]+$ ]] || without "our own search gives no usable answer"
# DuckDuckGo's free page stays second, for a search that ours is too busy for.
printf 'WEB_PROVIDER=searxng,keyless\nWEB_SEARCH_URL=http://search:8080/search\n' >"$out.new" && mv "$out.new" "$out" || without "its settings could not be written"
[ "$found" -gt 0 ] || echo "::warning title=Search::Our own search runs, but its sources gave nothing for one question just now."
echo "Our own search runs and the engine uses it ($found results for one question)"
