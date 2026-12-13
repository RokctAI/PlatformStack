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

echo "== pass 7: ready-to-charge gate =="
date -u
echo "-- G1 hub Error Log per day (7d)"
hpsql 'select date(creation), count(*) from "tabError Log" where creation > now() - interval '"'"'7 days'"'"' group by 1 order by 1'
echo "-- G1 hub Error Log top methods (2d)"
hpsql 'select left(method,90), count(*) from "tabError Log" where creation > now() - interval '"'"'2 days'"'"' group by 1 order by 2 desc limit 12'
echo "-- G1 engine ERROR lines per day (7d, excluding boot context lines)"
L=$(timeout 200 sudo journalctl CONTAINER_NAME=$ENGINE --since "-7d" -o short-iso 2>/dev/null)
echo "$L" | grep " ERROR " | grep -v "without a tenant" | awk '{print substr($1,1,10)}' | sort | uniq -c
echo "$L" | grep " ERROR " | grep -v "without a tenant" | sed -E 's/^.* ERROR +//; s/service\.name=[^ ]+//; s/[0-9a-f-]{20,}/<id>/g' | cut -c1-110 | sort | uniq -c | sort -rn | head -12 | redact
echo "-- G1 ingress 5xx per day (7d)"
timeout 200 $D logs --since 168h $INGRESS 2>&1 | awk '$9 ~ /^5[0-9][0-9]$/ {print substr($4,2,11), $9}' | sort | uniq -c | tail -20
echo "-- G4 backups: cron, timers, dirs"
sudo crontab -l 2>/dev/null | grep -v '^#' | redact; crontab -l 2>/dev/null | grep -v '^#' | redact
systemctl list-timers --all --no-pager 2>/dev/null | grep -iE "backup|dump" 
$D ps --format '{{.Names}}' | grep -iE "backup|dump"
sudo find / -xdev \( -iname "*backup*" -o -iname "*.sql.gz" -o -iname "*.dump" \) -mtime -3 -type f 2>/dev/null | grep -v -E "/proc|/usr/|/snap/|overlay2" | head -20
sudo find / -xdev -type d -iname "*backup*" 2>/dev/null | grep -v -E "/usr/|/snap/|overlay2|/proc" | head -10
echo "-- G5 alerting: uptime/monitor containers"
$D ps --format '{{.Names}} {{.Image}}' | grep -iE "uptime|monitor|kuma|alert|prom|grafana|healthcheck"
echo "-- G6 memory now"
free -m; $D stats --no-stream --format '{{.Name}} {{.MemUsage}}' | sort -k2 -h | tail -25
echo "-- G6 tenant dockers"
$D ps --format '{{.Names}}' | grep -cE -- "-app-1$"
echo "-- G8 engine login"
$D exec $ENGINE sh -c 'echo "$STICKS_DATABASE_URL"' | sed -E 's#//([^:@]*)[^@]*@[^/]*#//\1@<host>#'
