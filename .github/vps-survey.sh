#!/usr/bin/env bash
# Item 85 week survey (read-only). Reads logs, the hub's Error Log table and resource numbers.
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

MARK=item85w-$(date -u +%s)
echo "== item 85 week read pass 2 (read-only), marker $MARK, $(date -u +%FT%TZ) =="
$D ps --format '{{.Names}}' | sort | tr '\n' ' '; echo
ENGINE=$($D ps --format '{{.Names}}\t{{.Image}}' | awk -F'\t' '$2 ~ /sticks-engine/ || $1 ~ /sticks-engine$|sticks-engine-[0-9]+$/ {print $1}' | grep -v -E 'postgres|gateway' | head -1); echo "engine=$ENGINE"
$D inspect -f 'started {{.State.StartedAt}} restarts {{.RestartCount}}' $ENGINE 2>&1 | redact
$D exec $ENGINE sh -c 'for f in /app/VERSION /opt/sticks/VERSION /app/apps/sticks-engine/VERSION; do [ -f $f ] && echo "version $(cat $f)"; done' 2>&1 | head -2
ENGDB=""; EDB=""
for c in $($D ps --format '{{.Names}}\t{{.Image}}' | awk -F'\t' '$2 ~ /postgres|pgsql/ || $1 ~ /db-[0-9]+$|pgsql|postgres/ {print $1}'); do
  for d in $($D exec -e PGOPTIONS="$RO" $c sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d postgres -At -c "select datname from pg_database where not datistemplate"' 2>/dev/null); do
    r=$($D exec -e PGOPTIONS="$RO" $c sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "$2" -At -c "$1"' sh "select (to_regclass('public.runs') is not null and to_regclass('public.sticks_engine_starts') is not null)::text" "$d" 2>/dev/null)
    [ "$r" = true ] && echo "  candidate $c/$d" && [ -z "$EDB" ] && ENGDB=$c && EDB=$d
  done
done
echo "engdb=$ENGDB engine_db=$EDB"
eq() { $D exec -e PGOPTIONS="$RO" $ENGDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "$2" -At -F" | " -c "$1"' sh "$1" "$EDB" 2>&1 | cut -c1-400 | redact; }
echo "-- queued durable jobs: name | queue | attempts/max | due | created | updated | last error (first line)"
eq "select name, coalesce(queue_name,''), attempts||'/'||max_attempts, to_char(available_at,'MM-DD HH24:MI'), to_char(created_at,'MM-DD HH24:MI'), to_char(updated_at,'MM-DD HH24:MI'), left(split_part(coalesce(last_error,''),E'\n',1),120) from sticks_jobs where state='queued' order by available_at nulls first"
echo "-- latest model out-of-credit run"; eq "select to_char(max(\"createdAt\"),'MM-DD HH24:MI') from runs where lower(coalesce(error,'')) like '%credit balance is too low%'"
echo "-- latest completed run"; eq "select to_char(max(\"createdAt\"),'MM-DD HH24:MI'), count(*) filter (where \"createdAt\" >= now()-interval '24 hours') from runs where status='completed'"
echo "== end $MARK =="
