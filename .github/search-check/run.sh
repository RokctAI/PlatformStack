#!/usr/bin/env bash
# One-off comparison of two search tools from the Master VPS's own address (agent queue item 302). Run over ssh with
# "bash -s" by .github/workflows/vps-search-check.yml, only from the branch vps-search-check, only after Ray's yes.
# - Everything runs in its own temporary containers on its own docker network: no published port, no volume, not joined
#   to any platform network. It reads and changes nothing of the hub, the engine, the sites or their settings.
# - Hard memory limits (512 MB in total, no swap), half a CPU each, and first to be stopped if the server runs short.
# - It stops before starting anything when the server is busy, short of memory or disk, or a deploy is running.
# - Cleanup removes the containers, the network and any image it pulled itself. A backstop does the same after 20
#   minutes, also when the connection drops.
# The repo and its run logs are public: prints only public search results, counts and memory figures.
set -u
SXIMG=${SXIMG:-searxng/searxng@sha256:56b2e6d3c3d1ba7dc91d85404a84fadf9138e7ccb88bdd55571f2840390354e6}
RXIMG=${RXIMG:-ghcr.io/rustxng/rustxng:1.2.0}
L=searchcheck
MINFREE_MB=${MINFREE_MB:-1536}
say() { echo "== $*"; }
avail() { awk '/^MemAvailable/{print int($2/1024)}' /proc/meminfo; }
others() { docker ps --filter status=running --format '{{.Names}} {{.ID}} {{.Label "searchcheck"}}' | grep -v ' yes$' | awk '{print $1" "$2}' | sort; }
unhealthy() { docker ps -q --filter health=unhealthy --filter "label!=searchcheck=yes" 2>/dev/null | wc -l; }

docker info >/dev/null 2>&1 || { say "STOPPED: docker is not answering. Nothing was started."; exit 3; }
[ "$(avail)" -ge "$MINFREE_MB" ] || { say "STOPPED: only $(avail) MB memory free, needs $MINFREE_MB. Nothing was started."; exit 3; }
[ "$(df -Pm / | awk 'NR==2{print $4}')" -ge 5120 ] || { say "STOPPED: less than 5 GB disk free. Nothing was started."; exit 3; }
awk -v n="$(nproc)" '{exit !($1 < n)}' /proc/loadavg || { say "STOPPED: the server is busy. Nothing was started."; exit 3; }
if pgrep -f 'pulsar-deploy-run (control-plane|site|sites)' >/dev/null; then say "STOPPED: a deploy is running. Nothing was started."; exit 3; fi

had_sx=$(docker image inspect "$SXIMG" >/dev/null 2>&1 && echo y || echo n)
had_rx=$(docker image inspect "$RXIMG" >/dev/null 2>&1 && echo y || echo n)
T=$(mktemp -d) || exit 1
chmod 755 "$T"
cat >"$T/clean.sh" <<EOF
#!/bin/sh
docker ps -aq --filter label=searchcheck=yes | xargs -r docker rm -f >/dev/null 2>&1
docker network rm $L >/dev/null 2>&1
[ "$had_sx" = y ] || docker rmi "$SXIMG" >/dev/null 2>&1
[ "$had_rx" = y ] || docker rmi "$RXIMG" >/dev/null 2>&1
rm -rf "$T"
EOF
chmod 755 "$T/clean.sh"
setsid sh -c "sleep ${BACKSTOP_S:-1200}; [ -f '$T/clean.sh' ] && sh '$T/clean.sh'" >/dev/null 2>&1 </dev/null &
BACK=$!
finish() {
  trap - EXIT HUP INT TERM
  [ -f "$T/clean.sh" ] && sh "$T/clean.sh"
  kill -- "-$BACK" 2>/dev/null
  say "after: $(avail) MB memory free, unhealthy containers $(unhealthy), leftovers $(docker ps -aq --filter label=searchcheck=yes | wc -l)"
  say "leftover networks $(docker network ls -q --filter label=searchcheck=yes | wc -l)"
  say "live services: $(docker ps --format '{{.Names}} ({{.Status}})' | grep -E '^(platform-app|platform-db|rokct-sticks-engine|rokct-ingress|platform-site-sticks)' | sort | paste -sd, -)"
  if [ "$BEFORE" = "$(others)" ]; then say "the other containers are the same ones as before"; else say "NOTE: the other containers changed while this ran"; fi
}
BEFORE=$(others)
trap finish EXIT
trap 'exit 1' HUP INT TERM
say "before: $(avail) MB memory free, $(echo "$BEFORE" | grep -c .) other containers running, unhealthy $(unhealthy)"

timeout 240 docker pull -q "$SXIMG" >/dev/null 2>&1 || docker image inspect "$SXIMG" >/dev/null 2>&1 || { say "STOPPED: could not download SearXNG"; exit 4; }
timeout 240 docker pull -q "$RXIMG" >/dev/null 2>&1 || docker image inspect "$RXIMG" >/dev/null 2>&1 || { say "STOPPED: could not download RustXNG"; exit 4; }

cat >"$T/settings.yml" <<EOF
use_default_settings: true
server: {secret_key: "$(openssl rand -hex 16)", limiter: false}
search: {formats: [html, json]}
EOF
for e in bing duckduckgo brave mojeek qwant yahoo yandex; do printf '[[engines]]\nname = "%s"\ndisabled = false\n\n' "$e"; done >"$T/on.toml"
chmod 644 "$T"/settings.yml "$T"/on.toml
docker network create --label searchcheck=yes "$L" >/dev/null || exit 4
box() { # name memory args...
  local n=$1 m=$2
  shift 2
  docker run -d --name "$L-$n" --hostname "$n" --network-alias "$n" --network "$L" --label searchcheck=yes --label rokct.heal=off --restart no \
    --memory "$m" --memory-swap "$m" --cpus 0.5 --pids-limit 128 --oom-score-adj 1000 --security-opt no-new-privileges \
    --log-opt max-size=1m "$@" >/dev/null
}
box sx 288m -e GRANIAN_HOST=0.0.0.0 -v "$T/settings.yml:/etc/searxng/settings.yml:ro" "$SXIMG" || exit 4
box rx 64m "$RXIMG" || exit 4
box rxon 96m -v "$T/on.toml:/app/settings.toml:ro" "$RXIMG" || exit 4
sleep 20
say "started: $(docker ps -q --filter label=searchcheck=yes | wc -l) of 3"

timeout 900 docker run --rm -i --name "$L-ask" --network "$L" --label searchcheck=yes --label rokct.heal=off \
  --memory 64m --memory-swap 64m --cpus 0.5 --pids-limit 32 --oom-score-adj 1000 --security-opt no-new-privileges --cap-drop ALL \
  -e ONLY="${ONLY:-}" -e GAP="${GAP:-5}" -e PYTHONUNBUFFERED=1 --entrypoint python3 "$SXIMG" - <<'PY'
import html, json, os, re, time, urllib.error, urllib.parse, urllib.request
Q = {"business": ["plumber in Polokwane contact number", "borehole drilling company Limpopo", "Builders Warehouse Pretoria trading hours", "cash and carry wholesaler Polokwane"],
     "tender": ["eTenders portal South Africa cleaning services tender 2026", "Limpopo road maintenance tender December 2026", "SANRAL open tenders", "how to register on the Central Supplier Database South Africa"],
     "price": ["diesel price South Africa December 2026", "Toyota Hilux price South Africa 2026", "50kg cement price South Africa", "Eskom electricity price per kWh 2026"],
     "news": ["South Africa news today", "load shedding news December 2026", "South African Reserve Bank repo rate decision", "Springboks latest news"],
     "fact": ["CIPC annual return fee", "national minimum wage South Africa 2026", "VAT registration threshold South Africa", "capital cities of South Africa", "South Africa public holidays 2027"]}
GAP = float(os.environ["GAP"])


def tool(url):
    def ask(q):
        d = json.load(urllib.request.urlopen(url + "?" + urllib.parse.urlencode({"q": q, "format": "json"}), timeout=25))
        r = d["results"]
        return {"n": len(r), "bad": d["unresponsive_engines"],
                "by": {e: sum(e in (x.get("engines") or []) for x in r) for e in {e for x in r for e in (x.get("engines") or [])}},
                "top": [[x["url"][:160], (x.get("title") or "")[:90], (x.get("content") or "")[:120], x.get("engines")] for x in r[:5]]}
    return ask


def ddg(q):
    # The same request and the same "refused" test as the engine's keyless search (Rakazo v0.32.0, keyless-http-web.ts).
    rq = urllib.request.Request("https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": q}),
                                headers={"User-Agent": "Rakazo/0.1 (+https://github.com/elie222/rakazo; web tools)",
                                         "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5"})
    try:
        with urllib.request.urlopen(rq, timeout=15) as r:
            code, body = r.status, r.read(1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return {"n": 0, "bad": [["page", "HTTP %d" % e.code]], "top": []}
    top = []
    for href, title in re.findall(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        u = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(href)).query).get("uddg", [html.unescape(href)])[0]
        top.append([u[:160], html.unescape(re.sub("<[^>]+>", "", title)).strip()[:90], "", ["page"]])
    refused = code != 200 or (not top and re.search(r'challenge-form|/anomaly\.js', body))
    return {"n": len(top), "bad": [["page", "refused (HTTP %d)" % code]] if refused else [], "top": top[:5]}


# DuckDuckGo's own page goes last, so a refusal there can't affect the others.
T = [("SX", tool("http://sx:8080/search")), ("RX", tool("http://rx:29483/search")), ("RXON", tool("http://rxon:29483/search"))]
todo = [(k, q) for k, qs in Q.items() for q in qs]
if os.environ.get("ONLY"):
    todo = todo[:int(os.environ["ONLY"])]
def go(i, k, q, name, ask):
    t = time.time()
    try:
        o = ask(q)
    except Exception as e:
        o = {"err": repr(e)[:160]}
    print("ROW " + json.dumps({"i": i, "k": k, "q": q, "t": name, "ms": round((time.time() - t) * 1000), **o}, ensure_ascii=False), flush=True)
    time.sleep(GAP)


for i, (k, q) in enumerate(todo):
    for name, ask in T[i % 3:] + T[:i % 3]:
        go(i, k, q, name, ask)
for i, (k, q) in enumerate(todo):
    go(i, k, q, "DDG", ddg)
PY
say "searches ended with code $?"
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' "$L-sx" "$L-rx" "$L-rxon"
for n in sx rx rxon; do say "$n stopped for memory: $(docker inspect -f '{{.State.OOMKilled}}' "$L-$n")"; done
