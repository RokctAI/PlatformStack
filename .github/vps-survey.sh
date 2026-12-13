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
echo "# Stability survey $(date -u +%FT%TZ)"
echo; echo "== host"
echo "booted: $(uptime -s)  load: $(cut -d' ' -f1-3 /proc/loadavg)  cpus: $(nproc)"
last -x reboot shutdown 2>/dev/null | head -5

echo; echo "== containers (name | status | restarts | oomkilled | started | log driver)"
for c in $($D ps -a --format '{{.Names}}'); do
  $D inspect -f "$c | {{.State.Status}} | {{.RestartCount}} | {{.State.OOMKilled}} | {{.State.StartedAt}} | {{.HostConfig.LogConfig.Type}} {{.HostConfig.LogConfig.Config}}" "$c"
done

echo; echo "== container die/oom events docker still holds (count first last action name exit)"
timeout 20 $D events --since $SINCE --until "$(date -u +%FT%TZ)" --filter event=die --filter event=oom \
  --format '{{.Time}} {{.Action}} {{.Actor.Attributes.name}} exit={{index .Actor.Attributes "exitCode"}}' 2>&1 \
  | while read -r t rest; do printf '%s\t%s\n' "$(date -u -d "@$t" '+%F %T' 2>/dev/null || echo "$t")" "$rest"; done | group 30

echo; echo "== kernel OOM kills (7 days)"
sudo journalctl -k --since "7 days ago" -o short-iso --no-pager 2>/dev/null | grep -iE 'out of memory|oom-kill|killed process' | cut -c1-200 | tail -15
echo "count: $(sudo journalctl -k --since '7 days ago' --no-pager 2>/dev/null | grep -ciE 'killed process')"

echo; echo "== docker daemon errors and warnings (7 days, grouped)"
sudo journalctl -u docker --since "7 days ago" -o short-iso --no-pager 2>/dev/null | grep -E 'level=(error|warning|fatal)|panic' \
  | sed -E 's/^([^ ]+) [^ ]+ [^:]+: /\1\t/; s/time="[^"]*" //' | normkey | group 12

for c in $ENGINE $HUB $WORKER $SCHED; do
  echo; echo "== $c logs, 7 days"
  echo "lines: $(logs "$c" | wc -l)  oldest kept: $(logs "$c" | head -1 | cut -c1-19)"
  echo "-- errors grouped by cause"
  logs "$c" | grep -E "$ERRPAT" | grep -v 'Traceback (most recent call last)' \
    | awk '{ts=$1; $1=""; m=$0
        if (match(m,/"msg":"[^"]*"/)) { x=substr(m,RSTART+7,RLENGTH-8); if (match(m,/"message":"[^"]*"/)) x=x" :: "substr(m,RSTART+11,RLENGTH-12); m=x }
        print ts"\t"m}' | normkey | group 15
  echo "-- slow requests over 5 s, where the log line carries a time"
  logs "$c" | grep -E '"(responseTime|durationMs|duration)":[0-9]{4,}' \
    | awk '{ts=$1; m=$0; u=""
        if (match(m,/"url":"[^"?]*/)) u=substr(m,RSTART+7,RLENGTH-7); else if (match(m,/"msg":"[^"]*"/)) u=substr(m,RSTART+7,RLENGTH-8)
        if (match(m,/"(responseTime|durationMs|duration)":[0-9.]+/)) {split(substr(m,RSTART,RLENGTH),a,":"); if (a[2]+0>5000) print ts"\t"u}}' \
    | normkey | group 10
  echo "-- restarts and boots seen in the log"
  logs "$c" | grep -iE 'listening on|server listening|booting worker|starting gunicorn|boot pass|shutting down|received SIG' \
    | awk '{ts=$1; $1=""; print ts"\t"$0}' | normkey | group 8
done

echo; echo "== ingress (nginx) 7 days"
echo "lines: $(logs $INGRESS | wc -l)  oldest kept: $(logs $INGRESS | head -1 | cut -c1-19)"
echo "-- status counts"
logs $INGRESS | awk '$10 ~ /^[0-9][0-9][0-9]$/ {print $10}' | sort | uniq -c | sort -rn | head -12
echo "-- 5xx and 499 by path"
logs $INGRESS | awk '$10 ~ /^(5[0-9][0-9]|499)$/ {p=$8; sub(/\?.*/,"",p); print $1"\t"$10" "$7" "p}' | normkey | group 25
echo "-- 5xx per day"
logs $INGRESS | awk '$10 ~ /^5[0-9][0-9]$/ {print substr($1,1,10)}' | sort | uniq -c
echo "-- nginx errors (upstream timeouts, connect failures)"
logs $INGRESS | grep -E '\[(error|crit|alert|emerg)\]' \
  | sed -E 's/^([^ ]+) .*\[(error|crit|alert|emerg)\] [0-9#]+: (\*[0-9]+ )?/\1\t/; s/, client: [^,]*//; s/, server: [^,]*//; s/, request: "([A-Z]+) ([^ ?"]*)[^"]*"/ \1 \2/; s/, upstream: "[a-z]+:\/\/[^/"]*/ upstream /; s/", host:.*//; s/, host:.*//' \
  | normkey | group 15

echo; echo "== hub Error Log table"
hpsql "select count(*) from \"tabPulsar Document\" where doctype='Error Log'" | sed 's/^/rows kept: /'
hpsql "select min(data::json->>'creation') from \"tabPulsar Document\" where doctype='Error Log'" | sed 's/^/oldest kept: /'
echo "-- per day, last 7 days"
hpsql "select left(data::json->>'creation',10), count(*) from \"tabPulsar Document\" where doctype='Error Log' and data::json->>'creation' >= $SINCE7 group by 1 order by 1"
echo "-- grouped by method and error start (count | first | last | method | error)"
hpsql "select count(*), min(left(data::json->>'creation',19)), max(left(data::json->>'creation',19)), left(coalesce(data::json->>'method',''),70), left(regexp_replace(regexp_replace(coalesce(data::json->>'error',''),'[0-9]+','N','g'),'\s+',' ','g'),150) from \"tabPulsar Document\" where doctype='Error Log' and data::json->>'creation' >= $SINCE7 group by 4,5 order by 1 desc limit 30"
echo "-- grouped by the last line of the traceback"
hpsql "with e as (select data::json->>'creation' c, regexp_split_to_array(btrim(coalesce(data::json->>'error',''), E' \n'), E'\n') a from \"tabPulsar Document\" where doctype='Error Log' and data::json->>'creation' >= $SINCE7) select count(*), min(left(c,19)), max(left(c,19)), left(regexp_replace(a[array_length(a,1)],'[0-9]+','N','g'),160) from e group by 4 order by 1 desc limit 20"

echo; echo "== hub background jobs"
hpsql "select doctype, count(*) from \"tabPulsar Document\" where doctype ilike '%job%' or doctype ilike '%queue%' or doctype ilike '%schedul%' group by 1 order by 2 desc limit 15"
echo "-- email queue by status"
hpsql "select data::json->>'status', count(*), min(left(data::json->>'creation',10)) from \"tabPulsar Document\" where doctype='Email Queue' group by 1 order by 2 desc"
echo "-- scheduled job log, 7 days"
hpsql "select data::json->>'status', count(*) from \"tabPulsar Document\" where doctype='Scheduled Job Log' and data::json->>'creation' >= $SINCE7 group by 1"
hpsql "select left(data::json->>'scheduled_job_type',80), count(*), min(left(data::json->>'creation',19)) from \"tabPulsar Document\" where doctype='Scheduled Job Log' and data::json->>'status'='Failed' and data::json->>'creation' >= $SINCE7 group by 1 order by 2 desc limit 15"
echo "-- redis queues and memory"
for r in $($D ps --format '{{.Names}}' | grep -i redis); do
  echo "[$r]"
  for k in $($D exec $r redis-cli --no-auth-warning --scan --pattern 'rq:queue:*' 2>/dev/null | head -20); do
    echo "$k $($D exec $r redis-cli --no-auth-warning llen "$k" 2>&1)"
  done
  $D exec $r redis-cli --no-auth-warning info memory 2>&1 | grep -E '^(used_memory_human|maxmemory_human|maxmemory_policy)' | tr -d '\r'
  $D exec $r redis-cli --no-auth-warning info stats 2>&1 | grep -E '^(evicted_keys|rejected_connections)' | tr -d '\r'
  $D exec $r redis-cli --no-auth-warning info persistence 2>&1 | grep -E '^(rdb_last_bgsave_status|aof_last_write_status)' | tr -d '\r'
done
echo "-- scheduler last lines"
logs $SCHED | tail -3 | cut -c1-200

echo; echo "== engine background work"
epsql "select status, count(*), min(\"createdAt\") from runs group by 1 order by 2 desc"
epsql "select count(*) from runs where status in ('queued','running','pending') and \"createdAt\" < now() - interval '1 hour'" | sed 's/^/runs queued or running over 1 h: /'
epsql "select count(*) from runs where \"createdAt\" >= now() - interval '7 days'" | sed 's/^/runs in 7 days: /'

echo; echo "== memory"
free -m
echo "-- memory pressure"
cat /proc/pressure/memory 2>/dev/null
echo; echo "== containers now (name | cpu | mem | mem%)"
timeout 60 $D stats --no-stream --format '{{.Name}} | {{.CPUPerc}} | {{.MemUsage}} | {{.MemPerc}}' 2>&1 | sort -t'|' -k4 -rn | head -25

echo; echo "== disk"
df -hT -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null
df -i / 2>/dev/null | tail -1 | awk '{print "inodes used on /: "$5}'
timeout 60 $D system df 2>&1
echo "-- journald"
sudo journalctl --disk-usage 2>&1
grep -hE '^[^#]*(SystemMaxUse|SystemKeepFree|MaxRetentionSec|RateLimitBurst|RateLimitIntervalSec|Storage)=' /etc/systemd/journald.conf /etc/systemd/journald.conf.d/*.conf 2>/dev/null || echo "journald limits: none set (defaults)"
sudo journalctl --since "7 days ago" -u systemd-journald --no-pager 2>/dev/null | grep -c 'Suppressed' | sed 's/^/rate-limit suppression notices in 7 days: /'
echo "-- biggest docker volumes"
sudo du -sh /var/lib/docker/volumes/* 2>/dev/null | sort -rh | head -10 | sed -E 's#/var/lib/docker/volumes/##'
echo "-- biggest container json log files"
sudo sh -c 'du -sh /var/lib/docker/containers/*/*-json.log 2>/dev/null' | sort -rh | head -8 | sed -E 's#/var/lib/docker/containers/([0-9a-f]{12})[0-9a-f]*/.*#\1#'

for which in hub engine; do
  echo; echo "== postgres ($which)"
  if [ $which = hub ]; then q=hpsql0; else q=epsql; fi
  $q "show max_connections" | sed 's/^/max_connections: /'
  $q "select datname, state, count(*) from pg_stat_activity where datname is not null group by 1,2 order by 3 desc limit 15"
  $q "select count(*) from pg_stat_activity where state='idle in transaction' and now()-state_change > interval '5 minutes'" | sed 's/^/idle in transaction over 5 min: /'
  $q "select count(*) from pg_stat_activity where state='active' and now()-query_start > interval '30 seconds'" | sed 's/^/queries running over 30 s: /'
  echo "-- database sizes"
  $q "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database where not datistemplate order by pg_database_size(datname) desc limit 15"
done
echo "-- hub biggest tables (name | size | live rows | dead rows | last autovacuum)"
hpsql "select relname, pg_size_pretty(pg_total_relation_size(relid)), n_live_tup, n_dead_tup, coalesce(to_char(last_autovacuum,'YYYY-MM-DD'),'never') from pg_stat_user_tables order by pg_total_relation_size(relid) desc limit 12"
echo "-- hub biggest document types"
hpsql "select doctype, count(*) from \"tabPulsar Document\" group by 1 order by 2 desc limit 15"
echo "-- hub document types added in the last 7 days"
hpsql "select doctype, count(*) from \"tabPulsar Document\" where data::json->>'creation' >= $SINCE7 group by 1 order by 2 desc limit 12"
echo "-- engine biggest tables (name | size | live rows | dead rows | last autovacuum)"
epsql "select relname, pg_size_pretty(pg_total_relation_size(relid)), n_live_tup, n_dead_tup, coalesce(to_char(last_autovacuum,'YYYY-MM-DD'),'never') from pg_stat_user_tables order by pg_total_relation_size(relid) desc limit 12"
echo; echo "# end"
}

main 2>&1 | redact
