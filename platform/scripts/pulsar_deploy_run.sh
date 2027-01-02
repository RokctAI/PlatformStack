#!/usr/bin/env bash
# pulsar-deploy-run: the only root entry point the deploy account uses on the Master VPS.
# Installed as /usr/local/sbin/pulsar-deploy-run (root, 0755) by pulsar_deploy_bootstrap.sh and reached only as
#   sudo -n /usr/local/sbin/pulsar-deploy-run <action> [args]
# (see the sudoers line in pulsar_deploy_bootstrap.sh). Each action is fixed and checks its arguments; an unknown
# action exits 2 before anything runs. Stdin is passed through to actions that take a file or a secret.
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
umask 022

WRAPPER=/usr/local/sbin/pulsar-deploy-run
CONTROL_PLANE=/usr/local/lib/pulsar-deploy/control-plane.sh
ROOT_DIR=/home/frappe/PlatformStack/platform

die() {
  echo "pulsar-deploy-run: $*" >&2
  exit 2
}

# The one-site switch (scripts/one_site_switch.sh) and an update both change .env and the hub. The switch holds the lock of
# the updates while it works (below), so they never overlap. One that was cut off halfway holds nothing any more: then
# only its way back may touch the server, and an update that has its turn stops here.
SWITCH_STATE=/etc/rokct/one-site/state
not_after_half_a_switch() {
  ! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null ||
    die "the one-site switch stopped halfway: run its way back first (one-site-back); nothing changed"
}

# A new server whose copy is only half put back (backup/bring_back.sh): a hub that starts now would make itself an empty one.
not_on_half_a_copy() {
  ! grep -qx 'phase=working' /etc/rokct/bring-back 2>/dev/null ||
    die "the backup is only half put back on this server: run \"Bring the server back\" again first; nothing changed"
}

# The old server of a move (backup/rest.sh, backup/MOVE.md): everything on it is stopped on purpose. An update would start it beside
# the new one, and both would answer people and send the same reminders.
RESTING=/etc/rokct/resting
not_on_a_resting_server() {
  [ ! -e "$RESTING" ] ||
    die "this server rests because it is being moved (Actions, \"Move the server\"): wake it first, or give the settings the new server's address; nothing changed"
}

# How long does the maker of this server's own system still close its security holes? Ubuntu's rule (ubuntu.com/about/release-cycle): the
# release of April in an even year gets five years, until the end of May; every other one gets nine months. Says the months that are left,
# "no", or "unknown" for another system. Never which release it is: the logs are public.
fixes_left() {
  local id='' v='' y m end now
  id=$(sed -n 's/^ID=//p' /etc/os-release 2>/dev/null | tr -d '"')
  v=$(sed -n 's/^VERSION_ID=//p' /etc/os-release 2>/dev/null | tr -d '"')
  if [ "$id" != ubuntu ] || ! [[ "$v" =~ ^([0-9]{2})\.(04|10)$ ]]; then
    echo unknown
    return
  fi
  y=$((10#${BASH_REMATCH[1]})) m=$((10#${BASH_REMATCH[2]}))
  if [ $m -eq 4 ] && [ $((y % 2)) -eq 0 ]; then
    end=$(((2000 + y + 5) * 12 + 5)) # the first month without: June
  else
    end=$(((2000 + y) * 12 + m - 1 + 9))
  fi
  now=$(($(date -u +%Y) * 12 + 10#$(date -u +%m) - 1))
  if [ $end -gt $now ]; then echo $((end - now)); else echo no; fi
}

[ "$(id -u)" -eq 0 ] || {
  echo "pulsar-deploy-run: must run as root (through sudo)" >&2
  exit 1
}

action=${1:-}
[ $# -gt 0 ] && shift
[ "${ROKCT_TURN:-}" != held ] || not_after_half_a_switch
# all that change the server take a turn (below); only the backup's own scripts may come to one that rests
[ "${ROKCT_TURN:-}" != held ] || [ "$action" = backup-setup ] || not_on_a_resting_server

# Registry login per pull: the GitHub actor as an argument, the token as the first line of stdin.
read_ghcr() {
  [ $# -eq 1 ] || die "$action needs the GitHub actor"
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$ ]] || die "bad GitHub actor name"
  GHCR_ACTOR=$1
  IFS= read -r GHCR_TOKEN || GHCR_TOKEN=
  export GHCR_ACTOR GHCR_TOKEN
}
# docker compose with a login that lasts one call: its own DOCKER_CONFIG, logged out and deleted afterwards.
ghcr_compose() {
  gd=$(mktemp -d) || return 1
  if [ -n "${GHCR_TOKEN:-}" ] && ! printf '%s\n' "$GHCR_TOKEN" | DOCKER_CONFIG="$gd" docker login ghcr.io -u "$GHCR_ACTOR" --password-stdin >/dev/null 2>&1; then
    echo '::error title=Registry login::could not log in to ghcr.io on the Master VPS' >&2
    gr=1
  else
    DOCKER_CONFIG="$gd" docker compose "$@"
    gr=$?
  fi
  DOCKER_CONFIG="$gd" docker logout ghcr.io >/dev/null 2>&1
  rm -rf "$gd"
  return $gr
}
export -f ghcr_compose

# --- One update at a time (agent queue item 707) ---
# Each website's own repository starts its update, and so does the hub's: two at the same moment used to trip over each
# other's containers. So every action that changes the server takes its turn (turn_of); the others wait, and the log of
# the one that waits says for whom.
#  - The lock is the kernel's (flock on LOCK, which the nightly backup, the daily clean-up and the one-site switch take
#    too). The process that does the work holds it, so it is free when that ends, however it ends, a restart included.
#  - The work doesn't hang on the connection from GitHub: a run that is cancelled leaves a finished update, never half of
#    one. A run that is cancelled while it waits gives up its place.
#  - An update has a time limit. One that hangs is stopped there and the next one goes.
#  - What comes on stdin is read whole before the turn is asked for, so a slow line holds nobody up.
LOCK=/run/rokct-deploy.lock
BACKUP_LOOK=/usr/local/lib/rokct-backup/look.sh
BACKUP_REST=/usr/local/lib/rokct-backup/rest.sh
ROOM_LOOK=/usr/local/lib/rokct-room/make_room.sh
# now: whose turn it is; hub-files-in: the hub update's files are here, it follows at once
TURNS=/run/rokct-turns
UPDATE_LOG=/var/log/rokct-updates.log
# in seconds: how long to wait (longer than the longest limit below), how long the hub may take to follow its files, and
# the time between two lines of the one that waits (a silent line is cut on the way)
WAIT_MAX=${ROKCT_WAIT_MAX:-5400}
HUB_FOLLOWS=${ROKCT_HUB_FOLLOWS:-900}
WAIT_SAYS=${ROKCT_WAIT_SAYS:-30}

turn_of() { # <action> [args] -> who, limit (seconds) and what it takes on stdin; 1 for an action that changes nothing here
  local name=${2:-}
  name=${name//[^a-z0-9-]/}
  case "$1" in
  control-plane) who="the hub update" limit=3600 takes=line ;;
  sites-up) who="the update of all websites" limit=2700 takes=line ;;
  site-up) who="the update of website $name" limit=900 takes=line ;;
  static-install) who="the update of website $name" limit=300 takes=archive ;;
  extract-platform | extract-sites-env) who="the hub update (its files)" limit=300 takes=archive ;;
  write-env | merge-hub-env) who="the hub update (its settings)" limit=300 takes=all ;;
  auth-secrets | signup-token | site-mail) who="the hub update (its settings)" limit=300 takes=nothing ;;
  backup-setup) who="the setup of the nightly backup" limit=300 takes=archive ;;
  fresh-setup) who="the setup of the clean start" limit=120 takes=archive ;;
  new-server-tools) who="the setup of a new server" limit=900 takes=nothing ;;
  bring-back) who="putting the backup back on a new server" limit=3600 takes=line ;;
  mail-start) who="the start of the mail server" limit=300 takes=nothing ;;
  test-customers-delete) who="the removal of our own test customers" limit=900 takes=nothing ;;
  own-businesses-add) who="adding Ray's own businesses" limit=900 takes=nothing ;;
  coupon-ends-set) who="setting the day a coupon ends" limit=900 takes=nothing ;;
  own-businesses-link) who="linking Ray's own businesses to his platform sign-in" limit=300 takes=nothing ;;
  *) return 1 ;;
  esac
  limit=${ROKCT_TURN_LIMIT:-$limit}
}

whose_turn() { # who has the lock now, for the log of the one that waits
  local name start max
  [ -s "$TURNS/now" ] || sleep 0.5 # it has only just got it
  if IFS='|' read -r name start max 2>/dev/null <"$TURNS/now" && [[ "$start" =~ ^[0-9]+$ && "$max" =~ ^[0-9]+$ ]]; then
    echo "$name, at work for $((($(date +%s) - start) / 60)) minutes (stopped after $((max / 60)))"
  else
    echo "another update"
  fi
}

hub_follows() { # the hub update has sent its files and restarts the hub next: a website in between would start on half of it
  local at
  at=$(cat "$TURNS/hub-files-in" 2>/dev/null) && [[ "$at" =~ ^[0-9]+$ ]] && [ $(($(date +%s) - at)) -lt "$HUB_FOLLOWS" ]
}

# Runs apart from the connection, in a session of its own, and holds the lock (fd 8, which the work itself doesn't get).
work_turn() { # <dir> <who> <limit> <command> <action> [args]
  local dir=$1 who=$2 limit=$3 start rc pid i
  shift 3
  start=$(date +%s)
  echo "$who|$start|$limit" >"$TURNS/now"
  exec 7<"$dir/in"
  rm -f "$dir/in" # it can hold a token
  ROKCT_TURN=held timeout --kill-after=60 "$limit" "$@" <&7 7<&- 8>&- &
  pid=$!
  exec 7<&-
  wait "$pid"
  rc=$?
  if [ $(($(date +%s) - start)) -ge "$limit" ] && { [ $rc -eq 124 ] || [ $rc -eq 137 ]; }; then
    # what it started may still be ending (the engine is told to take work again): a minute, then it goes too
    for ((i = 0; i < 60; i++)); do
      kill -0 -- "-$pid" 2>/dev/null || break
      sleep 1
    done
    kill -KILL -- "-$pid" 2>/dev/null
    echo "::error title=Update stopped::$who took longer than $((limit / 60)) minutes and was stopped, so that the next one can go. Run it again."
    rc=124
  fi
  case "$2:$rc" in
  extract-platform:0) date +%s >"$TURNS/hub-files-in" ;;
  control-plane:*) rm -f "$TURNS/hub-files-in" ;;
  esac
  rm -f "$TURNS/now"
  echo "$(date -u +%FT%TZ) $who: $([ $rc -eq 0 ] && echo done || echo "failed ($rc)") after $(($(date +%s) - start)) seconds" >>"$UPDATE_LOG"
  echo $rc >"$dir/rc.new" && mv "$dir/rc.new" "$dir/rc"
}

take_turn() { # <action> [args]: waits for its turn, has it done and passes on what it says and how it ended
  local who limit takes dir asked=$SECONDS said=-1 pause=0 reason line worker pos=0 size over quiet
  turn_of "$@"
  mkdir -p -m 0700 "$TURNS" || die "cannot make $TURNS"
  find "$TURNS" -mindepth 1 -maxdepth 1 -type d -mmin +1440 -exec rm -rf {} + # left by a run that was cut off
  dir=$(mktemp -d "$TURNS/run.XXXXXX") || die "cannot make a folder in $TURNS"
  # shellcheck disable=SC2064 # the folder of now
  trap "rm -rf '$dir'" EXIT
  case "$takes" in
  line)
    IFS= read -r line || true
    (umask 077 && printf '%s\n' "$line" >"$dir/in")
    ;;
  nothing) : >"$dir/in" ;;
  *) (umask 077 && cat >"$dir/in") || die "could not read what $who brings; nothing changed" ;;
  esac
  [ "$takes" != archive ] || gzip -t <"$dir/in" 2>/dev/null || die "the files for $who did not arrive whole; nothing changed"

  exec 8>>"$LOCK"
  while :; do
    # at once the first time, so that the log says straight away for whom it waits
    if flock -w "$pause" 8; then
      [ "$1" = site-up ] && hub_follows || break
      flock -u 8
      reason="the hub update, which has sent its files and starts in a moment"
      sleep 2
    else
      reason=$(whose_turn)
    fi
    [ $((SECONDS - asked)) -lt "$WAIT_MAX" ] || die "$who waited $((WAIT_MAX / 60)) minutes for $reason; nothing changed. Run it again."
    if [ $said -lt 0 ] || [ $((SECONDS - said)) -ge "$WAIT_SAYS" ]; then
      # a line that nobody reads any more ends the wait: the run was cancelled
      echo "One update at a time: $who waits for $reason" || exit 1
      said=$SECONDS
    fi
    pause=2
  done
  [ $said -lt 0 ] || echo "One update at a time: $who has its turn after $((SECONDS - asked)) seconds" || exit 1

  : >"$dir/out" # the loop below may look before the worker has begun
  setsid bash -c "$(declare -f work_turn); TURNS=$TURNS UPDATE_LOG=$UPDATE_LOG; work_turn \"\$@\"" work-turn \
    "$dir" "$who" "$limit" "$0" "$@" </dev/null >"$dir/out" 2>&1 &
  worker=$!
  exec 8>&-
  quiet=$SECONDS
  while :; do
    over=
    if [ -e "$dir/rc" ] || ! kill -0 "$worker" 2>/dev/null; then over=1; fi
    size=$(stat -c %s "$dir/out")
    if [ "$size" -gt "$pos" ]; then
      tail -c +$((pos + 1)) "$dir/out" | head -c $((size - pos)) || exit 1
      pos=$size quiet=$SECONDS
    elif [ $((SECONDS - quiet)) -ge 60 ]; then
      echo "($who is still at work)" || exit 1
      quiet=$SECONDS
    fi
    [ -z "$over" ] || break
    sleep 0.3
  done
  [ -e "$dir/rc" ] || die "$who ended without a word; look at the server"
  exit "$(cat "$dir/rc")"
}
if [ "${ROKCT_TURN:-}" != held ] && turn_of "$action" "$@"; then take_turn "$action" "$@"; fi

# The ingress page cache (rokct-ingress, X-Site-Cache) keeps pages up to 7 days and serves an expired one while it
# refreshes, so after a site deploy it would keep serving the old build's HTML (pointing at JS chunks the new
# container no longer has). Empty it once the new container has had a moment to start (2026-12-13: usesticks.com kept
# old pricing after sticks-web #97 deployed).
purge_site_cache() {
  sleep 8
  docker exec rokct-ingress sh -c 'rm -rf /var/cache/nginx/sites/*' 2>/dev/null || true
}

# Every TCP port that listens on an address of the outside world, not only on this machine or a private network.
open_doors() {
  ss -ltnH 2>/dev/null | awk '{print $4}' | sed -E 's/%[^]:]+//' |
    grep -vE '^(127\.|10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|169\.254\.|\[::1\]|\[fe80|\[f[cd])' | sed -E 's/.*:([0-9]+)$/\1/' | sort -nu
}

# --- The server's firewall (firewall-on, firewall-keep, firewall-off; run by .github/workflows/server-firewall.yml) ---
# Our own two chains and nothing else, so taking them out is always the whole way back. ROKCT-DOORS hangs at the end of
# INPUT (what the server itself answers); ROKCT-DOCKER hangs in DOCKER-USER, because a port that Docker publishes goes
# past INPUT. Both let through: answers to what the server asked, the server itself, its containers, and new connections
# to the server's doors and the login. Everything else from outside is dropped.
# The doors are what this server's own services publish (docker-compose.yml there), so another server gets its own, and a
# service added later is let in at the next deploy. A port that somebody publishes by hand is in no such list.
FW_KEPT=/etc/rokct/firewall-doors # the doors it was last switched on with, <port>/<tcp|udp> per line
CHOICES=/etc/rokct/server-doors   # "firewall on|off" and "guess-block on|off"; nothing there: a new server
service_doors() {
  (cd "$ROOT_DIR" && docker compose --profile sites config --format json 2>/dev/null) | python3 -c '
import json, sys
out = set()
for service in json.load(sys.stdin)["services"].values():
    for p in service.get("ports") or []:
        if str(p.get("published") or "") and not str(p.get("host_ip") or "").startswith(("127.", "::1")):
            first, _, last = str(p["published"]).partition("-")
            for port in range(int(first), int(last or first) + 1):
                out.add((port, p.get("protocol") or "tcp"))
print("\n".join("%d/%s" % d for d in sorted(out)))' 2>/dev/null | grep -E '^[0-9]+/(tcp|udp)$'
}
choose() { # <firewall|guess-block> <on|off>
  mkdir -p "$(dirname "$CHOICES")"
  grep -v "^$1 " "$CHOICES" 2>/dev/null >"$CHOICES.tmp"
  echo "$1 $2" >>"$CHOICES.tmp" && mv "$CHOICES.tmp" "$CHOICES"
}
chosen() {
  [ -f "$CHOICES" ] || {
    echo new
    return
  }
  awk -v what="$1" '$1 == what { got = $2 } END { print got ? got : "new" }' "$CHOICES"
}
guess_fault() { # the kind of fault in what fail2ban says, never its whole words
  local kind
  kind=$(grep -oE 'Have not found any log file for [A-Za-z0-9_-]+ jail|No section|Unable to read the filter|Errors in jail|ModuleNotFoundError|ImportError' | sort -u | paste -sd, -)
  echo "${kind:-another fault}"
}
# Is the login watched, and is whoever stands on the list really kept out? fail2ban also counts somebody as held up when
# the tool of its blocks isn't on this server (nft by its own choice), and lets them in (agent queue item 1145). Says "yes",
# or "no" with the reason; never an address, because the logs are public.
guess_is_on() {
  local with tool held rules one
  fail2ban-client status sshd >/dev/null 2>&1 || {
    echo no
    return 1
  }
  with=$(fail2ban-client get sshd actions 2>/dev/null | sed 1d)
  case "$with" in
  iptables*) tool=iptables ;;
  nftables*) tool=nft ;;
  *) tool= ;;
  esac
  if [ -z "$tool" ] || ! command -v "$tool" >/dev/null; then
    echo "no, they are only counted: the tool of its blocks is not on this server"
    return 1
  fi
  # looked at twice, a few seconds apart: somebody can come onto the list or leave it in between
  for one in first second; do
    held=$(fail2ban-client get sshd banip 2>/dev/null | tr -s ' \t' '\n' | grep .)
    [ -n "$held" ] || break
    if [ $tool = nft ]; then
      rules=$(nft list table inet f2b-table 2>/dev/null)
    else
      rules=$(
        iptables -w -S f2b-sshd 2>/dev/null
        ip6tables -w -S f2b-sshd 2>/dev/null
      )
    fi
    if grep -qwF -- "$held" <<<"$rules"; then break; fi
    if [ $one = second ]; then
      echo "no, they are only counted: nobody on its list is kept out"
      return 1
    fi
    sleep 3
  done
  echo yes
}
FW_UNIT=/etc/systemd/system/rokct-firewall.service
FW_UNDO=rokct-firewall-undo
login_ports() {
  # Ubuntu 24.04 makes this folder only when the first visitor comes, and sshd says nothing without it
  [ -d /run/sshd ] || install -d -m 0755 /run/sshd
  sshd -T 2>/dev/null | awk 'tolower($1)=="port" && $2 ~ /^[0-9]+$/ {print $2}' | sort -nu
}
fw_is_on() { iptables -w -C INPUT -j ROKCT-DOORS 2>/dev/null && ip6tables -w -C INPUT -j ROKCT-DOORS 2>/dev/null; }
fw_clear() {
  for t in iptables ip6tables; do
    while $t -w -D INPUT -j ROKCT-DOORS 2>/dev/null; do :; done
    while $t -w -D DOCKER-USER -j ROKCT-DOCKER 2>/dev/null; do :; done
    for c in ROKCT-DOORS ROKCT-DOCKER; do
      $t -w -F $c 2>/dev/null
      $t -w -X $c 2>/dev/null
    done
  done
  true
}
fw_fill() { # <login ports> <doors, as service_doors gives them>
  [ -n "$1" ] && [ -n "$2" ] || return 1
  fw_clear
  for t in iptables ip6tables; do
    $t -w -N ROKCT-DOORS && $t -w -N ROKCT-DOCKER || return 1
    $t -w -N DOCKER-USER 2>/dev/null # Docker makes it when it starts, and keeps what is in it
    for c in ROKCT-DOORS ROKCT-DOCKER; do
      $t -w -A $c -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN || return 1
      for i in lo docker0 br-+ veth+; do $t -w -A $c -i $i -j RETURN || return 1; done
    done
    # "is it there" and the messages that a connection needs to work, and the address the hosting company hands out
    if [ $t = iptables ]; then
      $t -w -A ROKCT-DOORS -p icmp -j RETURN && $t -w -A ROKCT-DOORS -p udp --dport 68 -j RETURN || return 1
    else
      $t -w -A ROKCT-DOORS -p ipv6-icmp -j RETURN && $t -w -A ROKCT-DOORS -p udp --dport 546 -j RETURN || return 1
    fi
    for port in $1; do $t -w -A ROKCT-DOORS -p tcp --dport "$port" -j RETURN || return 1; done
    for door in $2; do $t -w -A ROKCT-DOORS -p "${door#*/}" --dport "${door%/*}" -j RETURN || return 1; done
    # the port as the visitor asked for it: Docker has already changed it to the container's own
    for door in $2; do
      $t -w -A ROKCT-DOCKER -p "${door#*/}" -m conntrack --ctorigdstport "${door%/*}" --ctdir ORIGINAL -j RETURN || return 1
    done
    $t -w -A ROKCT-DOORS -j DROP && $t -w -A ROKCT-DOCKER -j DROP || return 1
    # last in INPUT, so that a block on somebody (fail2ban puts its own first) still holds
    $t -w -I DOCKER-USER -j ROKCT-DOCKER && $t -w -A INPUT -j ROKCT-DOORS || return 1
  done
}

case "$action" in
# Hash of this wrapper and the control-plane script; the deploy compares it with the repo copy.
version)
  cat "$WRAPPER" "$CONTROL_PLANE" | sha256sum | cut -d' ' -f1
  ;;
prepare-static)
  mkdir -p "$ROOT_DIR/sites/static"
  ;;
# One file the deploy writes whole from stdin (values never printed). Only these names are allowed.
write-env)
  [ $# -eq 1 ] || die "write-env needs one file name"
  case "$1" in
  site-conf.env)
    umask 077
    mkdir -p "$ROOT_DIR" && cat >"$ROOT_DIR/site-conf.env.tmp" && mv "$ROOT_DIR/site-conf.env.tmp" "$ROOT_DIR/site-conf.env"
    ;;
  gateway.env | github-app.env)
    umask 077
    cat >"$ROOT_DIR/$1"
    ;;
  # In business mode the hub is Sticks Platforms at sp.<base>, not the platform's address the deploy sends.
  engine-hub.env)
    umask 077
    base=
    ! grep -q '^PULSAR_MULTI_TENANT=1$' "$ROOT_DIR/.env" 2>/dev/null || base=$(sed -n 's/^PULSAR_TENANT_BASE_DOMAIN=\([a-z0-9.-]*\)$/\1/p' "$ROOT_DIR/.env" | tail -1)
    sed ${base:+-e "s/^STICKS_HUB_SITE=.*/STICKS_HUB_SITE=sp.$base/"} -e '' >"$ROOT_DIR/$1"
    ;;
  *) die "file not allowed: $1" ;;
  esac
  ;;
# Hub mail, passwords and PLATFORM_DOMAIN/TENANT_DOMAIN into platform/.env, as KEY=VALUE lines on stdin.
merge-hub-env)
  PY=$(
    cat <<'PYEOF'
import os, re, sys
allowed = re.compile(r'^(SMTP_(SERVER|PORT|USERNAME|PASSWORD)|DB_PASSWORD|ADMIN_PASSWORD|ADMIN_EMAIL|PORTABILLING_(URL|USERNAME|PASSWORD)|EMAIL_ENCRYPTION_KEY|SITE_NAME|TENANT_DOMAIN|MONOREPO_PAT|(GOOGLE_OAUTH|MS_GRAPH|QBO|XERO)_CLIENT_(ID|SECRET)|OAUTH_CALLBACK_BASE|GOOGLE_(STICKS_MAP_KEY|MAP_PICTURE_(KEY|SECRET))|SIGNUP_TOKEN|BACKUP_PASSPHRASE|ANTHROPIC_COST_KEY|ROOM(_(WARN|ACT|DOWN_TO)_PERCENT)?|COLD_(MOVE|ENDPOINT|BUCKET|ACCESS_KEY|SECRET_KEY|REGION|AGE_DAYS|MIN_KB))$')
p = "/home/frappe/PlatformStack/platform/.env"
new = {}
for l in sys.stdin:
    if "=" not in l:
        continue
    k, v = l.rstrip("\n").split("=", 1)
    if not allowed.match(k):
        sys.stderr.write("merge-hub-env: key not allowed: " + k + "\n")
        sys.exit(2)
    if k == "ADMIN_PASSWORD":
        # An empty one keeps the last (without any, compose starts nothing). Read as signin_smoke.py reads it, and
        # quoted for compose, which would take a $, a # or a quote in it for its own.
        v = v.strip()
        if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if not v.strip():
            continue
        v = '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'
    new[k] = v
old = open(p).read().splitlines() if os.path.exists(p) else []
keep = [l for l in old if l.split("=", 1)[0] not in new]
os.umask(0o077)
open(p, "w").write("\n".join(keep + [k + "=" + v for k, v in new.items()]) + "\n")
os.chmod(p, 0o600)
PYEOF
  )
  python3 -c "$PY"
  ;;
extract-platform)
  mkdir -p "$ROOT_DIR" && tar -xz --no-same-owner -C "$ROOT_DIR"
  ;;
# Each file is finished beside the live one and then moved over it: with the website's own sign-in secret and, where it
# had one, its sign-up token and its mail login (auth-secrets, signup-token and site-mail, which follow, make what is new). So a website that starts
# after a deploy that was cut off here still finds a whole file.
extract-sites-env)
  umask 077
  s="$ROOT_DIR/sites"
  mkdir -p "$s" && n=$(mktemp -d "$s/.new-env.XXXXXX") && tar -xz --no-same-owner -C "$n" &&
    for f in "$n"/*.env; do
      [ -f "$f" ] || continue
      b=${f##*/}
      if [ -s "$s/.auth_secret_${b%.env}" ] && ! grep -q '^AUTH_SECRET=' "$f"; then
        echo "AUTH_SECRET=$(cat "$s/.auth_secret_${b%.env}")" >>"$f"
      fi
      if grep -q '^ROKCT_ADMIN_API_KEY=signup' "$s/$b" 2>/dev/null; then
        sed -i '/^ROKCT_ADMIN_API_\(KEY\|SECRET\)=/d' "$f" && grep -E '^ROKCT_ADMIN_API_(KEY|SECRET)=' "$s/$b" >>"$f"
      fi
      if [ -s "$s/.mail_login_${b%.env}" ] && grep -q '^SMTP_USER=site-' "$s/$b" 2>/dev/null; then
        sed -i '/^SMTP_\(HOST\|PORT\|USER\|PASS\)=/d' "$f" && grep -E '^SMTP_(HOST|PORT|USER|PASS)=' "$s/$b" >>"$f"
      fi
      mv "$f" "$s/$b" || exit 1
    done
  rc=$?
  [ -z "${n:-}" ] || rm -rf "$n"
  exit $rc
  ;;
auth-secrets)
  cd "$ROOT_DIR/sites" && umask 077 && for f in *.env; do
    n=${f%.env}
    [ -s ".auth_secret_$n" ] || openssl rand -base64 32 >".auth_secret_$n"
    grep -q '^AUTH_SECRET=' "$f" || echo "AUTH_SECRET=$(cat ".auth_secret_$n")" >>"$f"
  done
  ;;
# The hub's sign-up token (core IGNITION_SIGNUP_TOKEN): made once on the server and kept (sites/.signup_token),
# written to the hub's .env as SIGNUP_TOKEN and appended to the env file of each named site (sites.json
# "signup": true) as the credentials its sign-up provisions under. It reaches only the sign-up cmds, never the
# admin login. Never printed: this repo is public and so are its run logs.
# A login of its own on our mail server for each website named here ("mail": true in sites.json), so that its forms can
# send. Made once on this server and kept, as the sign-in secrets are; never printed. The mail server reads the list of
# logins per connection, so it is not restarted, and its other logins stay as they are.
# To take one away: "mail": false, delete sites/.mail_login_<name> and its line in the mail server's /etc/exim4/passwd.
site-mail)
  for n in "$@"; do [[ "$n" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "bad site name"; done
  cd "$ROOT_DIR" && umask 077 || exit 1
  host=$(sed -n 's/^SMTP_SERVER=//p' .env 2>/dev/null | tail -n 1 | tr -d "\"' \r")
  [[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9.-]{1,252}$ ]] || die "the server has no mail server set (SMTP_SERVER); no website was given a login"
  id=$(docker compose ps -q hub-mail 2>/dev/null)
  [ -n "$id" ] || die "the mail server isn't running; no website was given a login"
  for n in "$@"; do
    [ -f "sites/$n.env" ] || continue
    keep="sites/.mail_login_$n"
    [ -s "$keep" ] || printf 'site-%s:%s\n' "$n" "$(openssl rand -hex 24)" >"$keep"
    login=$(cat "$keep") && user=${login%%:*} pass=${login#*:}
    hash=$(printf %s "$pass" | openssl passwd -6 -stdin) && [ -n "$hash" ] &&
      printf '%s:%s\n' "$user" "$hash" | docker exec -i "$id" sh -c '
        set -e; umask 077; f=/etc/exim4/passwd; IFS= read -r line; touch "$f"
        { grep -v "^${line%%:*}:" "$f" || true; printf "%s\n" "$line"; } >"$f.new"
        chown root:Debian-exim "$f.new"; chmod 640 "$f.new"; mv "$f.new" "$f"' ||
      die "the mail server didn't take the login of website $n"
    sed -i '/^SMTP_\(HOST\|PORT\|USER\|PASS\)=/d' "sites/$n.env"
    printf 'SMTP_HOST=%s\nSMTP_PORT=587\nSMTP_USER=%s\nSMTP_PASS=%s\n' "$host" "$user" "$pass" >>"sites/$n.env"
    echo "website $n has its login on the mail server"
  done
  ;;
signup-token)
  for n in "$@"; do [[ "$n" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "bad site name"; done
  cd "$ROOT_DIR/sites" && umask 077 &&
    { [ -s .signup_token ] || printf 'signup%s:%s\n' "$(openssl rand -hex 8)" "$(openssl rand -hex 24)" >.signup_token; } &&
    tok=$(cat .signup_token) && printf 'SIGNUP_TOKEN=%s\n' "$tok" | "$0" merge-hub-env &&
    for n in "$@"; do
      [ -f "$n.env" ] || continue
      sed -i '/^ROKCT_ADMIN_API_\(KEY\|SECRET\)=/d' "$n.env"
      printf 'ROKCT_ADMIN_API_KEY=%s\nROKCT_ADMIN_API_SECRET=%s\n' "${tok%%:*}" "${tok#*:}" >>"$n.env"
    done
  ;;
# Read-only sign-up check for the signup-ops workflow (public logs): yes/no for each place the sign-up token should
# be, then one gateway call from inside the hub with that token and an empty plan, which the hub must refuse as a
# validation error (status and the hub's short message only). Never prints the token or any record.
signup-diag)
  cd "$ROOT_DIR" || die "no platform dir"
  echo "token file: $([ -s sites/.signup_token ] && echo yes || echo no)"
  echo "hub .env: $(grep -q '^SIGNUP_TOKEN=.' .env && echo yes || echo no)"
  echo "sticks env file: $(grep -q '^ROKCT_ADMIN_API_KEY=.' sites/sticks.env 2>/dev/null && echo yes || echo no)"
  echo "hub container: $(docker compose exec -T app sh -c '[ -n "$IGNITION_SIGNUP_TOKEN" ] && [ -n "$IGNITION_SIGNUP_CMDS" ] && echo yes || echo no' 2>/dev/null || echo unknown)"
  echo "sticks container: $(docker compose --profile sites exec -T site-sticks sh -c '[ -n "$ROKCT_ADMIN_API_KEY" ] && echo yes || echo no' 2>/dev/null || echo unknown)"
  docker compose exec -T app python - <<'PY' 2>/dev/null || echo "probe: could not run"
import json, os, urllib.request, urllib.error
url = "http://127.0.0.1:%s/api/method/rokct.platform.api" % os.environ.get("PULSAR_PORT", "8000")
auth = "token " + os.environ.get("IGNITION_SIGNUP_TOKEN", "")
# Only what the hub refuses before it writes anything. It also asked for a paid plan as "Signup Check <code>", and each run
# left that customer and its subscription on the live hub (queue item 575; Ray 2026-12-23: "customers already has few non existing").
for label, payload in (("empty", {"plan": ""}),):
    body = json.dumps({"cmd": "control:provision_new_tenant", "payload": payload}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json", "Authorization": auth})
    try:
        r = urllib.request.urlopen(req, timeout=60); code, text = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, text = e.code, e.read()
    try:
        d = json.loads(text)
        m = d.get("message")
        # Only the alert's title (a fixed heading such as "Invalid Choice"), never its message, which can name an email or company.
        al = m.get("alert") if isinstance(m, dict) and isinstance(m.get("alert"), dict) else d.get("alert") or {}
        msg = d.get("error") or d.get("exception") or al.get("title") or (m.get("status") if isinstance(m, dict) else "") or ""
    except Exception:
        msg = ""
    print("probe %s: HTTP %s %s" % (label, code, str(msg)[:200].replace("\n", " ")))
# Capacity summary (counts and field names only): the hub's own admin login, read-only fleet board.
try:
    lb = json.dumps({"usr": "Administrator", "pwd": os.environ.get("IGNITION_ADMIN_PASSWORD", "")}).encode()
    lr = urllib.request.Request(url.rsplit("/", 1)[0] + "/login", lb, {"Content-Type": "application/json"})
    lj = json.loads(urllib.request.urlopen(lr, timeout=30).read())
    tok = lj.get("token") or (lj.get("message") or {}).get("token")
    print("capacity: login %s" % ("ok" if tok else "no token"))
    fr = urllib.request.Request(url,
        json.dumps({"cmd": "control:fleet_board", "payload": {}}).encode(),
        {"Content-Type": "application/json", "Authorization": "token %s" % tok})
    board = json.loads(urllib.request.urlopen(fr, timeout=60).read()).get("message")
    print("capacity keys: %s" % (sorted(board.keys()) if isinstance(board, dict) else type(board).__name__))
    rows = []
    def walk(x):
        if isinstance(x, dict):
            if "docker_type" in x or "max_dockers" in x:
                rows.append(x)
            for v in x.values(): walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk(board)
    from collections import Counter
    c = Counter((r.get("docker_type"), r.get("state"), r.get("hosting_tier"), r.get("heartbeat_status") or "-") for r in rows if "docker_type" in r)
    for k, n in sorted(c.items(), key=lambda kv: str(kv[0])):
        print("dockers %s x%d" % (k, n))
    print("servers: %s" % [(r.get("max_dockers"), r.get("accepting") if "accepting" in r else "?") for r in rows if "max_dockers" in r])
except Exception as e:
    # Say which step failed and the HTTP code, never the reply's body (it can carry a token or an address).
    print("capacity: could not read (%s%s)" % (type(e).__name__, (" HTTP %s" % e.code) if hasattr(e, "code") else ""))
PY
  ;;
# The made-up customers that our own checks left in the live hub's books (Ray 2026-12-24: "Yes, delete those"): every
# "Signup Check <code>" of the sign-up check above, with the unpaid subscription it made, and two that a session typed by
# hand. By whole name only. -count changes nothing and says whether each one is what we think it is. -delete makes a
# backup first and reads it back, then removes exactly as many as -count said (both numbers are given to it), in one
# go or not at all. Anything unexpected (a payment, a business, another record that names one) stops it. The logs are
# public: counts and kinds of record only.
test-customers-count | test-customers-delete)
  if [ "$action" = test-customers-delete ]; then
    [[ "$*" =~ ^[0-9]{1,2}\ [0-9]{1,2}$ ]] || die "test-customers-delete needs the two numbers that test-customers-count gave"
  else
    [ $# -eq 0 ] || die "test-customers-count takes nothing"
  fi
  cd "$ROOT_DIR" || die "no platform dir"
  if [ "$action" = test-customers-delete ]; then
    # a folder of its own: the backups that the hub's updates keep stay as they are
    HUB_DB_BACKUPS=/var/backups/rokct/test-customers bash scripts/hub_db_backup.sh >/dev/null 2>&1 || die "no backup could be made; nothing changed"
    echo "backup made and read back: yes"
  fi
  docker compose exec -T -u pulsar app python - "$@" <<'PY' 2>/dev/null
import contextlib, hashlib, json, os, re, sys

SIGNUP = re.compile(r"Signup Check [0-9a-f]{6}")
SIGNUP_EMAIL = re.compile(r"signup-check-[0-9a-f]{8}@example\.com")
BY_HAND = ("Probe Zy Check", "Probe Zz Check")
UNPAID = ("Provisioning", "Setup Failed", "Trialing", "Active", "Free", "Past Due", "Grace Period", "Suspended", "Canceled", "Dropped")
SECRET, WALLET, STORY = "Pulsar Secret", "Customer Wallet", "Engram"
MOST = 20


class Stop(Exception):
    """Its text holds counts and kinds of record only."""


def yes(value):
    return "yes" if value else "no"


def is_test(row):
    name = str(row.get("customer_name") or "")
    return name == row["name"] and (name in BY_HAND or bool(SIGNUP.fullmatch(name)))


def rows(store, doctype):
    return {r["name"]: r for r in store.own_rows_of(doctype)}


def companions(store, customers, subs):
    """What the hub itself makes with each of them and nobody else uses: a subscription's own key, a customer's empty
    wallet, and the "created by" line of each. {(kind, name): row}"""
    from pulsar.engram import engram_name
    mine = {(WALLET, n): r for n, r in rows(store, WALLET).items() if r.get("customer") in customers}
    stories = {engram_name(d, n) for d, names in (("Customer", customers), ("Company Subscription", subs),
                                                  (WALLET, [n for _, n in mine])) for n in names}
    mine.update({(SECRET, n): r for n, r in rows(store, SECRET).items() if n.split("::")[:2] in [["Company Subscription", s] for s in subs]})
    mine.update({(STORY, n): r for n, r in rows(store, STORY).items() if n in stories})
    return mine


def look_for(store, words, mine=()):
    """{kind of record: how many} of every record, in every business and in the platform's own books, with one of these words
    anywhere in it; ``mine`` are the ones of Sticks Platforms not to count."""
    from pulsar import platform_workspaces, tenancy, tenant_hosts
    from pulsar.sql_store import TABLE
    keys = [platform_workspaces.home(), tenancy.PLATFORM]
    keys += [k for k in tenant_hosts.businesses(store) if k not in keys]
    found = {}
    for key in keys if words else ():
        with tenancy.use(key):
            for r in store.db.all('SELECT doctype, name FROM "%s" WHERE tenant = %%s AND (%s)' % (
                    TABLE, " OR ".join(["position(%s in lower(data)) > 0"] * len(words))), [key] + [w.lower() for w in words]):
                if key != keys[0] or (r["doctype"], r["name"]) not in mine:
                    kind = "%s%s" % (r["doctype"], "" if key == keys[0] else " (elsewhere)")
                    found[kind] = found.get(kind, 0) + 1
    return found


def look(store):
    """(the customers, their subscriptions, what the hub made with them, what doesn't fit). Run as Sticks Platforms, whose books they stand in."""
    odd = []
    customers = {n: r for n, r in rows(store, "Customer").items() if is_test(r)}
    subs = {n: r for n, r in rows(store, "Company Subscription").items() if r.get("customer") in customers}
    signup = [r for n, r in customers.items() if n not in BY_HAND]
    print('customers "Signup Check <code>": %d, of these with the check\'s own made-up email: %d' % (
        len(signup), sum(1 for r in signup if SIGNUP_EMAIL.fullmatch(str(r.get("customer_primary_email") or "")))))
    for name in BY_HAND:
        print('customer "%s": %s' % (name, yes(name in customers)))
    states = {}
    for r in subs.values():
        state = r.get("status") if r.get("status") in UNPAID else "another"
        states[state] = states.get(state, 0) + 1
    print("their subscriptions: %d%s" % (len(subs), "".join(", %s %d" % kv for kv in sorted(states.items()))))
    if any(not SIGNUP_EMAIL.fullmatch(str(r.get("customer_primary_email") or "")) for r in signup):
        odd.append("one has an email that the check never made up")
    if len(customers) > MOST or len(subs) > MOST:
        odd.append("there are more than %d" % MOST)
    if any(r.get("business") for r in subs.values()):
        odd.append("a subscription has a business")
    made = companions(store, customers, subs)
    kinds = {d: sum(1 for k, _ in made if k == d) for d in (WALLET, SECRET, STORY)}
    print("made by the hub with them: wallets %d, keys %d, history lines %d" % tuple(kinds.values()))
    if any(float(r.get("balance") or 0) for (d, _), r in made.items() if d == WALLET):
        odd.append("a wallet has money in it")
    emails = {str(r.get("customer_primary_email") or "").strip().lower() for r in customers.values()} - {""}
    shared = [r for n, r in rows(store, "Customer").items() if n not in customers and str(r.get("customer_primary_email") or "").strip().lower() in emails]
    if shared:
        odd.append("another customer has the same email")
    found = look_for(store, sorted(set(customers) | set(subs) | emails | {n for d, n in made if d == WALLET}),
                     {("Customer", n) for n in customers} | {("Company Subscription", n) for n in subs} | set(made))
    print("other records that name one: %s" % (", ".join("%s %d" % kv for kv in sorted(found.items())) or "none"))
    if found:
        odd.append("other records name one")
    return customers, subs, made, odd


def others(store, customers, subs):
    """A fingerprint of every other customer and subscription."""
    return {(d, n): hashlib.sha256(json.dumps(r, sort_keys=True, default=str).encode()).hexdigest()
            for d, gone in (("Customer", customers), ("Company Subscription", subs)) for n, r in rows(store, d).items() if n not in gone}


def remove(reg, expected):
    from pulsar import sdk_fx_v16 as fx
    store = reg.store
    with store.transaction():
        customers, subs, made, odd = look(store)
        if odd:
            raise Stop("; ".join(odd))
        if (len(customers), len(subs)) != expected:
            raise Stop("not as many as the count said")
        before = others(store, customers, subs)
        with contextlib.redirect_stdout(sys.stderr):
            for kind, name in [k for k in made if k[0] == SECRET]:
                store.delete(kind, name)
            for kind, names in (("Company Subscription", subs), (WALLET, [n for d, n in made if d == WALLET]), ("Customer", customers)):
                for name in names:
                    fx.delete_doc(kind, name)
            for kind, name in companions(store, customers, subs) | {k: None for k in made if k[0] == STORY}:
                if kind == STORY:
                    store.delete(kind, name)  # last: each removal above writes a line in it
        if any(look_for(store, sorted(set(customers) | set(subs) | {n for d, n in made if d == WALLET})).values()):
            raise Stop("something of them would stay behind")
        if others(store, (), ()) != before:
            raise Stop("another customer or subscription would have changed")
    return customers, subs, before


def main(args):
    os.environ.pop("PULSAR_STATUS_FILE", None)  # the hub's own note of its last start is not ours to touch
    done = "stopped, nothing removed"
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar import db, http_api, platform_workspaces, tenancy
            from pulsar.ignition import pulsar_api
            env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
            url = pulsar_api.db_url(os.environ.get("IGNITION_ROOT", "/srv/pulsar"), env)
            if not url.startswith("postgres") or not tenancy.enabled():
                raise RuntimeError("not the one site")
            options = "-c%20statement_timeout%3D60000" + ("" if args else "%20-c%20default_transaction_read_only%3Don")
            database = db.connect(url + ("&" if "?" in url else "?") + "options=" + options)
            database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
            reg = pulsar_api.make_registry(database)
        with tenancy.use(platform_workspaces.home()), http_api.as_administrator(reg):
            if not args:
                customers, subs, _, odd = look(reg.store)
                print("every one is ours to delete: %s" % (yes(not odd) if customers else "there is none"))
                if odd:
                    print("stop: %s" % "; ".join(odd))
                return 1 if odd else 0
            customers, subs, before = remove(reg, tuple(int(a) for a in args))
            done = "removed, but the look afterwards failed"
            left = others(reg.store, (), ())
            print("removed: %d customers, %d subscriptions" % (len(customers), len(subs)))
            print("still there: %d of them; every other customer and subscription is there and unchanged: %s" % (
                sum(1 for _, n in left if n in customers or n in subs), yes(all(left.get(k) == v for k, v in before.items()))))
            return 0
    except Stop as e:
        print("stopped, nothing removed: %s" % e)
    except Exception as e:  # the kind of error only: its text can hold a record
        print("%s (%s)" % (done, type(e).__name__))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
PY
  exit $?
  ;;
# Ray's own businesses on the one site (Ray 2026-12-25: "Cortex should have been added already and polaris and
# supacharge", then "Go on. Juvo stay out Polaris in"): the hub's control:setup_own_businesses (RokctAI/control fleet
# lib/own_businesses.py). -look changes nothing, on a read-only connection, and says what it would make. -add makes a
# backup first and reads it back, then makes what is missing; a second run makes nothing new. The logs are public: each
# business's short name with yes/no and counts only, never an email, address or error text.
# The hub's own processes know the Sticks engine from their start script; a command beside them doesn't, so it is named
# here as admin_password.sh does. Without it the engine never heard of the three made on 2026-12-25, and Ray's home said
# that some of his team didn't load.
#
# coupon-ends-look and coupon-ends-set <yyyy-mm-dd> (Ray 2026-12-27, for somebody who tries Sticks: "They won't add card",
# "Until 18 Jan"): the hub's own control:coupon_just_ends, for as long as no app has the switch. The one free coupon that
# isn't our own businesses' ends on that day with no card emails, for who signed up already too. Of several it is the one that was used; with more than one of those it
# changes nothing. Public logs: how many coupons fit, how often it was used and the day, never the code or a name.
own-businesses-look | own-businesses-add | coupon-ends-look | coupon-ends-set)
  day=
  if [ "$action" = coupon-ends-set ]; then
    [ $# -eq 1 ] && [[ "$1" =~ ^20[0-9]{2}-[01][0-9]-[0-3][0-9]$ ]] || die "coupon-ends-set takes the last free day, such as 2027-01-18"
    day=$1
  else
    [ $# -eq 0 ] || die "$action takes nothing"
  fi
  cd "$ROOT_DIR" || die "no platform dir"
  if [ "$action" = own-businesses-add ] || [ "$action" = coupon-ends-set ]; then
    HUB_DB_BACKUPS=/var/backups/rokct/own-businesses bash scripts/hub_db_backup.sh >/dev/null 2>&1 || die "no backup could be made; nothing changed"
    echo "backup made and read back: yes"
  fi
  docker compose exec -T -u pulsar \
    -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
    -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 app python - "$action" $day <<'PY' 2>/dev/null
import contextlib, os, sys

BUSINESSES, COUPON = "control:setup_own_businesses", "control:coupon_just_ends"


def show(out):
    if "coupons" in out:
        print("free coupons it could be: %d%s" % (out["coupons"], "" if out["coupons"] == 1 else "; it has to be one, so nothing is changed"))
        if out["coupons"] == 1:
            print("used: %d; the last free day is the same for everybody: %s; it just ends, with no card emails: %s; changed now: %s" % (
                out["uses"], out["ends_on"] or "no", "yes" if out["just_ends"] else "no", "yes" if out["changed"] else "no"))
        return
    print("business mode: %s; coupon: %s" % ("on" if out.get("business_mode") else "off", out.get("coupon_state")))
    for row in out.get("businesses") or ():
        print("%s: %s, subscription %s, on the one site %s, still needed %d" % (
            row.get("business"), "nothing to do" if str(row.get("action")).startswith("nothing") else "to make",
            "yes" if row.get("subscription") else "no", "yes" if row.get("business_row") else "no",
            len(row.get("needs") or ())))
    if "made" in out:
        print("made now: %s" % (", ".join(out["made"]) or "none"))
        print("could not be made: %s" % (", ".join(sorted(out.get("failed") or {})) or "none"))


def main(action, day=None):
    add = action in ("own-businesses-add", "coupon-ends-set")
    cmd = COUPON if action.startswith("coupon") else BUSINESSES
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar import db, http_api, platform_workspaces, tenancy
            from pulsar.ignition import pulsar_api, services
            from pulsar.tenant_guards import file_conf
            env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
            url = pulsar_api.db_url(os.environ.get("IGNITION_ROOT", "/srv/pulsar"), env)
            if not url.startswith("postgres") or not tenancy.enabled():
                raise RuntimeError("not the one site")
            options = "-c%20statement_timeout%3D60000" + ("" if add else "%20-c%20default_transaction_read_only%3Don")
            database = db.connect(url + ("&" if "?" in url else "?") + "options=" + options)
            database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
            root = os.environ.get("IGNITION_ROOT", "/srv/pulsar")
            reg = services.attach_services(pulsar_api.make_registry(database), root, env)  # as the hub itself starts
            if os.environ.get("PULSAR_SITE_CONFIG"):  # the hub's own settings: its role, the engine's key
                reg.conf = file_conf(os.environ["PULSAR_SITE_CONFIG"])
            fn = http_api.WHITELIST[cmd]["fn"]
        with tenancy.use(platform_workspaces.home()), http_api.as_administrator(reg):
            with contextlib.redirect_stdout(sys.stderr):
                out = fn(ends_on=day) if cmd == COUPON else fn(apply=1 if add else 0)
        show(out)
        return 1 if out.get("failed") or (day and not out["changed"]) else 0
    except KeyError:
        print("the hub has no %s yet" % cmd)
    except Exception as e:  # the kind of error and its fixed heading only: its text can hold a record
        title = getattr(e, "title", "") or ""  # a fixed heading such as "Business Mode Off", never the message
        print("stopped (%s%s)" % (type(e).__name__, ": " + str(title)[:60] if title else ""))
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
PY
  exit $?
  ;;
# Do Ray's own businesses have their teams of Sticks (Ray 2026-12-27: "Why my businesses still don't have sticks")? The
# engine makes them when the platform's owner opens a business in the app; this only counts, on a read-only connection.
# A member counts when it is there, not archived, and has its chat and its computer. The logs are public: each business's
# short name with yes/no and counts, never a Stick's name.
own-teams-look)
  [ $# -eq 0 ] || die "own-teams-look takes nothing"
  docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=20000' "${HUB_DB_CONTAINER:-platform-db-1}" \
    psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d sticks_shared <<'SQL' 2>/dev/null || die "the Sticks could not be counted"
WITH stick AS (
  SELECT "spaceId" AS space, "spawnKey" AS key, "archivedAt" IS NULL AS here,
         "computerId" IS NOT NULL AND EXISTS (SELECT 1 FROM threads t WHERE t."botId" = b.id) AS ready,
         coalesce("modelId" LIKE 'claude-sonnet-%', false) AS everyday,
         "spawnKey" LIKE 'chief-of-staff:%' OR "spawnKey" = 'sticks-hub-senior-chief-of-staff'
           OR EXISTS (SELECT 1 FROM sticks_chief_models g WHERE g.bot_id = b.id) AS chief
  FROM bots b),
team AS (
  SELECT split_part(key, ':', 2) AS business, space, count(*) FILTER (WHERE here AND ready) AS good, count(*) AS made
  FROM stick WHERE key LIKE 'preset-team:%' GROUP BY 1, 2)
SELECT own.name || ': chief of staff ' ||
       CASE WHEN EXISTS (SELECT 1 FROM stick s WHERE s.space = team.space AND s.key LIKE 'chief-of-staff:%' AND s.here AND s.ready)
            THEN 'yes' ELSE 'no' END ||
       CASE WHEN EXISTS (SELECT 1 FROM stick s WHERE s.space = team.space AND s.chief AND s.here AND NOT s.everyday)
            THEN ', not on Everyday' ELSE '' END ||
       ', other Sticks of its team ' || coalesce(team.good, 0) || ' of ' || coalesce(team.made, 0) || ' made'
FROM (VALUES (1, 'supacharge'), (2, 'cortex'), (3, 'polaris')) AS own (place, name)
LEFT JOIN team ON team.business = own.name ORDER BY own.place, team.space;
SELECT 'every business and the hub: chiefs of staff ' || count(*) || ', on Everyday ' || count(*) FILTER (WHERE everyday)
FROM (SELECT coalesce("modelId" LIKE 'claude-sonnet-%', false) AS everyday FROM bots b
      WHERE "archivedAt" IS NULL AND ("spawnKey" LIKE 'chief-of-staff:%' OR "spawnKey" = 'sticks-hub-senior-chief-of-staff'
        OR EXISTS (SELECT 1 FROM sticks_chief_models g WHERE g.bot_id = b.id))) c;
SQL
  ;;
# Did last night's summaries run (Sticks release 1.28.0: in the night each Stick sums up its chat of the day before)? Read
# only: how many chats with something from before today are in their summary, and from the engine's own log how many looks
# of the night met a fault. The logs are public: counts only, never a chat, a name or the reason.
night-summaries-look)
  [ $# -eq 0 ] || die "night-summaries-look takes nothing"
  docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=20000' "${HUB_DB_CONTAINER:-platform-db-1}" \
    psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d sticks_shared <<'SQL' 2>/dev/null || die "the summaries could not be counted"
WITH night AS (
  SELECT date_trunc('day', now() AT TIME ZONE 'Africa/Johannesburg') AT TIME ZONE 'Africa/Johannesburg' AT TIME ZONE 'UTC' AS began),
chat AS (
  SELECT coalesce(t."historyCompactedUpToSeq", -1) AS summed,
         (SELECT max(m.seq) FROM messages m, night WHERE m."threadId" = t.id AND m."createdAt" < began AND m."createdAt" >= began - interval '8 days') AS last
  FROM threads t JOIN bots b ON b.id = coalesce(t."botId", t."memberBotId")
  WHERE b."archivedAt" IS NULL AND NOT EXISTS (SELECT 1 FROM sticks_lesson_runs l WHERE l.stick_id = b.id))
SELECT 'Chats with something from before today: ' || count(*) || ', in their summary: ' || count(*) FILTER (WHERE summed >= last)
FROM chat WHERE last IS NOT NULL;
SQL
  since=$(date -u -d 'TZ="Africa/Johannesburg" 00:00' '+%F %T UTC') || die "the night could not be worked out"
  journalctl CONTAINER_NAME=rokct-sticks-engine --since "$since" -o cat --no-pager 2>/dev/null |
    awk '/the night.s chat summaries(: some)? failed/ { bad++; next } /the night.s chat summaries/ { good++ }
      END { printf "Looks since midnight that made a summary or left one for later: %d, looks with a fault: %d\n", good, bad }'
  ;;
# Ray's own businesses on the list of the platform's own administrator (Ray 2026-12-25: "Link them"), so they show as
# rows on his home: core platform_workspaces.add for Supacharge, Cortex Agency and Polaris. Safe to repeat; the way back
# is api.platform.remove_business. A business that is not on the one site is left out and named. Public logs: short
# names and yes/no only, never his email.
own-businesses-link)
  [ $# -eq 0 ] || die "$action takes nothing"
  cd "$ROOT_DIR" || die "no platform dir"
  docker compose exec -T -u pulsar app python - <<'PY' 2>/dev/null
import contextlib, os, sys

KEYS = ("supacharge", "cortex", "polaris")


def main():
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar import db, platform_workspaces as pw, tenancy, tenant_hosts
            from pulsar.ignition import pulsar_api
            env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
            url = pulsar_api.db_url(os.environ.get("IGNITION_ROOT", "/srv/pulsar"), env)
            if not url.startswith("postgres") or not tenancy.enabled():
                raise RuntimeError("not the one site")
            database = db.connect(url + ("&" if "?" in url else "?") + "options=-c%20statement_timeout%3D60000")
            database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
            store = pulsar_api.make_registry(database).store
            admin = pw.own_admin()
            if not admin or not pw.is_admin(store, admin):
                print("the platform's own administrator: not found, nothing linked")
                return 1
            there = set(tenant_hosts.businesses(store))
            before = set(pw.businesses_of(store, admin))
        missing = []
        for key in KEYS:
            if key not in there:
                missing.append(key)
                continue
            with contextlib.redirect_stdout(sys.stderr):
                pw.add(store, admin, key, by=admin)
        after = set(pw.businesses_of(store, admin))
        for key in KEYS:
            print("%s: on his list %s%s" % (key, "yes" if key in after else "no",
                                          " (already)" if key in before else ""))
        print("not on the one site, left out: %s" % (", ".join(missing) or "none"))
        print("businesses on his list: %d" % len(after))
        return 1 if missing else 0
    except Exception as e:  # the kind of error only: its text can hold a record
        print("stopped (%s)" % type(e).__name__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
PY
  exit $?
  ;;
# Read-only look inside the hub for the hub-check workflow and after each deploy (agent queue item 543): do the timed
# jobs run, did the last update finish, does mail wait, which automations are on, is our phone host filled in, does
# a business still stand here whose owner has left, did one of our own checks leave a test customer,
# can it open our own websites. This
# repo is public, so its run logs are too: yes/no and counts only, never a name, address, record or error text. The
# database itself refuses any write on this connection. "wait" gives a hub that just started up to 200 seconds to
# finish its first timed job (some run every minute; a silent line longer than 4 minutes is cut on the way). Exits 1 when something needs a look now.
hub-check)
  { [ $# -eq 0 ] || [ "$*" = wait ]; } || die "hub-check takes nothing, or wait"
  cd "$ROOT_DIR" || die "no platform dir"
  docker compose exec -T -u pulsar app python - "$@" <<'PY' 2>/dev/null
import contextlib, importlib.util, os, re, sys, time
from datetime import datetime, timedelta

GRACE = timedelta(minutes=10)  # a timed job may start this much after its minute
FMT = "%Y-%m-%d %H:%M:%S"
bad = []


def yes(value):
    return "yes" if value else "no"


def running(role, proc="/proc"):
    """When the hub's own process of this role started (UTC), or None. The scheduler's appears only once it is the one that runs jobs."""
    boot = next(int(line.split()[1]) for line in open(proc + "/stat") if line.startswith("btime "))
    for pid in filter(str.isdigit, os.listdir(proc)):
        with contextlib.suppress(OSError):
            argv = open("%s/%s/cmdline" % (proc, pid)).read().split("\0")
            if "pulsar.ignition" in argv and role in argv and "python" in os.path.basename(argv[0]):
                ticks = int(open("%s/%s/stat" % (proc, pid)).read().rpartition(")")[2].split()[19])
                return datetime(1970, 1, 1) + timedelta(seconds=boot + ticks // os.sysconf("SC_CLK_TCK"))
    return None


def connect():
    from pulsar import db
    from pulsar.ignition import pulsar_api
    env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
    url = pulsar_api.db_url(os.environ.get("IGNITION_ROOT", "/srv/pulsar"), env)
    if not url.startswith("postgres"):
        raise RuntimeError("no site")
    database = db.connect(url + ("&" if "?" in url else "?") + "options=-c%20default_transaction_read_only%3Don%20-c%20statement_timeout%3D20000")
    database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
    return database


def businesses(store):
    """Whose rows to read: [None] on today's hub, every business on the one site."""
    from pulsar import platform_workspaces, tenancy, tenant_hosts
    if not tenancy.enabled():
        return [None]
    home = platform_workspaces.home()
    return [home] + [k for k in tenant_hosts.businesses(store) if k != home]


def as_business(key):
    from pulsar import tenancy
    return tenancy.use(key) if key else contextlib.nullcontext()


def how_often(spec):
    minute, hour, day, month, weekday = spec.split()
    if day != "*" or month != "*":
        return "monthly or yearly"
    if weekday != "*":
        return "weekly"
    if hour != "*":
        return "daily"
    return "hourly" if minute.isdigit() else "every few minutes"


def entries_of(store, key, entries):
    """The timed jobs this business has; the platform's own are left to the platform's turn."""
    if key is None:
        return entries
    from pulsar import sdk_access, tenancy, tenant_hosts
    if key == tenancy.PLATFORM:
        return tenant_hosts.platform_entries(entries)
    hosts = tenant_hosts.hosts_for_store(store)
    return [e for e in entries if e[0] not in tenant_hosts.PLATFORM_ONLY_JOBS and sdk_access.job_allowed(hosts, e[0])]


def first_job_done(database, since, seconds):
    """Has a timed job finished since the scheduler started? Asks again for up to `seconds`."""
    end = time.monotonic() + seconds
    while True:
        if database.one("SELECT 1 AS x FROM pulsar_queue q WHERE q.status = 'done' AND q.locked_at >= %s AND EXISTS "
                        "(SELECT 1 FROM pulsar_cron c WHERE c.method = q.method) LIMIT 1", [since.strftime(FMT)]):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(min(15, max(0, end - time.monotonic())))


def timed_jobs(database, store, keys, wait):
    from pulsar import queue, tenancy
    from pulsar.ignition import pulsar_api
    worker, scheduler = running("worker"), running("scheduler")
    print("job worker running: %s, scheduler running: %s" % (yes(worker), yes(scheduler)))
    if not (worker and scheduler):
        bad.append("the timed jobs are not running")
    if scheduler:
        done = first_job_done(database, scheduler, 200 if wait else 0)
        up = queue.utcnow() - scheduler
        print("a timed job finished since the hub started: %s (started %d minutes ago)" % (yes(done), up.total_seconds() // 60))
        if not done and (wait or up > GRACE):
            bad.append("no timed job has finished since the hub started")
    now = queue.utcnow()
    entries = pulsar_api.scheduler_entries(os.environ)
    total, new, late = 0, 0, {}
    for key in keys + ([tenancy.PLATFORM] if keys != [None] else []):
        with as_business(key):
            mine = entries_of(store, key, entries)
        rows = database.all("SELECT method, spec, last_slot FROM pulsar_cron" + (" WHERE tenant = %s" if key else ""), [key] if key else [])
        seen = {(r["method"], r["spec"]): r["last_slot"] for r in rows}
        for method, spec, _queue in mine:
            total += 1
            slot = queue.last_slot(spec, now - GRACE)
            if (method, spec) not in seen:
                new += 1
            elif slot and seen[method, spec] < slot.strftime(FMT):
                late[how_often(spec)] = late.get(how_often(spec), 0) + 1
    print("timed jobs: %d, never seen by the scheduler: %d, late: %d%s" % (
        total, new, sum(late.values()), "".join(", %s %d" % kv for kv in sorted(late.items()))))
    if late:
        bad.append("some timed jobs are late")
    if new and scheduler and now - scheduler > GRACE:
        bad.append("the scheduler does not know some timed jobs")
    day, soon = (now - timedelta(days=1)).strftime(FMT), (now - GRACE).strftime(FMT)
    row = database.one(
        "SELECT COUNT(*) FILTER (WHERE status = 'done' AND locked_at >= %s) AS done, "
        "COUNT(*) FILTER (WHERE status = 'failed' AND locked_at >= %s) AS failed, "
        "COUNT(*) FILTER (WHERE status = 'queued' AND run_at < %s) AS waiting, "
        "COUNT(*) FILTER (WHERE status = 'queued' AND last_error IS NOT NULL) AS again, "
        "COUNT(*) FILTER (WHERE status = 'running' AND locked_at < %s) AS long FROM pulsar_queue", [day, day, soon, soon])
    print("jobs in the last 24 hours: %(done)d finished, %(failed)d given up after every try" % row)
    print("jobs now: %(waiting)d waiting more than 10 minutes, %(again)d to be tried again, %(long)d running more than 10 minutes" % row)
    if row["waiting"]:
        bad.append("jobs wait longer than they should")


def last_update(database, keys):
    from pulsar import migrations, sql_store
    tables = ("pulsar_queue", "pulsar_cron", "pulsar_cache", "pulsar_migrations", sql_store.TABLE)
    missing = sum(1 for t in tables if not sql_store._columns(database, t))
    print("tables missing: %d of %d" % (missing, len(tables)))
    names = {p[0] for p in migrations._data_patches()}
    left = 0
    for key in keys:
        sdk = migrations.DATA_SDK + (":" + key if key else "")
        left += len(names - {r["name"] for r in database.all("SELECT name FROM pulsar_migrations WHERE sdk = %s", [sdk])})
    print("steps of the last update not done: %d of %d" % (left, len(names) * len(keys)))
    if missing or left:
        bad.append("the last update did not finish")


def mail(store, keys):
    from pulsar import email_queue as eq
    now = datetime.now()  # the clock the mail queue itself uses
    count = dict.fromkeys(("waiting", "due", "old", "unread", "stuck", "gave_up", "sent"), 0)
    oldest = None
    for key in keys:
        with as_business(key):
            waiting, sending = (store.rows_where("Email Queue", {"status": s}) for s in (eq.STATUS_NOT_SENT, eq.STATUS_SENDING))
            errors, sent = (store.rows_where("Email Queue", {"status": s}) for s in (eq.STATUS_ERROR, eq.STATUS_SENT))
        for row in waiting:
            count["waiting"] += 1
            try:  # what the sender reads of every waiting mail before it sends the first one
                ready, made = eq._due(row, now - GRACE), eq._ts(row["creation"])
                int(row.get("priority") or 0)
            except Exception:
                count["unread"] += 1
                continue
            oldest = min(oldest or made, made)
            count["old"] += made < now - timedelta(days=3)
            count["due"] += ready and made < now - GRACE

        def recent(rows, age):
            n = 0
            for r in rows:
                with contextlib.suppress(Exception):
                    n += (now - eq._ts(r.get("modified") or r["creation"]) < timedelta(days=1)) if age else (
                        now - eq._ts(r.get("modified") or r["creation"]) > timedelta(minutes=30))
            return n
        count["stuck"] += recent(sending, False)
        count["gave_up"] += recent(errors, True)
        count["sent"] += recent(sent, True)
    print("mail server set: %s" % yes(os.environ.get("IGNITION_SMTP_HOST")))
    print("mail waiting in the hub: %(waiting)d, should have gone by now: %(due)d, older than three days: %(old)d" % count
          + (", oldest %d hours" % ((now - oldest).total_seconds() // 3600) if oldest else ""))
    print("waiting mail with a record nobody can read, which holds up the rest: %(unread)d, stuck while sending: %(stuck)d" % count)
    print("queued mail in the last 24 hours: %(sent)d sent, %(gave_up)d given up" % count)
    if count["due"] or count["unread"] or count["stuck"]:
        bad.append("mail waits in the hub")


def automations(store, keys):
    from pulsar import automation_engine, ready_automations as ready
    on = flows = others = waiting = sent = 0
    for key in keys:
        with as_business(key):
            on += sum(1 for r in store.own_rows_of(ready.SWITCH) if r.get("on"))
            for r in store.own_rows_of(automation_engine.FLOW):
                if r.get("enabled"):
                    flows, others = flows + bool(r.get("ready_automation")), others + (not r.get("ready_automation"))
            messages = [r.get("status") for r in store.own_rows_of(ready.MESSAGE)]
        waiting, sent = waiting + messages.count(ready.WAITING), sent + messages.count(ready.SENT)
    print("every ready-made automation off: %s (on: %d)" % (yes(not (on or flows)), max(on, flows)))
    print("messages to customers: %d waiting, %d sent; other automations on: %d" % (waiting, sent, others))


def phone_host(store, keys):
    from pulsar import phone_host as phone
    with as_business(keys[0]):
        row = store.get(phone.SETTINGS, phone.SETTINGS) or {}
    print("our phone host filled in: %s" % yes(phone.clean(row.get("sip_domain"))))
    if not phone.clean(row.get("sip_domain")):
        bad.append("our phone host is not filled in")


def for_the_admin(store):
    """How much the hub has put to its own admin, who it emails itself; here only how many."""
    if not importlib.util.find_spec("pulsar.own_records"):
        print("records for the hub admin: not in this version of the hub yet")
        return
    from pulsar import own_records
    n = len(own_records.look(store))
    print("records for the hub admin: %d; businesses with a card account of their own: %d" % (n, own_records.own_card_accounts(store)))
    if n:
        bad.append("the hub admin has records to look at, told by email")


def gone(store, keys):
    """Does a business still stand here whose owner deleted their account, or that was removed for not paying? From the
    hub's own books, read as RokctAI/control fleet lib/account_purge.py reads them. Told, never a fault by itself."""
    from pulsar import tenancy
    with as_business(keys[0]):
        subs = [r for r in store.own_rows_of("Company Subscription") if r.get("status") not in ("Dropped", "Setup Failed")]
        events = {}
        for e in store.own_rows_of("Lifecycle Event"):
            events.setdefault(e.get("subscription"), []).append(e)

    def last(sub):
        into = [e for e in events.get(sub["name"], ()) if e.get("to_state") == "Canceled" and e.get("from_state") != "Canceled"]
        return max(into, key=lambda e: str(e.get("at") or ""), default={}).get("reason") or ""

    left = any(s.get("status") == "Canceled" and last(s) == "Account deleted by its owner" for s in subs)
    asked = any(str(e.get("reason") or "").startswith("An account under the owner's email was deleted")
                for s in subs for e in events.get(s["name"], ()))
    removed = any(s.get("lifecycle_state") == "Removed" and s.get("status") in ("Grace Period", "Past Due", "Suspended", "Canceled")
                  for s in subs)
    print("one site for every business: %s" % yes(tenancy.enabled()))
    print("a business still here whose owner deleted their account: %s, one that staff should check for that: %s" % (yes(left), yes(asked)))
    print("a business still here that was removed for not paying: %s" % yes(removed))


def test_customers(store, keys):
    """Does a made-up customer of our own checks stand in the live books (Ray 2026-12-24: "Just make sure test customers
    don't get left in production")? By the names that our checks have used, and by an email that nobody can have."""
    with as_business(keys[0]):
        there = any(re.fullmatch(r"Signup Check [0-9a-f]{6}|Probe Z[yz] Check", str(r.get("customer_name") or ""))
                    or re.search(r"@example\.(com|org|net)$|\.(test|example|invalid)$", str(r.get("customer_primary_email") or "").strip().lower())
                    for r in store.own_rows_of("Customer"))
    print("a test customer is there: %s" % yes(there))
    if there:
        bad.append("a check left a test customer behind")


def without_sticks(store):
    """Has the Sticks engine taken every business (core pulsar.engine_spaces)? The hub asks again every 5 minutes, so
    one that still waits after GRACE needs a look: the app can't sign its people in to their Sticks."""
    from pulsar import engine_spaces, tenancy, tenant_hosts
    with tenancy.use(tenancy.PLATFORM):
        since = [str(r[engine_spaces.WAITING]) for r in store.rows_of(tenant_hosts.BUSINESS_DOCTYPE)
                 if r.get(engine_spaces.WAITING) and not r.get("disabled")]
    late = sum(datetime.fromisoformat(s) < datetime.now() - GRACE for s in since)
    print("businesses that the Sticks engine has not taken yet: %d, for more than 10 minutes: %d" % (len(since), late))
    if late:
        bad.append("a business has no Sticks yet")


def own_websites(get=None):
    """Can the hub open our own websites, as it does to switch a website's chat on (core pulsar.website_chat)? Cloudflare, in
    front of them, turned it away for its name alone (Ray 2027-01-01, on that switch: "I did said switch say not ready"), so
    each is asked for twice: as the hub asks, and under another name. Their names are public, and what they say stays here."""
    import json
    from urllib.parse import urlsplit
    if get is None:
        from pulsar.http_client_v16 import get

    def answer(host, path, **kw):
        try:
            return str(get("https://%s%s" % (host, path), timeout=8, **kw).status_code)
        except Exception as e:
            return type(e).__name__
    sites = [urlsplit(url).hostname for group, _name, url in json.loads(os.environ.get("STATUS_LAYERS") or "[]") if group == "Websites" and urlsplit(url).path in ("", "/")]
    away = False
    for host in sites:
        for path in ("/", "/website-chat.json"):
            ours, other = answer(host, path), answer(host, path, headers={"User-Agent": "rokct-hub-check/1"})
            away = away or ours in ("401", "403", "429")
            print("our website %s%s, asked for by the hub: %s, under another name: %s" % (host, path, ours, other))
    if away:
        bad.append("one of our own websites turns the hub away")


def part(name, fn, *args):
    try:
        fn(*args)
    except Exception as e:  # the kind of error only: its text can hold a record
        print("%s: could not read (%s)" % (name, type(e).__name__))
        bad.append("%s could not be read" % name)


def main(wait):
    os.environ.pop("PULSAR_STATUS_FILE", None)  # the hub's own note of its last start is not ours to touch
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar.sql_store import SqlStore
            database = connect()
            store = SqlStore(database)
            keys = businesses(store)
    except Exception as e:
        print("the hub's records: could not open (%s)" % type(e).__name__)
        return 1
    if keys != [None]:
        print("businesses: %d" % len(keys))
    part("timed jobs", timed_jobs, database, store, keys, wait)
    part("last update", last_update, database, keys)
    part("mail", mail, store, keys)
    part("automations", automations, store, keys)
    part("phone host", phone_host, store, keys)
    part("records for the hub admin", for_the_admin, store)
    part("businesses that left", gone, store, keys)
    if keys != [None]:
        part("businesses without Sticks", without_sticks, store)
    part("test customers", test_customers, store, keys)
    part("our own websites", own_websites)
    print("needs a look: %s" % ("; ".join(bad) or "nothing"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main("wait" in sys.argv[1:]))
PY
  rc=$?
  [ "$rc" -le 1 ] || echo "hub check: could not run"
  exit "$rc"
  ;;
# Read-only look at the server's own doors for the hub-check workflow (agent queue item 724): is a firewall on, are
# password guessers blocked, which doors stand open to everybody. And do the security holes of its own system still get closed,
# and by themselves (item 1147)? The websites, the hub and the engine run in containers of their own; the login, the system's core
# and Docker are the system's. It changes nothing and installs nothing. The run logs
# are public: yes/no, the names and ports of our own services, and for anything else only how many. No address, no user.
server-check)
  [ $# -eq 0 ] || die "server-check takes nothing"
  look=""
  say() { # <text> <yes|no|unknown> <the answer that is right>
    echo "$1: $2"
    [ "$2" = "$3" ] || look="${look:+$look; }$1: $2"
  }
  left=$(fixes_left)
  case "$left" in
  no | unknown) say "the server's own system still gets security fixes" "$left" yes ;;
  *)
    echo "the server's own system still gets security fixes: yes, months left: $left"
    [ "$left" -gt 6 ] || look="the server's own system soon gets no security fixes any more, months left: $left"
    ;;
  esac
  on=no
  if [ "$(apt-config dump 2>/dev/null | sed -n 's/^APT::Periodic::Unattended-Upgrade "\(.*\)";$/\1/p')" = 1 ] &&
    command -v unattended-upgrade >/dev/null && [ "$(systemctl is-active apt-daily-upgrade.timer 2>/dev/null)" = active ]; then on=yes; fi
  say "they go in by themselves" "$on" yes
  # What the server already knows of but doesn't have. A practice run (-s): it installs nothing, fetches nothing and keeps no file.
  if plan=$(LC_ALL=C apt-get -s -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= dist-upgrade 2>/dev/null); then
    n=$(grep -c '^Inst ' <<<"$plan")
    sec=$(grep '^Inst ' <<<"$plan" | grep -cE '[-/]security[ ,)]')
    echo "updates that wait to go in: $n, for security: $sec"
    [ "$sec" -eq 0 ] || look="${look:+$look; }security fixes wait to go in: $sec"
  else
    echo "updates that wait to go in: could not read"
    look="${look:+$look; }the updates that wait could not be read"
  fi
  # the stamp is made when fetching the list went well; without it, when the lists last changed
  at=$(stat -c %Y /var/lib/apt/periodic/update-success-stamp 2>/dev/null || stat -c %Y /var/lib/apt/lists 2>/dev/null) || at=
  if [ -n "$at" ]; then
    days=$((($(date +%s) - at) / 86400))
    echo "the list of updates was last fetched: $days days ago"
    [ "$days" -lt 15 ] || look="${look:+$look; }the list of updates is $days days old"
  else
    echo "the list of updates was last fetched: not known"
  fi
  at=
  for f in /var/log/apt/history.log /var/log/apt/history.log.*; do
    [ -e "$f" ] || continue
    day=$(zcat -f "$f" 2>/dev/null | awk '/^Start-Date:/ {d = $2} /^Upgrade:/ {u = d} END {print u}')
    if [[ "$day" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [[ "$day" > "$at" ]]; then at=$day; fi
  done
  if [ -n "$at" ]; then echo "updates last went in: $((($(date +%s) - $(date -d "$at" +%s)) / 86400)) days ago"; else echo "updates last went in: not known"; fi
  # the system's core is only replaced when the server starts again
  since=$(stat -c %Y /var/run/reboot-required 2>/dev/null) || since=
  if [ -n "$since" ]; then
    days=$((($(date +%s) - since) / 86400))
    echo "some of them wait for a restart of the server: yes, for $days days"
    [ "$days" -lt 30 ] || look="${look:+$look; }security fixes wait for a restart of the server for $days days"
  else
    echo "some of them wait for a restart of the server: no"
  fi
  on=no
  if ufw status 2>/dev/null | grep -q '^Status: active'; then on=yes; fi
  # a firewall that somebody set up without ufw: whatever isn't let in is dropped
  if iptables -S INPUT 2>/dev/null | grep -qE '^-P INPUT (DROP|REJECT)'; then on=yes; fi
  if nft list ruleset 2>/dev/null | grep -qE 'hook input .*policy drop'; then on=yes; fi
  if iptables -S INPUT 2>/dev/null | grep -qx -- '-A INPUT -j ROKCT-DOORS'; then on=yes; fi # our own, firewall-on
  say "firewall on" "$on" yes
  say "password guessers at the server's own login are blocked" "$(guess_is_on)" yes
  case "$(sshd -T 2>/dev/null | awk 'tolower($1)=="passwordauthentication" {print tolower($2)}')" in
  yes) pw=yes ;;
  no) pw=no ;;
  *) pw=unknown ;;
  esac
  echo "the server's own login takes a password: $pw"
  open=$(open_doors)
  if [ -z "$open" ]; then
    echo "open doors: could not read"
    look="${look:+$look; }the open doors could not be read"
  fi
  # port, name, should it be open to everybody
  while read -r port name should; do
    is=no
    if grep -qx "$port" <<<"$open"; then is=yes; fi
    if [ "$should" = no ]; then say "$name ($port) open to everybody" "$is" no; else echo "$name ($port) open to everybody: $is"; fi
    open=$(grep -vx "$port" <<<"$open")
  done <<'DOORS'
80 websites yes
443 websites yes
25 mail yes
465 mail yes
587 mail yes
5432 database no
6379 cache no
8000 hub no
8001 hub no
3000 websites-inside no
3100 engine no
8866 document-reader no
DOORS
  n=$(grep -c . <<<"$open")
  if grep -qx 22 <<<"$open"; then
    n=$((n - 1))
    echo "the server's own login (22) open to everybody: yes"
  fi
  echo "other doors open to everybody: $n"
  [ "$n" -eq 0 ] || look="${look:+$look; }other doors open: $n"
  echo "needs a look: ${look:-nothing}"
  exit 0
  ;;
# Did the nightly backup and its Sunday restore test work, for the hub-check workflow and after each deploy (agent queue
# item 900, backup/look.sh). It only reads. The run logs are public: yes/no, hours and days. Exits 1 when it needs a look.
backup-check)
  [ $# -eq 0 ] || die "backup-check takes nothing"
  [ -x "$BACKUP_LOOK" ] || die "the nightly backup is not set up on this server"
  bash "$BACKUP_LOOK" 2>/dev/null
  rc=$?
  [ "$rc" -le 1 ] || echo "backup check: could not run"
  exit "$rc"
  ;;
# How full is the server's disk, and does it watch that itself (room/make_room.sh)? Yes/no and percents, never a name.
# Exits 1 when it needs a look.
room-check)
  [ $# -eq 0 ] || die "room-check takes nothing"
  [ -x "$ROOM_LOOK" ] || die "the watch over the disk is not set up on this server"
  bash "$ROOM_LOOK" look 2>/dev/null
  rc=$?
  [ "$rc" -le 1 ] || echo "room check: could not run"
  exit "$rc"
  ;;
# The nightly backup without a hub update (agent queue item 1165): only its own folder comes, on stdin, and only its scripts,
# settings and timers are put in place, with the password and the token that the last update left in .env. No container
# is touched and no copy taken away. backup-now then makes one.
backup-setup)
  [ $# -eq 0 ] || die "backup-setup takes nothing"
  [ -s "$ROOT_DIR/.env" ] || die "no settings on this server yet; nothing changed"
  d=$(mktemp -d) || die "cannot make a folder; nothing changed"
  trap 'rm -rf "$d"' EXIT
  tar -xz --no-same-owner -C "$d" backup || die "the backup's files did not arrive whole; nothing changed"
  for f in install.sh lib.sh backup.sh restore_test.sh look.sh rest.sh backupkit.py; do
    if [ -L "$d/backup/$f" ] || [ ! -s "$d/backup/$f" ]; then die "$f is missing; nothing changed"; fi
  done
  ROKCT_BACKUP_FIRST=no bash "$d/backup/install.sh" "$ROOT_DIR/.env"
  ;;
# One backup now, as the night makes it, and how it ended. It waits for its turn itself (backup/lib.sh), so none is taken here.
backup-now)
  [ $# -eq 0 ] || die "backup-now takes nothing"
  [ -x "$BACKUP_LOOK" ] || die "the nightly backup is not set up on this server"
  systemctl start --no-block rokct-backup.service 2>/dev/null || die "the backup could not be started"
  echo "a backup is started"
  n=0
  while sleep "${ROKCT_BACKUP_LOOKS:-10}" && [ "$(systemctl is-active rokct-backup.service 2>/dev/null)" = activating ]; do
    n=$((n + 1))
    if [ $n -ge 240 ]; then
      echo "it is still at work and goes on by itself; \"Hub check\" says later how it ended"
      exit 0
    fi
    [ $((n % 6)) -ne 0 ] || echo "still at work"
  done
  bash "$BACKUP_LOOK" 2>/dev/null
  rc=$?
  [ "$rc" -le 1 ] || echo "backup check: could not run"
  exit "$rc"
  ;;
# A new server after the old one was lost (agent queue item 681, backup/BRING-BACK.md). is-new changes nothing: it stops
# the workflow before anything is sent to a server that has a hub, or to one that our engine can't run on. bring-back puts
# the nightly backup back.
is-new)
  [ $# -eq 0 ] || die "is-new takes nothing"
  if command -v docker >/dev/null 2>&1; then
    docker info >/dev/null 2>&1 || die "Docker does not answer on this server; nothing changed"
    [ -z "$(docker ps -aq --filter name=^platform-app- --filter name=^rokct-sticks-engine$)" ] ||
      die "this server has a hub or an engine already, so it is not a new one; nothing changed"
  fi
  echo "this server has no hub yet: yes"
  echo "memory: $(awk '/^MemTotal:/ {printf "%.0f", $2 / 1048576}' /proc/meminfo) GB, free disk: $(df -BG --output=avail / | tail -1 | tr -dc 0-9) GB"
  left=$(fixes_left)
  if [ "$left" = no ] || { [ "$left" != unknown ] && [ "$left" -lt 12 ]; }; then
    die "the system on this server gets no security fixes any more, or for less than a year: have it reinstalled with Ubuntu 24.04; nothing changed"
  fi
  [ -c /dev/kvm ] || die "this server can't run small computers of its own (no /dev/kvm), so the Sticks' engine won't start on it: rent one that can; nothing changed"
  ;;
# What a new server needs before the first update, from Ubuntu's own packages. Does nothing where Docker is there.
new-server-tools)
  [ $# -eq 0 ] || die "new-server-tools takes nothing"
  if docker compose version >/dev/null 2>&1; then
    echo "Docker is on this server: yes"
    exit 0
  fi
  # tools of a new server (test_bring_back.py installs this very line on an empty Ubuntu)
  export DEBIAN_FRONTEND=noninteractive && apt-get update -qq >/dev/null && apt-get install -y -qq docker.io docker-compose-v2 docker-buildx git openssl python3 curl iproute2 >/dev/null ||
    die "Docker could not be installed on this server"
  systemctl enable --now docker >/dev/null 2>&1
  docker info >/dev/null 2>&1 || die "Docker was installed but does not answer"
  echo "Docker is installed: yes"
  ;;
bring-back)
  [ $# -eq 2 ] || [ $# -eq 3 ] || die "bring-back needs look or put-back, the GitHub actor, and maybe a day"
  how=$1 day=${3:-}
  read_ghcr "$2" && cd "$ROOT_DIR" && bash backup/bring_back.sh "$how" "$day"
  ;;
# Before a move to another server, or to a newer system on this one (agent queue item 1147, backup/rest.sh and backup/MOVE.md).
# server-rest stops everything but the database and makes a last copy; server-wake is the way back. Only a person starts them,
# with their words and today's date. rest.sh takes the lock of the updates itself.
rest-look)
  [ $# -eq 0 ] || die "rest-look takes nothing"
  [ -s "$BACKUP_REST" ] || die "the script comes with the next update of the server"
  bash "$BACKUP_REST" look
  ;;
server-rest | server-wake)
  [ $# -eq 1 ] || die "$action needs its words"
  today=$(date -u +%F)
  [ -s "$BACKUP_REST" ] || die "the script comes with the next update of the server; nothing changed"
  if [ "$action" = server-wake ]; then
    [ "$1" = "wake $today, the new server is off" ] || die "nothing done: give the words \"wake $today, the new server is off\""
  elif [ -n "$(find /etc/rokct/bring-back -mtime -14 2>/dev/null)" ]; then
    # the settings already name the new server, and this would stop that one
    [ "$1" = "rest $today, this is the new server" ] ||
      die "nothing done: this server got the copy only days ago, so it is the new one. To stop it all the same give the words \"rest $today, this is the new server\""
  else
    [ "$1" = "rest $today" ] || die "nothing done: give the words \"rest $today\""
  fi
  bash "$BACKUP_REST" "${action#server-}"
  ;;
# Switch the firewall on for a few minutes. It goes off again by itself unless firewall-keep comes in time over a new
# login, which proves that we still get in. Nothing of it outlives a restart of the server until then.
firewall-on)
  [ $# -eq 0 ] || [ "$*" = close-others ] || die "firewall-on takes nothing, or close-others"
  if ufw status 2>/dev/null | grep -q '^Status: active'; then die "another firewall (ufw) is on already; nothing changed"; fi
  if ip route show default 2>/dev/null | grep -qE ' dev (lo|docker0|br-|veth)'; then die "the server's way out looks like one of Docker's networks; nothing changed"; fi
  login=$(login_ports)
  [ -n "$login" ] || die "the port of the server's own login could not be read; nothing changed"
  doors=$(service_doors)
  [ -n "$doors" ] || die "what this server's own services publish could not be read; nothing changed"
  open=$(open_doors)
  [ -n "$open" ] || die "the open doors could not be read; nothing changed"
  for port in $login $(sed -n 's#/tcp$##p' <<<"$doors"); do open=$(grep -vx "$port" <<<"$open"); done
  n=$(grep -c . <<<"$open")
  echo "other doors this closes: $n"
  if [ "$n" -gt 0 ] && [ "${1:-}" != close-others ]; then
    # which ones is not for a public log
    (umask 077 && printf '%s\n' "$open" >/root/rokct-firewall-other-doors)
    die "something else is open to everybody; look at it first (listed on the server for root), then firewall-on close-others; nothing changed"
  fi
  systemctl stop "$FW_UNDO.timer" 2>/dev/null
  systemctl reset-failed "$FW_UNDO.service" 2>/dev/null
  systemd-run --quiet --collect --unit="$FW_UNDO" --on-active=5min "$WRAPPER" firewall-off >/dev/null 2>&1 ||
    die "the safety catch could not be set; nothing changed"
  if ! fw_fill "$login" "$doors"; then
    fw_clear
    systemctl stop "$FW_UNDO.timer" 2>/dev/null
    die "the firewall could not be switched on; it is off, as before"
  fi
  mkdir -p "$(dirname "$FW_KEPT")" && printf '%s\n' "$doors" >"$FW_KEPT"
  echo "doors open to everybody, besides the server's own login: $(paste -sd' ' - <<<"$doors")"
  echo "firewall on: yes, for 5 minutes unless it is kept"
  ;;
firewall-keep)
  [ $# -eq 0 ] || die "firewall-keep takes nothing"
  fw_is_on || die "the firewall is not on; nothing to keep"
  cat >"$FW_UNIT" <<UNIT
# Written by pulsar-deploy-run firewall-keep, taken away by firewall-off.
[Unit]
Description=Only our own doors are open to the outside
After=network-pre.target docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$WRAPPER firewall-start

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload && systemctl enable --quiet rokct-firewall.service || die "it would not come back after a restart; not kept"
  systemctl stop "$FW_UNDO.timer" || die "the safety catch could not be taken off; the firewall goes off by itself"
  choose firewall on
  echo "firewall kept: yes, also after a restart of the server"
  ;;
# When the server starts (rokct-firewall.service). A login port that can't be read leaves the firewall off.
firewall-start)
  login=$(login_ports)
  fw_fill "$login" "$(cat "$FW_KEPT" 2>/dev/null)" || {
    fw_clear
    die "the firewall is off"
  }
  ;;
# A deploy of a server whose firewall is on: a service that came or went since then gets its door opened or shut. The
# login stays as it is. Anything that can't be read changes nothing.
firewall-refresh)
  fw_is_on || die "the firewall should be on and is not"
  doors=$(service_doors) login=$(login_ports)
  [ -n "$doors" ] && [ -n "$login" ] || die "the doors could not be read; the firewall stays as it is"
  if [ "$doors" != "$(cat "$FW_KEPT" 2>/dev/null)" ]; then
    fw_fill "$login" "$doors" || {
      fw_fill "$login" "$(cat "$FW_KEPT")" || fw_clear
      die "the new doors could not be set"
    }
    printf '%s\n' "$doors" >"$FW_KEPT"
    echo "doors changed with the services: $(paste -sd' ' - <<<"$doors")"
  fi
  echo "firewall on: yes"
  ;;
# What was chosen for this server, and whether it is so. "new": nobody chose yet, so the first deploy switches both on
# (server_doors.sh). "off": switched off by hand or by the safety catch, so no deploy switches it on again.
doors-state)
  if fw_is_on; then is=yes; else is=no; fi
  if guess_is_on >/dev/null; then guess=yes; else guess=no; fi
  echo "firewall $(chosen firewall) $is"
  echo "guess-block $(chosen guess-block) $guess"
  ;;
# The whole way back, also run by the safety catch.
firewall-off)
  systemctl disable --quiet rokct-firewall.service 2>/dev/null
  rm -f "$FW_UNIT"
  systemctl daemon-reload 2>/dev/null
  fw_clear
  systemctl stop "$FW_UNDO.timer" 2>/dev/null
  choose firewall off
  if fw_is_on; then die "the firewall is still on"; fi
  echo "firewall on: no"
  ;;
# Whoever gets the server's own login wrong six times in ten minutes waits an hour, longer each time (fail2ban, from the
# server's own package list). A key that isn't ours is no wrong password, so a deploy is never counted.
# Reading only, for a public log: what fail2ban on this server looks like, file names and kinds of fault, no content.
guess-block-look)
  command -v fail2ban-server >/dev/null || {
    echo "fail2ban is there: no"
    exit 0
  }
  echo "fail2ban is there: yes, $(fail2ban-server --version 2>/dev/null | grep -oE '[0-9]+\.[0-9.]+' | head -1), running: $(systemctl is-active fail2ban 2>/dev/null)"
  echo "the journal reader is there: $(/usr/bin/python3 -c 'import systemd.journal' 2>/dev/null && echo yes || echo no)"
  for f in /etc/fail2ban/jail.local /etc/fail2ban/fail2ban.local /etc/fail2ban/jail.d/*; do
    if [ -f "$f" ]; then echo "settings: ${f#/etc/fail2ban/} $(sha256sum "$f" | cut -c1-12), on: $(awk '/^\[/ { j = $1 } /^enabled *= *(true|yes)/ { print j }' "$f" | paste -sd' ' -)"; fi
  done
  if said=$(fail2ban-client -t 2>&1); then echo "it takes its settings: yes"; else echo "it takes its settings: no ($(guess_fault <<<"$said"))"; fi
  echo "its blocks at the login are made with: $(fail2ban-client get sshd actions 2>/dev/null | sed 1d | grep -oE '^(iptables|nftables)[a-z-]*' | paste -sd' ' - | grep . || echo unknown)"
  echo "on this server: iptables $(command -v iptables >/dev/null && echo yes || echo no), nft $(command -v nft >/dev/null && echo yes || echo no)"
  echo "whoever is on its list is kept out: $(guess_is_on)"
  ;;
# Also run by every deploy of a server where it is on (server_doors.sh): with our settings of today in place and somebody
# on the list really kept out it changes nothing, not even a restart.
guess-block-on)
  [ $# -eq 0 ] || die "guess-block-on takes nothing"
  login=$(login_ports | paste -sd, -)
  [ -n "$login" ] || die "the port of the server's own login could not be read; nothing changed"
  if ! command -v fail2ban-server >/dev/null || ! /usr/bin/python3 -c 'import systemd.journal' 2>/dev/null; then
    (export DEBIAN_FRONTEND=noninteractive && apt-get update -qq && apt-get install -y -qq fail2ban python3-systemd) >/dev/null 2>&1 ||
      die "fail2ban could not be installed"
  fi
  # iptables by name, the tool of our own firewall. fail2ban's own choice can be nft, and where that isn't installed it
  # counts a guesser as held up and lets them in.
  command -v iptables >/dev/null && command -v ip6tables >/dev/null || die "iptables is not on this server, so nobody could be held up; nothing changed"
  jail=/etc/fail2ban/jail.d/rokct-login.conf
  ours=$(
    cat <<JAIL
# Written by pulsar-deploy-run guess-block-on, taken away by guess-block-off.
[sshd]
enabled = true
backend = systemd
port = $login
banaction = iptables-multiport
maxretry = 6
findtime = 10m
bantime = 1h
bantime.increment = true
bantime.maxtime = 1w
ignoreip = 127.0.0.1/8 ::1
JAIL
  )
  if [ "$(head -n "$(wc -l <<<"$ours")" "$jail" 2>/dev/null)" = "$ours" ] && guess_is_on >/dev/null; then
    choose guess-block on
    echo "password guessers at the server's own login are blocked: yes"
    exit 0
  fi
  # What was there, for when the new settings don't work.
  before=
  if [ -f "$jail" ]; then before=$(cat "$jail"); fi
  back() {
    if [ -n "$before" ]; then printf '%s\n' "$before" >"$jail"; else rm -f "$jail"; fi
  }
  # Whoever is on a list that never kept anybody out starts afresh: somebody who only mistyped, and got in all the same, must
  # not find the door shut because of this update. From a list that did hold, everybody stays held up.
  if fail2ban-client status sshd >/dev/null 2>&1 && ! guess_is_on >/dev/null; then
    for one in $(fail2ban-client get sshd banip 2>/dev/null); do fail2ban-client set sshd unbanip "$one" >/dev/null 2>&1; done
  fi
  printf '%s\n' "$ours" >"$jail"
  # One jail whose log is gone (a mail server that moved into its container, say) keeps fail2ban from starting at all, so
  # nobody is held up anywhere. It is switched off in our own file; its own file stays as it is.
  for _ in 1 2 3 4 5 6; do
    if said=$(fail2ban-client -t 2>&1); then
      said=
      break
    fi
    gone=$(sed -nE 's/.*Have not found any log file for ([A-Za-z0-9_-]+) jail.*/\1/p' <<<"$said" | head -1)
    [ -n "$gone" ] && [ "$gone" != sshd ] || break
    printf '[%s]\nenabled = false\n' "$gone" >>"$jail"
    echo "left out, its log is gone: $gone"
  done
  if [ -n "$said" ]; then
    back
    die "fail2ban does not take our settings ($(guess_fault <<<"$said")); it is as it was before"
  fi
  systemctl enable --quiet fail2ban && systemctl restart fail2ban || {
    back
    systemctl restart fail2ban
    die "fail2ban does not start; it has its earlier settings again"
  }
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if guess_is_on >/dev/null; then
      choose guess-block on
      echo "password guessers at the server's own login are blocked: yes"
      exit 0
    fi
    sleep 1
  done
  back
  systemctl restart fail2ban
  die "fail2ban runs but does not hold up who guesses at the login; it has its earlier settings again"
  ;;
# Lets everybody it holds back in at once.
guess-block-off)
  rm -f /etc/fail2ban/jail.d/rokct-login.conf
  if ls /etc/fail2ban/jail.d/exim4.conf >/dev/null 2>&1; then
    # the mail jail goes on; the login's stays off, also after a restart of the server
    printf '# Written by pulsar-deploy-run guess-block-off.\n[sshd]\nenabled = false\n' >/etc/fail2ban/jail.d/rokct-login.conf
    fail2ban-client stop sshd >/dev/null 2>&1
  else
    systemctl disable --quiet --now fail2ban 2>/dev/null
  fi
  choose guess-block off
  echo "password guessers at the server's own login are blocked: no"
  ;;
# The server agent's registry token, in its own file it can read (not the hub's whole .env). Token on stdin.
write-ghcr-env)
  mkdir -p /etc/rokct && (umask 077 && sed -n '1s/^/MONOREPO_PAT=/p' >/etc/rokct/ghcr.env) &&
    if getent group rokct-agent >/dev/null; then chgrp rokct-agent /etc/rokct/ghcr.env && chmod 0640 /etc/rokct/ghcr.env; fi
  ;;
# A static site: a tarball of the built out/ directory on stdin, swapped in as one move.
static-install)
  [ $# -eq 1 ] || die "static-install needs a site name"
  [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "bad site name"
  s="$ROOT_DIR/sites/static"
  rm -rf "$s/.new-$1" && mkdir -p "$s/.new-$1" && tar -xz --no-same-owner -C "$s/.new-$1" && rm -rf "$s/.old-$1" && {
    if [ -d "$s/$1" ]; then mv "$s/$1" "$s/.old-$1"; fi
  } && mv "$s/.new-$1" "$s/$1"
  ;;
# One Next.js site: pull its image and start it.
site-up)
  [ $# -eq 2 ] || die "site-up needs a site name and the GitHub actor"
  [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "bad site name"
  site=$1 && read_ghcr "$2" &&
    cd "$ROOT_DIR" && ghcr_compose --profile sites pull -q "site-$site" && docker compose --profile sites up -d "site-$site" && docker image prune -f >/dev/null &&
    purge_site_cache
  ;;
# Every Next.js site service: pull and start, a failed one is reported and the rest continue.
sites-up)
  read_ghcr "$@" && cd "$ROOT_DIR" && for svc in $(docker compose --profile sites config --services | grep '^site-'); do
    (ghcr_compose --profile sites pull -q "$svc" && docker compose --profile sites up -d "$svc") || echo "::warning title=Sites runner::$svc failed to pull or start"
  done
  docker image prune -f >/dev/null
  purge_site_cache
  ;;
# The hub and engine deploy: the root-owned copy installed from the repo, run from the shipped tree.
control-plane)
  not_on_half_a_copy
  read_ghcr "$@" && cd "$ROOT_DIR" && bash "$CONTROL_PLANE"
  ;;
  # Read-only mail check for the mail-ops workflow. This repo is public, so its run logs are too: it prints only
# yes/no and counts, never a log line, address, subject, queue entry or secret.
mail-diag)
  cd "$ROOT_DIR" || exit 1
  id=$(docker compose ps -aq hub-mail 2>/dev/null)
  if [ -z "$id" ]; then
    echo "hub-mail container: missing"
    exit 0
  fi
  echo "hub-mail state: $(docker inspect -f '{{.State.Status}}' "$id"), restarts: $(docker inspect -f '{{.RestartCount}}' "$id")"
  for p in 25 465 587; do
    if ss -ltnH "( sport = :$p )" | grep -q .; then echo "port $p listening: yes"; else echo "port $p listening: no"; fi
  done
  if ufw status 2>/dev/null | grep -q 'Status: active'; then
    for p in 25 465 587; do
      if ufw status | grep -qE "^$p(/tcp)? +ALLOW"; then echo "firewall allows $p: yes"; else echo "firewall allows $p: no"; fi
    done
  else echo "ufw active: no"; fi
  [ "$(docker inspect -f '{{.State.Running}}' "$id")" = true ] || exit 0
  echo "queued messages: $(docker exec "$id" exim -bpc)"
  # Each website with a login of its own signs in from its own container, as its forms do, and sends nothing.
  for l in sites/.mail_login_*; do
    [ -s "$l" ] || continue
    n=${l#sites/.mail_login_}
    # shellcheck disable=SC2016 # JavaScript, run in the website's container
    echo "website $n can send: $(timeout 40 docker compose --profile sites exec -T "site-$n" node -e '
      const e = process.env;
      if (!e.SMTP_USER) { console.log("no (its container has no login)"); process.exit(0); }
      require("nodemailer").createTransport({ host: e.SMTP_HOST, port: Number(e.SMTP_PORT), requireTLS: true, connectionTimeout: 10000,
        greetingTimeout: 10000, auth: { user: e.SMTP_USER, pass: e.SMTP_PASS } }).verify()
        .then(() => console.log("yes"), (err) => console.log("no (" + String(err.code || "unknown").replace(/[^A-Z_]/g, "") + ")"))
        .finally(() => process.exit(0));' 2>/dev/null || echo "no (its container didn't answer)")"
  done
  for d in juvo.app rokct.ai supacharge.school usesticks.com; do
    r=$(docker exec "$id" exim -bt "diagnostic-probe@$d" 2>&1 | grep -oE 'router = [a-z0-9_]+' | head -1)
    echo "routing $d: ${r:-none}"
  done
  t=$(mktemp)
  docker exec "$id" sh -c 'cat /var/log/exim4/mainlog* 2>/dev/null; zcat /var/log/exim4/mainlog*.gz 2>/dev/null' >"$t" || true
  c() { grep -cE "$1" "$t"; }
  echo "log (all kept days): received=$(c ' <= ') delivered=$(c ' => ') rcpt_rejected=$(c 'rejected RCPT') deferred=$(c ' == ') failed=$(c ' \*\* ')"
  echo "rcpt rejected for juvo.app: $(c 'rejected RCPT.*@juvo\.app')"
  echo "fetola: received=$(grep -i fetola "$t" | grep -c ' <= ') rejected=$(grep -i fetola "$t" | grep -c 'rejected') deferred=$(grep -i fetola "$t" | grep -c ' == ') failed=$(grep -i fetola "$t" | grep -c ' \*\* ')"
  for m in $(grep -i fetola "$t" | grep ' <= ' | awk '{print $3}'); do
    echo "fetola message: delivered=$(grep -c "$m => " "$t") deferred=$(grep -c "$m == " "$t") failed=$(grep -c "$m \*\* " "$t") still_queued=$(docker exec "$id" exim -bp 2>/dev/null | grep -c "$m")"
  done
  echo "forward to gmail: delivered=$(c '=> .*gmail\.com') deferred=$(c '== .*gmail\.com') failed=$(c '\*\* .*gmail\.com')"
  # Why forwards wait: only the SMTP status codes and a few fixed reason words are counted, never the text.
  echo "deferral reasons (count code):"
  grep ' == ' "$t" | grep -oE '\b[45]\.[0-9]\.[0-9]{1,3}\b|Connection timed out|Network is unreachable|Connection refused|retry time not reached' | sort | uniq -c | sort -rn | head -10
  echo "queued oldest age: $(docker exec "$id" exim -bp 2>/dev/null | awk 'NF>3 {print $1; exit}')"
  echo "panic log lines: $(docker exec "$id" sh -c 'wc -l </var/log/exim4/paniclog 2>/dev/null || echo 0')"
  rm -f "$t"
  ;;
  # Starts hub-mail only when it is not running; a running one is never touched (recreating it takes email down).
mail-start)
  cd "$ROOT_DIR" || exit 1
  id=$(docker compose ps -q hub-mail 2>/dev/null)
  if [ -n "$id" ] && [ "$(docker inspect -f '{{.State.Running}}' "$id")" = true ]; then
    echo "hub-mail already running; left alone"
    exit 0
  fi
  id=$(docker compose ps -aq hub-mail 2>/dev/null)
  if [ -n "$id" ]; then docker start "$id"; else docker compose up -d --no-recreate hub-mail; fi
  ;;
  # Prints the DKIM public key TXT record per mail domain, read from mail.public only (public DNS data, never the private key).
mail-dkim)
  cd "$ROOT_DIR" || exit 1
  id=$(docker compose ps -q hub-mail 2>/dev/null)
  [ -n "$id" ] || {
    echo "hub-mail container: not running"
    exit 0
  }
  for d in juvo.app rokct.ai supacharge.school usesticks.com cortexagency.co; do
    k=$(docker exec "$id" cat "/etc/exim4/dkim/$d/mail.public" 2>/dev/null | grep -v -- ----- | tr -d '\n')
    if [ -n "$k" ]; then echo "dkim._domainkey.$d TXT v=DKIM1; k=rsa; p=$k"; else echo "dkim._domainkey.$d: no key yet"; fi
  done
  ;;
# The one-site practice run on copies (scripts/one_site_rehearsal.sh, one-site-rehearsal workflow): reads the live
# hub, engine and Postgres, then works only in throwaway containers that it removes. At most 50 minutes; TERM at the
# limit lets it clean up. one-site-rehearsal-clean only removes what an earlier run left behind.
one-site-rehearsal)
  cd "$ROOT_DIR" && timeout --signal=TERM --kill-after=120 3000 bash scripts/one_site_rehearsal.sh
  ;;
one-site-rehearsal-clean)
  cd "$ROOT_DIR" && bash scripts/one_site_rehearsal.sh --clean-only
  ;;
# Switch day: one Pulsar site for the hub and every business (scripts/one_site_switch.sh, one-site-switch workflow).
# Only a person starts it: no deploy calls these actions, and the switch and the way back need their words with
# today's date, which the script checks. "check" and "status" change nothing.
one-site-check | one-site-status)
  [ $# -eq 0 ] || die "$action takes no arguments"
  cd "$ROOT_DIR" && bash scripts/one_site_switch.sh "${action#one-site-}"
  ;;
one-site-switch | one-site-back)
  [ $# -eq 1 ] || die "$action needs its words"
  [[ "$1" =~ ^(switch|go\ back)\ [0-9]{4}-[0-9]{2}-[0-9]{2}(\ and\ lose\ new\ businesses)?$ ]] || die "bad words"
  cd "$ROOT_DIR" && bash scripts/one_site_switch.sh "${action#one-site-}" "$1"
  ;;
# A clean start of the hub and the Sticks (scripts/fresh_start.sh, fresh-start workflow). Only a person starts it: no deploy
# calls these actions, and all but the two that delete nothing need their words with today's date, which the script checks.
# It holds the lock of the updates itself. fresh-setup only puts that one script in place, so no hub update is needed for it.
fresh-setup)
  [ $# -eq 0 ] || die "fresh-setup takes nothing"
  [ -s "$ROOT_DIR/scripts/one_site_lib.sh" ] || die "the platform is not on this server yet; nothing changed"
  d=$(mktemp -d) || die "cannot make a folder; nothing changed"
  trap 'rm -rf "$d"' EXIT
  tar -xz --no-same-owner -C "$d" fresh_start.sh || die "the script did not arrive whole; nothing changed"
  if [ -L "$d/fresh_start.sh" ] || [ ! -s "$d/fresh_start.sh" ] || ! bash -n "$d/fresh_start.sh"; then
    die "the script did not arrive whole; nothing changed"
  fi
  install -m 755 "$d/fresh_start.sh" "$ROOT_DIR/scripts/fresh_start.sh" || die "the script could not be put in place"
  echo "the clean start's script is in place; nothing else changed"
  ;;
fresh-look | fresh-settle)
  [ $# -eq 0 ] || die "$action takes nothing"
  cd "$ROOT_DIR" && bash scripts/fresh_start.sh "${action#fresh-}"
  ;;
fresh-start | fresh-back | fresh-clear-old)
  [ $# -eq 1 ] || die "$action needs its words"
  [[ "$1" =~ ^[a-z0-9\ -]{10,90}$ ]] || die "bad words"
  cd "$ROOT_DIR" && bash scripts/fresh_start.sh "${action#fresh-}" "$1"
  ;;
*) die "unknown action: ${action:-(none)}" ;;
esac
