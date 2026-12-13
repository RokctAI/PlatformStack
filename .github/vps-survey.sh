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
echo "# Stability survey, second pass $(date -u +%FT%TZ)"
echo; echo "== journal coverage"
echo "oldest journal entry: $(sudo journalctl -o short-iso --no-pager 2>/dev/null | head -1 | cut -c1-25)"
NAMES=$(sudo journalctl --since "7 days ago" -F CONTAINER_NAME 2>/dev/null | sort)
echo "container names in the journal (7 days): $(echo $NAMES | wc -w)"

jl() { local a=(); for n in $(echo "$NAMES" | grep -E "$1"); do a+=("CONTAINER_NAME=$n"); done; [ ${#a[@]} -gt 0 ] && timeout 240 nice -n 19 sudo journalctl "${a[@]}" --since "7 days ago" -o short-iso --no-pager 2>&1; }
for spec in 'engine|^rokct-sticks-engine$' 'hub|^platform-app-[0-9]+$' 'worker|^platform-app-worker-[0-9]+$' 'scheduler|^platform-app-scheduler-[0-9]+$' 'ingress|^rokct-ingress$' 'model-gateway|^sticks-engine-model-gateway-[0-9]+$'; do
  label=${spec%%|*}; re=${spec#*|}
  echo; echo "== $label journal, 7 days ($(echo "$NAMES" | grep -cE "$re") container names)"
  echo "lines: $(jl "$re" | wc -l)  first: $(jl "$re" | head -1 | cut -c1-25)"
  echo "-- container instances (first line of each new container id) per day"
  a=(); for n in $(echo "$NAMES" | grep -E "$re"); do a+=("CONTAINER_NAME=$n"); done
  [ ${#a[@]} -gt 0 ] && timeout 120 sudo journalctl "${a[@]}" --since "7 days ago" -o json --output-fields=CONTAINER_ID --no-pager 2>/dev/null \
    | awk '{if (match($0,/"CONTAINER_ID":"[^"]*"/)) id=substr($0,RSTART,RLENGTH); if (match($0,/"__REALTIME_TIMESTAMP":"[0-9]+"/)) t=substr($0,RSTART+23,10); if (!(id in s)) {s[id]=1; print strftime("%F", t, 1)}}' | sort | uniq -c
  echo "-- errors grouped by cause"
  jl "$re" | sed -E 's/^([^ ]+) [^ ]+ [^:]+: /\1\t/' | awk -F'\t' 'NF>1' | grep -E "$ERRPAT" | grep -v 'Traceback (most recent call last)' \
    | awk -F'\t' '{ts=$1; m=$2
        if (match(m,/"msg":"[^"]*"/)) { x=substr(m,RSTART+7,RLENGTH-8); if (match(m,/"message":"[^"]*"/)) x=x" :: "substr(m,RSTART+11,RLENGTH-12); m=x }
        print ts"\t"m}' | normkey | group 20
  echo "-- slow over 5 s where the line carries a time"
  jl "$re" | grep -oE '"(responseTime|durationMs|duration)":[0-9.]+|request_time=[0-9.]+|in [0-9.]+ ?ms' | tr -dc '0-9.\n' | awk '$1>5000{n++} END{print "count:", n+0}'
done

echo; echo "== engine boot: queries that ran without a tenant or system context"
jl '^rokct-sticks-engine$' | grep -c 'without a tenant or system context' | sed 's/^/log lines: /'
jl '^rokct-sticks-engine$' | grep 'without a tenant or system context' | grep -oE 'model=[A-Za-z]+ operation=[A-Za-z]+' | sort | uniq -c
jl '^rokct-sticks-engine$' | grep -A4 'Run.findMany ran outside' | grep -E '^\s*at |    at ' | head -6 | cut -c1-200

echo; echo "== engine database row security"
epsql "select relname, relrowsecurity, relforcerowsecurity from pg_class where relname in ('runs','routines','threads','messages') order by 1"
epsql "select rolname, rolsuper, rolbypassrls from pg_roles where rolcanlogin order by 1"
echo "-- routines (active | next run in the past | oldest overdue | count)"
epsql "select active, \"nextRunAt\" < now(), min(\"nextRunAt\"), count(*) from routines group by 1,2 order by 1,2"
echo "-- runs by status and age"
epsql "select status, count(*), min(\"createdAt\"), max(\"updatedAt\") from runs group by 1 order by 2 desc"
epsql "select count(*) from runs where status='queued' and (\"wakeAt\" is null or \"wakeAt\" < now())" | sed 's/^/queued and due now: /'
epsql "select count(*) from runs where status in ('leased','running') and \"leaseExpiresAt\" < now()" | sed 's/^/leased or running with an expired lease: /'
echo "-- why runs failed (7 days)"
epsql "select count(*), min(\"createdAt\"), max(\"createdAt\"), left(regexp_replace(coalesce(error::text,''),'[0-9]+','N','g'),200) from runs where status='failed' group by 4 order by 1 desc limit 12"

echo; echo "== hub job queue table (pulsar_queue)"
hpsql "select column_name, data_type from information_schema.columns where table_name='pulsar_queue' order by ordinal_position"
hpsql "select count(*) from pulsar_queue" | sed 's/^/rows: /'

echo; echo "== web front (platform-site-sticks-1): cpu over 30 s and errors"
for i in 1 2 3; do timeout 30 $D stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' platform-site-sticks-1 2>&1; sleep 10; done
cut -d' ' -f1-3 /proc/loadavg | sed 's/^/load: /'
$D top platform-site-sticks-1 -o pid,pcpu,pmem,etime,comm 2>&1 | head -8
timeout 60 $D logs --timestamps --since $SINCE platform-site-sticks-1 2>&1 | grep -E "$ERRPAT" | awk '{ts=$1; $1=""; print ts"\t"$0}' | normkey | group 12
echo "-- top processes on the host"
ps -eo pcpu,pmem,etime,comm --sort=-pcpu | head -10

echo; echo "== image and build cache upkeep"
$D images -f dangling=true -q 2>/dev/null | wc -l | sed 's/^/dangling images: /'
$D images --format '{{.Repository}}' 2>/dev/null | sort | uniq -c | sort -rn | head -8
sudo crontab -l 2>/dev/null | grep -iE 'prune|docker|vacuum|backup' | cut -c1-160
ls /etc/cron.d /etc/cron.daily 2>/dev/null | tr '\n' ' '; echo
systemctl list-timers --all --no-pager 2>/dev/null | grep -iE 'prune|docker|backup|clean' | cut -c1-160
echo "-- free memory history (kernel)"
grep -E 'MemAvailable|SwapFree|Committed_AS|CommitLimit' /proc/meminfo
echo; echo "# end"
}

main 2>&1 | redact
