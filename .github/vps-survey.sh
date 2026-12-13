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
echo "# Stability survey, third pass $(date -u +%FT%TZ)"
NAMES=$(sudo journalctl --since "7 days ago" -F CONTAINER_NAME 2>/dev/null | sort)
jl() { local a=(); for n in $(echo "$NAMES" | grep -E "$1"); do a+=("CONTAINER_NAME=$n"); done; [ ${#a[@]} -gt 0 ] && timeout 240 nice -n 19 sudo journalctl "${a[@]}" --since "7 days ago" -o short-iso --no-pager 2>&1; }

echo; echo "== hub job queue (pulsar_queue) by status"
hpsql "select status, count(*), min(created), max(created) from pulsar_queue group by 1 order by 2 desc"
echo "-- by method, top 12 (count | done | failed | oldest)"
hpsql "select left(method,70), count(*), count(*) filter (where status in ('done','finished','completed','success')), count(*) filter (where status in ('failed','error')), min(created) from pulsar_queue group by 1 order by 2 desc limit 12"
echo "-- rows added per day"
hpsql "select left(created,10), count(*) from pulsar_queue group by 1 order by 1 desc limit 10"
echo "-- queued and overdue now"
hpsql "select queue, count(*), min(run_at) from pulsar_queue where status in ('queued','pending','waiting') and run_at < to_char(now() at time zone 'utc','YYYY-MM-DD HH24:MI:SS') group by 1"
echo "-- last errors, grouped"
hpsql "select count(*), left(regexp_replace(coalesce(last_error,''),'[0-9]+','N','g'),160) from pulsar_queue where coalesce(last_error,'')<>'' group by 2 order by 1 desc limit 8"
echo "-- cron rows"
hpsql "select count(*) from pulsar_cron"

echo; echo "== web front (platform-site-sticks-1)"
$D inspect -f '{{.Config.Image}} | started {{.State.StartedAt}} | mem limit {{.HostConfig.Memory}} | cpus {{.HostConfig.NanoCpus}}' platform-site-sticks-1
$D inspect -f '{{range .Config.Env}}{{println .}}{{end}}' platform-site-sticks-1 2>/dev/null | grep -E '^(NODE_OPTIONS|NODE_ENV|NEXT_[A-Z_]*(REVALIDATE|CACHE)[A-Z_]*|PORT)=' | cut -c1-120
$D exec platform-site-sticks-1 node -e 'const v=require("v8").getHeapStatistics();console.log("heap used MB",(v.used_heap_size/1048576).toFixed(0),"limit MB",(v.heap_size_limit/1048576).toFixed(0))' 2>&1 | head -2
echo "-- requests to the web front per hour (last 12 h), by upstream"
jl '^rokct-ingress$' | grep -E '"(GET|POST|HEAD) ' | awk '{print substr($1,1,13)}' | sort | uniq -c | tail -12
echo "-- busiest paths, last 3 h"
since=$(date -u -d '3 hours ago' +%FT%T)
jl '^rokct-ingress$' | awk -v s="$since" 'substr($1,1,19) >= s' | grep -oE '"(GET|POST|HEAD) [^ ?"]*' | sort | uniq -c | sort -rn | head -12
echo "-- process threads and cpu time"
$D top platform-site-sticks-1 -o pid,nlwp,pcpu,rss,etime,time,args 2>&1 | cut -c1-160 | head -5
echo "-- its last log lines (json-file)"
timeout 30 $D logs --tail 15 platform-site-sticks-1 2>&1 | cut -c1-200
echo "-- cpu over 60 s by sysstat if kept"
sar -u 2>/dev/null | tail -8

echo; echo "== docker cleanup job"
sed -n '1,30p' /etc/cron.daily/rokct-docker-clean 2>&1 | grep -vE '^\s*$' | cut -c1-160

echo; echo "== engine starts per day"
a=(CONTAINER_NAME=rokct-sticks-engine)
timeout 120 sudo journalctl "${a[@]}" --since "7 days ago" -o json --output-fields=CONTAINER_ID --no-pager 2>/dev/null \
  | awk '{if (match($0,/"CONTAINER_ID":"[^"]*"/)) id=substr($0,RSTART,RLENGTH); if (match($0,/"__REALTIME_TIMESTAMP":"[0-9]+"/)) t=substr($0,RSTART+24,10); if (!(id in s)) {s[id]=1; print strftime("%F %H:%M", t, 1)}}'
echo "-- row security warning at start"
jl '^rokct-sticks-engine$' | grep -ciE 'row-level security is not enforced' | sed 's/^/lines: /'
echo "-- hub app starts per day (container names)"
echo "$NAMES" | grep -cE '^platform-app-[0-9]+$'

echo; echo "== app layout error detail (hub Error Log, RenderFlex)"
hpsql "select left(data::json->>'creation',19), left(regexp_replace(coalesce(data::json->>'error',''),'\s+',' ','g'),400) from \"tabPulsar Document\" where doctype='Error Log' and data::json->>'error' ilike '%RenderFlex%' order by 1 desc limit 3"
echo; echo "# end"
}

main 2>&1 | redact
