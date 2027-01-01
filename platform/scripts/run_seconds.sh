#!/usr/bin/env bash
# Copyright (c) 2026 ROKCT INTELLIGENCE (PTY) LTD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, version 3.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
#
# Where a Stick's seconds go, from send to answer (Ray 2026-12-28: "Measure it"): how much is the AI and how much is our own
# server. It only looks: a read-only connection to the engine's database, and the times in the engine's own log. own-businesses-owner.yml
# sends it along for one call, so it needs no hub update. The logs are public: seconds and counts only, never a word of a chat,
# a name of a person, a Stick or a business, or the name of a tool somebody connected.
#
# The engine writes down when a message came, when the run began, when each call to the AI ended, when each tool ended, when the
# first word was out and when the run was done. It doesn't write when the first call to the AI began, so that one gap holds both
# our own getting ready and the AI. It is parted with the later calls of the same model: their seconds by the words they wrote.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

days="${1:-14}"
[[ $# -le 1 && $days =~ ^[0-9]{1,2}$ ]] || stop "run_seconds.sh takes a number of days, or nothing"

docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000 -c TimeZone=UTC' "${HUB_DB_CONTAINER:-platform-db-1}" \
  psql -X -q -At -v ON_ERROR_STOP=1 -v days="$days" -U postgres -d sticks_shared <<'SQL' 2>/dev/null || stop "the seconds could not be read"
-- A read-only connection makes no helper views, so it is one question.
WITH run AS MATERIALIZED (
  SELECT r.id, r.trigger, r."createdAt" AS made, r."startedAt" AS began, r."firstResponseAt" AS word, r."completedAt" AS done,
         CASE WHEN r.trigger = 'user' THEN coalesce(m."createdAt", r."createdAt") ELSE r."createdAt" END AS sent,
         (SELECT min(e."createdAt") FROM events e WHERE e."runId" = r.id AND e.type = 'run.started') AS known
  FROM runs r LEFT JOIN messages m ON m.id = r."sourceMessageId"
  WHERE r.status = 'completed' AND r."startedAt" IS NOT NULL AND r."completedAt" IS NOT NULL
    AND r."createdAt" > now() - make_interval(days => :days)
    AND (SELECT count(*) FROM attempts a WHERE a."runId" = r.id) = 1),
mark AS (
  SELECT u."runId" AS id, 'ai' AS what, u."createdAt" AS at, coalesce(u."outputTokens", 0) AS words, u.model,
         coalesce(u."cacheReadTokens", 0) AS kept, coalesce(u."inputTokens", 0) + coalesce(u."cacheWriteTokens", 0) AS fresh
  FROM usage_records u JOIN run ON run.id = u."runId"
  UNION ALL
  SELECT e."runId", 'tool', e."createdAt", 0, NULL, 0, 0 FROM events e JOIN run ON run.id = e."runId" WHERE e.type = 'agent.tool.completed'),
gap AS MATERIALIZED (
  SELECT m.*, row_number() OVER w AS nr, greatest(0, extract(epoch FROM m.at - coalesce(lag(m.at) OVER w, r.began)))::float8 AS s, lag(m.what) OVER w AS after
  FROM mark m JOIN run r ON r.id = m.id WINDOW w AS (PARTITION BY m.id ORDER BY m.at, m.what)),
-- What a call to a model takes: its seconds before the words, and for each word piece it writes.
pace AS (
  SELECT model, count(*) AS n, regr_slope(s, words) AS each, regr_intercept(s, words) AS base
  FROM gap WHERE what = 'ai' AND after = 'tool' AND s < 300 GROUP BY model HAVING count(*) >= 20),
part AS MATERIALIZED (
  SELECT r.id, CASE WHEN r.trigger = 'user' AND count(*) FILTER (WHERE g.what = 'tool') = 0 THEN '1 chat, no tools'
                    WHEN r.trigger = 'user' THEN '2 chat, with tools' WHEN r.trigger = 'routine' THEN '3 scheduled' ELSE '4 other' END AS kind,
         extract(epoch FROM r.done - r.sent)::float8 AS total, extract(epoch FROM r.word - r.sent)::float8 AS word,
         greatest(0, extract(epoch FROM r.made - r.sent))::float8 AS before, greatest(0, extract(epoch FROM r.began - r.made))::float8 AS queue,
         greatest(0, extract(epoch FROM r.known - r.began))::float8 AS known,
         max(g.s) FILTER (WHERE g.nr = 1) AS first, max(p.base + p.each * g.words) FILTER (WHERE g.nr = 1) AS first_ai,
         coalesce(sum(g.s) FILTER (WHERE g.what = 'ai' AND g.nr > 1), 0) AS later_ai, coalesce(sum(g.s) FILTER (WHERE g.what = 'tool'), 0) AS tools,
         greatest(0, extract(epoch FROM r.done - max(g.at)))::float8 AS finish,
         count(*) FILTER (WHERE g.what = 'ai') AS calls, count(*) FILTER (WHERE g.what = 'tool') AS used,
         max(g.kept) FILTER (WHERE g.nr = 1) AS kept, max(g.fresh) FILTER (WHERE g.nr = 1) AS fresh, max(g.words) FILTER (WHERE g.nr = 1) AS words,
         -- Auto asks the cheapest model which one should do the job, before the first call; that is the AI too.
         EXISTS (SELECT 1 FROM sticks_harness_events h WHERE h.run = r.id AND h.kind = 'route' AND h.reason NOT LIKE 'simple ask%') AS picked
  FROM run r JOIN gap g ON g.id = r.id LEFT JOIN pace p ON p.model = g.model
  GROUP BY r.id, r.trigger, r.sent, r.made, r.began, r.known, r.word, r.done
  HAVING min(g.what) FILTER (WHERE g.nr = 1) = 'ai'),
line(o, kind, i, text) AS (
  SELECT 0, '', 0, 'runs: ' || count(*) || ' done in one go, from ' || coalesce(min(made)::date::text, '-') || ' to ' || coalesce(max(made)::date::text, '-') FROM run
  UNION ALL
  SELECT 1, kind, v.i, kind || ' | ' || v.name || ' | n ' || count(v.s) || ' | usual ' || coalesce(round((percentile_cont(0.5) WITHIN GROUP (ORDER BY v.s))::numeric, 2)::text, '-')
         || 's | slow 1 in 10 ' || coalesce(round((percentile_cont(0.9) WITHIN GROUP (ORDER BY v.s))::numeric, 2)::text, '-') || 's | mean ' || coalesce(round(avg(v.s)::numeric, 2)::text, '-') || 's'
  FROM part, LATERAL (VALUES
    (1, 'whole answer', total), (2, 'first word', word), (3, 'waits behind an earlier message', before), (4, 'waits for a free place', queue),
    (5, 'began to known', known), (6, 'first gap (getting ready and AI)', first), (7, '- of it AI, by the later calls', first_ai),
    (8, '- of it ours, the rest', CASE WHEN NOT picked THEN greatest(0, first - first_ai) END),
    (9, '- the rest, where the AI chose the model first', CASE WHEN picked THEN greatest(0, first - first_ai) END), (10, 'later AI calls', later_ai),
    (11, 'tools', tools), (12, 'finishing', finish)) v(i, name, s)
  GROUP BY kind, v.i, v.name
  UNION ALL
  SELECT 2, kind, 0, kind || ' | AI calls ' || round(avg(calls), 1) || ', tools ' || round(avg(used), 1) || ' | first call reads: kept '
         || round((percentile_cont(0.5) WITHIN GROUP (ORDER BY kept))::numeric) || ', fresh ' || round((percentile_cont(0.5) WITHIN GROUP (ORDER BY fresh))::numeric)
         || ', writes ' || round((percentile_cont(0.5) WITHIN GROUP (ORDER BY words))::numeric)
  FROM part GROUP BY kind
  UNION ALL
  SELECT 3, '', (row_number() OVER (ORDER BY n DESC))::int, 'model ' || row_number() OVER (ORDER BY n DESC)
         || CASE WHEN model ~ '^claude-(haiku|sonnet|opus)[0-9-]*$' THEN ' (' || model || ')' ELSE '' END
         || ' | calls ' || n || ' | before it writes ' || coalesce(round(base::numeric, 2)::text, '-') || 's | each 100 word pieces ' || coalesce(round((each * 100)::numeric, 2)::text, '-') || 's'
  FROM pace)
SELECT text FROM line ORDER BY o, kind, i;
SQL

# The tools by kind, from the engine's log: what each took by its own clock.
# A made-up engine log for the tests stands in ENGINE_LOG.
if [ -n "${ENGINE_LOG:-}" ]; then log() { cat "$ENGINE_LOG"; }; else
  log() { journalctl -q -o cat --since "$days days ago" CONTAINER_NAME=rokct-sticks-engine 2>/dev/null; }
fi
log | grep -aE '"message":"(agent\.tool\.completed|[a-z.]*event_loop_stalled)"' | awk '
  function field(name,  t) { if (!match($0, "\"" name "\":\"?[^\",}]*")) return ""; t = substr($0, RSTART, RLENGTH); sub(/^[^:]*:"?/, "", t); return t }
  /event_loop_stalled/ { print "engine stood still\t" field("event_loop.stall_ms"); next }
  {
    t = field("tool"); k = "apps somebody connected, and the rest"
    if (t ~ /^web_(search|fetch)$/) k = "web search and pages"
    else if (t ~ /^(read_file|write_file|list_files|attach_file|view_image)$/) k = "one file read, written or listed"
    else if (t == "shell") k = "a command on a Stick'"'"'s computer"
    else if (t ~ /^(browser|computer|screen|user_computer)_/) k = "a browser or a screen"
    else if (t ~ /^pulsar_/ || t ~ /^(business_|tenders_|bbbee|billing|check_credits)/) k = "the business records (Pulsar)"
    else if (t ~ /^(gmail|email|m365|calendar|gdrive|slack|whatsapp|xero|sage|qbo|linkedin|github)_/) k = "mail, calendar and other plugins"
    else if (t ~ /^(run_subagent|message_(agent|bot)|ask_bot|handoff_to_bot)$/) k = "another Stick or a helper"
    else if (t ~ /^generate_|^documents_/) k = "pictures and papers"
    else if (t ~ /^(board|ticket|schedule|skill|scratchpad|weekly|task|goal)/ || t ~ /memory|history|^remember$|^set_|^update_|^complete_goal$|^calculate$/) k = "the Stick'"'"'s own board, notes and schedules"
    ms = field("tool.duration_ms"); if (ms ~ /^[0-9]+$/) print k "\t" ms
  }' | sort -t"$(printf '\t')" -k1,1 -k2,2n | awk -F'\t' '
  function out() { if (n) printf "tool | %s | n %d | usual %.2fs | slow 1 in 10 %.2fs | together %.0fs\n", last, n, v[int((n + 1) / 2)] / 1000, v[int(n * 0.9 + 0.999)] / 1000, sum / 1000 }
  $1 != last { out(); last = $1; n = 0; sum = 0 }
  { v[++n] = $2; sum += $2 }
  END { out() }'
exit 0
