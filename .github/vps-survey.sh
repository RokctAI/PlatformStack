#!/usr/bin/env bash
# Item 85 survey (read-only). Reads logs, the hub's Error Log table and resource numbers.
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

MARK=item85-$(date -u +%s)
echo "== item 85 read-only pass 4, marker $MARK, $(date -u +%FT%TZ) =="
echo "-- containers"; $D ps --format '{{.Names}}\t{{.Image}}\t{{.Status}}' | grep -iE 'stick|engine|gateway|pulsar|platform-app|postgres' | redact
ENGINE=$($D ps --format '{{.Names}}' | grep -E '^rokct-sticks-engine$|sticks-engine$|^sticks-engine-[0-9]+$' | grep -v postgres | head -1); echo "engine=$ENGINE"
$D ps --format '{{.Names}}' | sort | tr '\n' ' '; echo
$D exec $ENGINE sh -c 'env | cut -d= -f1 | grep -iE "db|database|postgres|pg" | tr "\n" " "'; echo
ENGDB=""; EDB=""
for c in platform-db-1 rakazo-postgres-1; do
  for d in $($D exec -e PGOPTIONS="$RO" $c sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d postgres -At -c "select datname from pg_database where not datistemplate"' 2>/dev/null); do
    r=$($D exec -e PGOPTIONS="$RO" $c sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "$2" -At -c "$1"' sh "select (to_regclass('public.runs') is not null)::text||'/'||(to_regclass('public.sticks_engine_starts') is not null)::text" "$d" 2>/dev/null)
    echo "  $c $d runs/starts=$r"
    [ "$r" = "true/true" ] && [ -z "$EDB" ] && ENGDB=$c && EDB=$d
  done
done
echo "engdb=$ENGDB engine_db=$EDB"
eq() { $D exec -e PGOPTIONS="$RO" $ENGDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "$2" -At -F" | " -c "$1"' sh "$1" "$EDB" 2>&1 | cut -c1-300 | redact; }
echo "-- runs columns"; eq "select string_agg(column_name, ',' order by ordinal_position) from information_schema.columns where table_name='runs' and table_schema='public'"
echo "-- tables that hold the host 9b46ca6d9354 (computer, device, machine, connection tables)"
for t in $(eq "select table_name from information_schema.tables where table_schema='public' and table_name ~* 'computer|device|machine|connection|sandbox|helper|runtime|terminal'"); do
  echo "  $t: $(eq "select count(*) from \"$t\" x where x::text like '%9b46ca6d9354%'") of $(eq "select count(*) from \"$t\"")"
done
echo "-- same host anywhere in runs (other statuses)"; eq "select status, count(*) from runs where coalesce(error,'') like '%9b46ca6d9354%' group by 1"
echo "-- kind of run for the 4 DNS runs (non-text columns only)"
eq "select to_char(r.\"createdAt\",'MM-DD HH24:MI'), r.status, (select string_agg(k||'='||left(v,40), ' ') from jsonb_each_text(to_jsonb(r) - 'error' - 'input' - 'output' - 'prompt' - 'messages' - 'result' - 'summary' - 'title') e(k,v) where k ~* 'adapter|runtime|kind|type|source|trigger|computer|device|model') from runs r where r.error like '%9b46ca6d9354%' order by 1"
echo "== end $MARK =="
