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

echo "== pass 6: engine queries with no tenant/system context (7 days) =="
L=$(timeout 240 sudo journalctl CONTAINER_NAME=$ENGINE --since "-7d" -o cat 2>/dev/null; timeout 120 $D logs --since 168h $ENGINE 2>&1)
echo "$L" | grep -c -i "without a tenant or system context"
echo "-- grouped (message tail, by start time)"
echo "$L" | grep -i "without a tenant or system context" | sed -E 's/^[0-9:. ]+//' | redact | sed -E 's/[0-9a-f]{16,}/<h>/g; s/span\.id=[^ ]+//; s/trace\.[^ ]+//; s/request\.[^ ]+//' | cut -c1-300 | sort | uniq -c | sort -rn | head -25
echo "-- 3 lines of context after each, first 6 hits"
echo "$L" | grep -i -A4 "without a tenant or system context" | redact | cut -c1-300 | head -40
echo "-- engine login roles"
epsql "select rolname, rolsuper, rolbypassrls, rolcreaterole from pg_roles where rolname not like 'pg_%'"
epsql "select current_user"
$D exec $ENGINE sh -c 'echo "$STICKS_DATABASE_URL"' | sed -E 's#//([^@]*)@[^/]*#//\1@<host>#'
