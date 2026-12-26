#!/usr/bin/env bash
# Load a changed AI provider key into the live model gateway, and nothing else (load-ai-key.yml; Ray 2026-12-26:
# "Yes, load the new key"). An update of the whole hub does this too, but puts everything else live with it.
# Runs as root on the Master VPS. The new key is the first line of stdin: it is never an argument, never printed, and
# is written to platform/gateway.env only.
#   look  changes nothing: is the key another one than the server has, does the provider take it, how did calls go
#   load  the same look first; then puts the key in gateway.env, starts only the gateway again, makes one small call
#         through it as the engine does, and puts the old key back when that fails
# Exit: 0 fine, 1 nothing loaded (or the old key is back), 2 refused before anything was looked at.
# The run logs are public: only yes/no, counts and fixed words.
set -uo pipefail
umask 077

mode=${1:-look}
ROOT_DIR=${LOAD_KEY_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${LOAD_KEY_LOCK:-/run/rokct-deploy.lock}
SWITCH_STATE=${LOAD_KEY_SWITCH_STATE:-/etc/rokct/one-site/state}
WAIT=${LOAD_KEY_WAIT:-60}
NAME=GATEWAY_ANTHROPIC_KEY
GATEWAY=sticks-engine-model-gateway-1
ENGINE=rokct-sticks-engine
MODEL=claude-haiku-5-5
BODY='{"model":"'$MODEL'","max_tokens":8,"messages":[{"role":"user","content":"Say ok"}]}'
compose=(docker compose -f docker-compose.sticks-engine.yml --env-file sticks-engine.env)

refuse() {
  echo "::error title=AI key::$*; nothing changed" >&2
  exit 2
}

case "$mode" in look | load) ;; *) refuse "the action is look or load" ;; esac
IFS= read -r key || true
key=${key%$'\r'}
[[ "$key" =~ ^[A-Za-z0-9_-]{20,300}$ ]] || refuse "the settings file holds no usable key"
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
[ -f gateway.env ] && [ "$(grep -c "^$NAME=" gateway.env)" = 1 ] || refuse "gateway.env does not hold one $NAME line"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this works.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"
! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null || refuse "the one-site switch stopped halfway"

verdict() { # HTTP code, answer -> 0 when it worked; fixed words only, the answer itself is never printed
  case "$1" in
  200) echo "works" && return 0 ;;
  401 | 403) echo "refused: the provider does not take this key" ;;
  429) echo "refused: too many calls or over the limit" ;;
  000 | "") echo "no answer" ;;
  *) if grep -qi 'credit balance' <<<"$2"; then echo "refused: no credit on the account"; else echo "failed with code ${1//[^0-9]/}"; fi ;;
  esac
  return 1
}

split() { # an answer with its HTTP code on the last line -> code, body
  code=$(tail -n 1 <<<"$1")
  body=$(sed '$d' <<<"$1")
}

ask_provider() { # the new key, straight at the provider; the key goes in over stdin
  split "$(printf 'header = "x-api-key: %s"\n' "$key" | curl -sS -m 60 -K - -H 'anthropic-version: 2023-06-01' \
    -H 'content-type: application/json' -d "$BODY" -w '\n%{http_code}' https://api.anthropic.com/v1/messages 2>/dev/null)"
  verdict "$code" "$body"
}

ask_gateway() { # one small call as the engine makes it: from its container, with its gateway key
  # shellcheck disable=SC2016 # expanded inside the container
  split "$(docker exec "$ENGINE" sh -c 'printf "header = \"x-api-key: %s\"\n" "$(cat /data/secrets/gateway_key)" |
    curl -sS -m 60 -K - -H "anthropic-version: 2023-06-01" -H "content-type: application/json" -d "$1" \
      -w "\n%{http_code}" "$STICKS_GATEWAY_URL/anthropic/v1/messages"' _ "$BODY" 2>/dev/null)"
  verdict "$code" "$body"
}

calls_since() { # how the engine's own calls went, from the gateway's log; our own small calls (curl) are left out
  journalctl CONTAINER_NAME="$GATEWAY" --since "$1" -o cat --no-pager 2>/dev/null |
    awk '/"POST \/anthropic\// && !/curl\// { split($0, q, "\""); split(q[3], s, " "); if (s[1] !~ /^[0-9]+$/) next; if (s[1] ~ /^2/) ok++; else bad[s[1]]++ }
      END { printf "%d worked", ok; for (c in bad) printf ", %d with code %s", bad[c], c; print "" }'
}

others() { # every other running container and when it started
  docker ps -q --no-trunc | xargs -r docker inspect -f '{{.Name}} {{.State.StartedAt}}' | grep -v "^/$GATEWAY " | sort
}

healthy() { # the gateway answers with a key loaded
  local end=$((SECONDS + WAIT))
  while :; do
    docker exec "$GATEWAY" wget -q -O /dev/null -T 5 http://127.0.0.1:8080/health >/dev/null 2>&1 && return 0
    [ $SECONDS -lt $end ] || return 1
    sleep 2
  done
}

start_gateway() { "${compose[@]}" up -d --no-deps --pull never model-gateway >/dev/null 2>&1 && healthy; }

write_key() { # key, file made from, file made: only this one line changes, and the file is never half written
  local line
  rm -f "$3.new"
  cp -p "$2" "$3.new" && while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in "$NAME="*) printf '%s=%s\n' "$NAME" "$1" ;; *) printf '%s\n' "$line" ;; esac
  done <"$2" >"$3.new" && mv -f "$3.new" "$3"
}

print_of() { printf %s "$1" | sha256sum | cut -d' ' -f1; } # keys are only compared by their fingerprints

kept=gateway.env.before-key
new_print=$(print_of "$key")
stored=$(print_of "$(sed -n "s/^$NAME=//p" gateway.env)")
# What the gateway works with now: it read the file when it started, so the two can differ.
old=$(docker exec "$GATEWAY" printenv "$NAME" 2>/dev/null) || refuse "the running gateway could not be read"
old=$(print_of "$old")
same=no
[ "$new_print" != "$stored" ] || [ "$new_print" != "$old" ] || same=yes
echo "The settings file holds another key than the gateway works with: $([ "$new_print" = "$old" ] && echo no || echo yes)"
# Compose starts it anew with all that is in its files, so nothing but the key may differ from what runs. Compose itself
# says so: with the files as they are it would leave the gateway running. (`config --hash` is no answer: on the server
# it differs from the label of a container that compose leaves alone.) Then the nginx settings, which compose doesn't see.
plan=$("${compose[@]}" up -d --dry-run --no-deps --pull never model-gateway 2>&1)
as_is=no
if grep -q "$GATEWAY Running" <<<"$plan" && ! grep -qiE 'recreat|creat(e|ed)$|starting' <<<"$plan"; then as_is=yes; fi
# shellcheck disable=SC2016 # expanded inside the container
template=$(docker exec "$GATEWAY" sh -c 'names=$(env | sed -n "s/^\(GATEWAY_[A-Z_]*\)=.*/\${\1}/p" | tr "\n" " ")
  envsubst "$names" </etc/nginx/templates/default.conf.template | cmp -s - /etc/nginx/conf.d/default.conf && echo yes' 2>/dev/null)
only_key=no
[ "$stored" = "$old" ] && [ "$as_is" = yes ] && [ "$template" = yes ] && only_key=yes
echo "Nothing but the key would change on the gateway: $only_key (its file holds the key it works with: $([ "$stored" = "$old" ] && echo yes || echo no), its settings are as it started: $as_is, its nginx settings too: ${template:-no})"
# shellcheck disable=SC2016 # expanded inside the container
tools=$(docker exec "$ENGINE" sh -c 'command -v curl >/dev/null && [ -s /data/secrets/gateway_key ] && [ -n "$STICKS_GATEWAY_URL" ] && echo yes' 2>/dev/null)
echo "The engine's container can make the small call: ${tools:-no}"
echo "A copy from a load that was cut off is there: $([ -e "$kept" ] && echo yes || echo no)"
echo "The engine's calls in the last 12 hours: $(calls_since '12 hours ago')"
taken=0
said=$(ask_provider) || taken=1
echo "The key from the settings file, asked straight at the provider: $said"
[ "$mode" = load ] || exit 0
[ "$taken" = 0 ] || refuse "the provider does not answer to the key in the settings file"
if [ "$same" = yes ]; then
  echo "The gateway works with this key already; nothing to load"
  exit 0
fi
[ ! -e "$kept" ] || refuse "a load was cut off before; its copy of the old key must be looked at first"
[ "$only_key" = yes ] || refuse "more than the key would change on the gateway"
[ "$tools" = yes ] || refuse "the small call can't be made from the engine's container"

changed=no
put_back() {
  trap '' TERM INT HUP PIPE
  trap - EXIT
  [ "$changed" = yes ] || return 0
  changed=no
  if cp -p "$kept" gateway.env.new && mv -f gateway.env.new gateway.env && start_gateway; then
    rm -f "$kept"
    echo "The old key is back and the gateway is up"
  else
    echo "::error title=AI key::the gateway did not come up with the old key either; it is kept in $kept on the server" >&2
  fi
}
before=$(others)
cp -p gateway.env "$kept" || refuse "could not keep the old settings"
trap 'put_back; exit 1' TERM INT HUP PIPE
trap put_back EXIT
changed=yes
write_key "$key" "$kept" gateway.env || exit 1
unset key
start_gateway || {
  echo "::error title=AI key::the gateway did not come up with the new key"
  exit 1
}
echo "The gateway is up again since $(TZ=Africa/Johannesburg date '+%Y-%m-%d %H:%M:%S') SAST"
said=$(ask_gateway) || {
  echo "::error title=AI key::a small call through the gateway: $said"
  exit 1
}
echo "A small call through the gateway, as the engine makes it: $said"
changed=no
trap - TERM INT HUP PIPE EXIT
rm -f "$kept"
echo "The old key is taken off the server"
if [ "$before" = "$(others)" ]; then echo "Nothing else was restarted"; else echo "::warning title=AI key::another container started or stopped meanwhile"; fi
echo "The engine: $(docker inspect -f '{{.State.Health.Status}}' "$ENGINE" 2>/dev/null || echo unknown)"
