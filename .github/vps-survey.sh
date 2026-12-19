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
echo "== item 85 read-only pass, marker $MARK, $(date -u +%FT%TZ) =="
echo "-- containers"; $D ps --format '{{.Names}}\t{{.Image}}\t{{.Status}}' | grep -iE 'stick|engine|gateway|pulsar|platform-app|postgres' | redact
ENGINE=$($D ps --format '{{.Names}}' | grep -E '^rokct-sticks-engine$|sticks-engine$|^sticks-engine-[0-9]+$' | grep -v postgres | head -1); echo "engine=$ENGINE"
ENGDB=$($D ps --format '{{.Names}}' | grep -E 'sticks-engine-postgres|sticks.*postgres|^pgsql' | head -1); echo "engdb=$ENGDB"
$D inspect -f '{{.Config.Image}} started {{.State.StartedAt}} restarts {{.RestartCount}}' $ENGINE 2>&1 | redact
$D exec $ENGINE sh -c 'cat /app/VERSION /opt/sticks/VERSION 2>/dev/null | head -2; echo gateway_host=$(echo "$STICKS_GATEWAY_URL" | sed -E "s#^[a-z]+://([^/:]+).*#\1#")' 2>&1 | redact
DBS=$($D exec -e PGOPTIONS="$RO" $ENGDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d postgres -At -c "select datname from pg_database where not datistemplate"' 2>&1); echo "dbs: $(echo $DBS | tr '\n' ' ')"
EDB=""
for d in $DBS; do r=$($D exec -e PGOPTIONS="$RO" $ENGDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "$2" -At -c "$1"' sh "select to_regclass('public.runs') is not null and to_regclass('public.sticks_engine_starts') is not null" "$d" 2>/dev/null); [ "$r" = t ] && EDB=$d && break; done
echo "engine_db=$EDB"
eq() { $D exec -e PGOPTIONS="$RO" $ENGDB sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "$2" -At -F" | " -c "$1"' sh "$1" "$EDB" 2>&1 | cut -c1-300 | redact; }
echo "-- runs per day (day | status | stuck-cancel | count), last 14 days"
eq "select to_char(date_trunc('day',\"createdAt\"),'YYYY-MM-DD'), status, (status='cancelled' and coalesce(error,'')<>''), count(*) from runs where \"createdAt\" >= now()-interval '14 days' group by 1,2,3 order by 1,2"
echo "-- since v1.15.0 went live (19 Dec 12:07 UTC): status | count"
eq "select status, (status='cancelled' and coalesce(error,'')<>''), count(*) from runs where \"createdAt\" >= '2026-12-19 12:07:00+00' group by 1,2 order by 1"
echo "-- top failure reasons since 19 Dec 12:07"
eq "select count(*), left(split_part(coalesce(error,''),E'\n',1),120) from runs where status='failed' and \"createdAt\" >= '2026-12-19 12:07:00+00' group by 2 order by 1 desc limit 10"
echo "-- stuck-cancel reasons since 19 Dec 12:07"
eq "select count(*), left(split_part(coalesce(error,''),E'\n',1),120) from runs where status='cancelled' and coalesce(error,'')<>'' and \"createdAt\" >= '2026-12-19 12:07:00+00' group by 2 order by 1 desc limit 10"
echo "-- top failure reasons 13 to 19 Dec 12:07 (before v1.15.0)"
eq "select count(*), left(split_part(coalesce(error,''),E'\n',1),120) from runs where status='failed' and \"createdAt\" >= '2026-12-13' and \"createdAt\" < '2026-12-19 12:07:00+00' group by 2 order by 1 desc limit 10"
echo "-- DNS failures, all time: created | status | where the host name sits"
eq "select to_char(\"createdAt\",'YYYY-MM-DD HH24:MI'), status, substring(error from '(?:getaddrinfo|ENOTFOUND|EAI_AGAIN)[^\n]{0,80}') from runs where error ~* 'ENOTFOUND|EAI_AGAIN|getaddrinfo' order by 1"
echo "-- DNS failures: text just before the DNS words (which call)"
eq "select to_char(\"createdAt\",'MM-DD HH24:MI'), regexp_replace(substring(error from '[^\n]{0,140}(?:ENOTFOUND|EAI_AGAIN|getaddrinfo)'), '\s+', ' ', 'g') from runs where error ~* 'ENOTFOUND|EAI_AGAIN|getaddrinfo' order by 1"
echo "-- engine starts (day | starts | jobs restored)"
eq "select to_char(date_trunc('day',started_at),'YYYY-MM-DD'), count(*), coalesce(sum(jobs_restored),0) from sticks_engine_starts group by 1 order by 1"
echo "-- durable jobs by state, and dead jobs by name"
eq "select state, count(*) from sticks_jobs group by 1 order by 1"
eq "select name, count(*), max(updated_at) from sticks_jobs where state='dead' group by 1 order by 2 desc"
echo "-- engine log: DNS words since 19 Dec 12:00 (count by host)"
timeout 240 nice -n 19 $D logs --since 2026-12-19T12:00:00Z $ENGINE 2>&1 | grep -oiE '(getaddrinfo )?(ENOTFOUND|EAI_AGAIN) [A-Za-z0-9._-]+' | sort | uniq -c | sort -rn | head | redact
echo "-- engine log: model retries since 19 Dec 12:00"
timeout 240 nice -n 19 $D logs --since 2026-12-19T12:00:00Z $ENGINE 2>&1 | grep -c 'model.retry_scheduled'
echo "-- heap: first line of each hour since 19 Dec 12:00 (usedMb, limitMb, draining)"
timeout 240 nice -n 19 $D logs --since 2026-12-19T12:00:00Z $ENGINE 2>&1 | grep '"kind":"heap"' | awk -F'"at":"' '{h=substr($2,1,13); if(!(h in s)){s[h]=1; print}}' | sed -E 's/.*"at":"([^"]+)".*"usedMb":([0-9]+).*"limitMb":([0-9]+).*"draining":([a-z]+).*/\1 used=\2MB limit=\3MB draining=\4/' | head -40
echo "-- container memory now"; $D stats --no-stream --format '{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}' | grep -iE 'stick|engine|platform-app|postgres|gateway' | redact
echo "== end $MARK =="
