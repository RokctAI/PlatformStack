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
echo "== item 85 week read (read-only), marker $MARK, $(date -u +%FT%TZ) =="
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
CLS="CASE WHEN status<>'failed' THEN '-' WHEN lower(coalesce(error,'')) ~ 'credit balance is too low|insufficient_quota|exceeded your current quota|insufficient credits' THEN 'model_credit' WHEN coalesce(error,'') ~ '^(You have used all your credits|This Stick has reached today|This Stick has used the share of your credits|Your Sticks are waiting because your plan)' THEN 'credits_refused' ELSE 'engine' END"
echo "-- runs per day 9 to 26 Dec: day | status | stuck-cancel | class | count"
eq "select to_char(date_trunc('day',\"createdAt\"),'YYYY-MM-DD'), status, (status='cancelled' and coalesce(error,'')<>''), $CLS, count(*) from runs where \"createdAt\" >= '2026-12-09' group by 1,2,3,4 order by 1,2,3,4"
echo "-- week 19 Dec 12:07 to 26 Dec 12:07: status | stuck-cancel | class | count"
eq "select status, (status='cancelled' and coalesce(error,'')<>''), $CLS, count(*) from runs where \"createdAt\" >= '2026-12-19 12:07+00' and \"createdAt\" < '2026-12-26 12:07+00' group by 1,2,3 order by 1,2,3"
echo "-- engine failures in the week: day | count | reason (first line)"
eq "select to_char(\"createdAt\",'MM-DD'), count(*), left(regexp_replace(split_part(coalesce(error,''),E'\n',1),'\s+',' ','g'),220) from runs where status='failed' and \"createdAt\" >= '2026-12-19 12:07+00' and \"createdAt\" < '2026-12-26 12:07+00' and ($CLS)='engine' group by 1,3 order by 1,2 desc"
echo "-- engine failures in the week: when | model | trigger (one line each, max 40)"
eq "select to_char(\"createdAt\",'MM-DD HH24:MI'), coalesce(\"modelProvider\",'')||'/'||coalesce(\"modelId\",''), trigger from runs where status='failed' and \"createdAt\" >= '2026-12-19 12:07+00' and \"createdAt\" < '2026-12-26 12:07+00' and ($CLS)='engine' order by 1 limit 40"
echo "-- stuck cancels in the week: when | reason"
eq "select to_char(\"createdAt\",'MM-DD HH24:MI'), left(split_part(error,E'\n',1),160) from runs where status='cancelled' and coalesce(error,'')<>'' and \"createdAt\" >= '2026-12-19 12:07+00' and \"createdAt\" < '2026-12-26 12:07+00' order by 1 limit 40"
echo "-- model out-of-credit in the week: day | count"
eq "select to_char(\"createdAt\",'MM-DD'), count(*) from runs where \"createdAt\" >= '2026-12-19 12:07+00' and \"createdAt\" < '2026-12-26 12:07+00' and ($CLS)='model_credit' group by 1 order by 1"
echo "-- still running or waiting now: status | count | oldest"
eq "select status, count(*), min(to_char(\"createdAt\",'MM-DD HH24:MI')) from runs where status not in ('completed','failed','cancelled') group by 1 order by 1"
echo "-- engine starts since 19 Dec: when | jobs restored"
eq "select to_char(started_at,'MM-DD HH24:MI'), jobs_restored from sticks_engine_starts where started_at >= '2026-12-19' order by 1"
echo "-- durable jobs by state; dead jobs by name"
eq "select state, count(*) from sticks_jobs group by 1 order by 1"
eq "select name, count(*), to_char(max(updated_at),'MM-DD HH24:MI') from sticks_jobs where state='dead' group by 1 order by 2 desc"
echo "-- DNS words in run errors since 19 Dec"
eq "select to_char(\"createdAt\",'MM-DD HH24:MI'), substring(error from '(?:getaddrinfo|ENOTFOUND|EAI_AGAIN)[^\n]{0,60}') from runs where \"createdAt\" >= '2026-12-19' and error ~* 'ENOTFOUND|EAI_AGAIN|getaddrinfo' order by 1"
echo "-- heap since the engine's last start: every 6th hour, then min and max"
timeout 240 nice -n 19 $D logs $ENGINE 2>&1 | grep '"kind":"heap"' | sed -E 's/.*"at":"([^"]+)".*"usedMb":([0-9]+).*"limitMb":([0-9]+).*"draining":([a-z]+).*/\1 \2 \3 \4/' > /dev/shm/h85 2>/dev/null || true
awk '{h=substr($1,1,13); if(!(h in s)){s[h]=1; n++; if(n%6==1) print $1" used="$2"MB limit="$3"MB draining="$4}}' /dev/shm/h85 | head -40
awk 'NR==1{mn=$2;mx=$2} {if($2<mn)mn=$2; if($2>mx)mx=$2; if($4=="true")dr++} END{print "lines="NR" min="mn"MB max="mx"MB draining_lines="dr+0}' /dev/shm/h85; tail -1 /dev/shm/h85; rm -f /dev/shm/h85
echo "-- container memory now"; $D stats --no-stream --format '{{.Name}}\t{{.MemUsage}}' | grep -iE 'engine|gateway|db|postgres' | redact
echo "== end $MARK =="
