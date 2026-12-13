#!/usr/bin/env bash
# Stability survey (read-only). Reads logs, the hub's Error Log table and resource numbers.
# It changes nothing: no restarts, no writes, no temp files. Postgres sessions are read-only with a
# statement timeout. Every line of output goes through redact() so no token, password, cookie or address is printed.
set +e
export LC_ALL=C
D="sudo docker"
SINCE=168h
ENGINE=rokct-sticks-engine; HUB=platform-app-1; WORKER=platform-app-worker-1; SCHED=platform-app-scheduler-1
INGRESS=rokct-ingress; HUBDB=platform-db-1; ENGDB=sticks-engine-postgres-1
HD=p_platform_usesticks_com_a96ced1e
RO='-c default_transaction_read_only=on -c statement_timeout=30000'

redact() {
  sed -E \
    -e 's/(bearer|basic) +[A-Za-z0-9._~+\/=-]{8,}/\1 ***/Ig' \
    -e 's/(authorization["'"'"' ]*[=:]["'"'"' ]*)[^"]*/\1***/Ig' \
    -e 's/eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+)?/<jwt>/g' \
    -e 's/((pass(word)?|passwd|pwd|secret|token|api[_-]?key|authorization|cookie|sid|signature|otp)["'"'"' ]*[=:]["'"'"' ]*)[^ ,"&;}'"'"']+/\1***/Ig' \
    -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/<addr>/g' \
    -e 's/[A-Za-z0-9_+\/=-]{32,}/<long>/g' \
    -e 's#(postgres(ql)?|redis|mysql|amqp)://[^ ]*#\1://<dsn>#Ig' \
    -e 's/\b([0-9]{1,3}\.){3}[0-9]{1,3}\b/<ip>/g'
}

# Input "TIMESTAMP<TAB>KEY" lines. Output: count, first seen, last seen, key. Top N by count.
group() {
  awk -F'\t' '{k=$2; c[k]++; if(!(k in f)) f[k]=substr($1,1,19); l[k]=substr($1,1,19)}
    END{for(k in c) printf "%6d  first %s  last %s  %s\n", c[k], f[k], l[k], k}' | sort -rn | head -"${1:-15}"
}
# Normalise the key part of "TS<TAB>KEY" so the same cause groups together.
normkey() {
  awk -F'\t' 'BEGIN{OFS="\t"} {k=$2
    gsub(/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/,"<id>",k)
    gsub(/[0-9a-fA-F]{16,}/,"<hex>",k); gsub(/[0-9]+/,"N",k); gsub(/[ \t]+/," ",k)
    print $1, substr(k,1,160)}'
}
logs() { timeout 240 nice -n 19 $D logs --timestamps --since $SINCE "$1" 2>&1; }

hpsql()  { $D exec -e PGOPTIONS="$RO" $HUBDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "$2" -At -F" | " -c "$1"' sh "$1" "$HD" 2>&1 | cut -c1-260; }
hpsql0() { $D exec -e PGOPTIONS="$RO" $HUBDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d postgres -At -F" | " -c "$1"' sh "$1" 2>&1 | cut -c1-260; }
epsql()  { $D exec -e PGOPTIONS="$RO" $ENGDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d sticks_shared -At -F" | " -c "$1"' sh "$1" 2>&1 | cut -c1-260; }

ERRPAT='"level":(50|60)|"level":"(error|fatal)"|[A-Za-z_.]+(Error|Exception)(: |$)|ERROR|CRITICAL|FATAL|Unhandled|uncaught|unhandledRejection|SIGKILL|SIGTERM|Killed|heap out of memory|ECONNREFUSED|ETIMEDOUT|ECONNRESET|deadlock|too many (clients|connections)|timed out|Timeout'
SINCE7="to_char(now() - interval '7 days','YYYY-MM-DD')"

main() {
echo "# Stability survey, fourth pass $(date -u +%FT%TZ)"
L() { timeout 120 nice -n 19 sudo journalctl CONTAINER_NAME=rokct-ingress --since "3 hours ago" -o cat --no-pager 2>/dev/null; }
echo "== /funding requests, last 3 h"
L | grep -c '"GET /funding' | sed 's/^/requests: /'
L | grep '"GET /funding' | awk '{print $7}' | sort -u | wc -l | sed 's/^/distinct addresses asked: /'
L | grep '"GET /funding' | awk '{print $1}' | sort -u | wc -l | sed 's/^/distinct clients: /'
echo "-- by user agent (top 10)"
L | grep '"GET /funding' | awk -F'"' '{print $6}' | cut -c1-120 | sort | uniq -c | sort -rn | head -10
echo "-- by client, top 5 (count only)"
L | grep '"GET /funding' | awk '{print $1}' | sort | uniq -c | sort -rn | head -5 | awk '{print $1}'
echo "-- status of /funding answers"
L | grep '"GET /funding' | awk '{print $9}' | sort | uniq -c
echo "-- sample addresses asked"
L | grep '"GET /funding' | awk '{print $7}' | shuf -n 8 2>/dev/null | cut -c1-140
echo; echo "== robots.txt as served"
curl -s --max-time 15 -H 'Host: usesticks.com' http://127.0.0.1/robots.txt 2>&1 | head -20
curl -sk --max-time 15 --resolve usesticks.com:443:127.0.0.1 https://usesticks.com/robots.txt 2>&1 | head -20
echo "-- one funding page render time"
curl -sk -o /dev/null -w '%{http_code} %{time_total}s\n' --max-time 30 --resolve usesticks.com:443:127.0.0.1 'https://usesticks.com/funding?tenders=18'
curl -sk --max-time 30 --resolve usesticks.com:443:127.0.0.1 'https://usesticks.com/funding?tenders=18' | grep -oE '<meta name="robots"[^>]*>|rel="nofollow"|<link rel="canonical"[^>]*>' | sort | uniq -c
echo; echo "# end"
}

main 2>&1 | redact
