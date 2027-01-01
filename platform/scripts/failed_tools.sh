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
# Why a Stick's tools failed (Ray 2026-12-29: "Errors check why tools are failing", and his pictures of 2026-12-31). It only
# looks: read-only connections to the hub's and the engine's database. own-businesses-owner.yml sends it along for one call, so
# it needs no hub update. The logs are public. What it prints: for his own four businesses, which
# areas the plan's list leaves out of their Sticks; whether the two projects that he asked to close stand open; and how often
# a tool failed, by a reason out of the fixed list below. Never an error's own words, a project's name, a person or a Stick.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

days="${1:-5}"
[[ $# -le 1 && $days =~ ^[0-9]{1,2}$ ]] || stop "failed_tools.sh takes a number of days, or nothing"
ask() { # database, sql
  docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000' "${HUB_DB_CONTAINER:-platform-db-1}" \
    psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d "$1" -c "$2" </dev/null 2>/dev/null
}
# The hub's database is the only one with this table that holds the businesses' rows.
hub_db=""
for name in $(ask postgres "SELECT datname FROM pg_database WHERE datallowconn AND datname ~ '^[a-z0-9_]{1,63}$' AND datname NOT IN ('postgres', 'sticks_shared')"); do
  [ "$(ask "$name" "SELECT to_regclass('\"tabPulsar Document\"') IS NOT NULL")" = t ] &&
    [ "$(ask "$name" "SELECT EXISTS (SELECT 1 FROM \"tabPulsar Document\" WHERE tenant = 'cortex')")" = t ] && hub_db=$name && break
done
[ -n "$hub_db" ] || stop "the hub's database was not found"

areas="ARRAY['pulsar-accounts', 'pulsar-crm', 'pulsar-documents', 'pulsar-hr', 'pulsar-maintenance', 'pulsar-manufacturing', 'pulsar-projects', 'pulsar-quality', 'pulsar-selling', 'pulsar-stock', 'email', 'tenders']"
ask "$hub_db" "
  SELECT b.key || ': the hub''s list ' || CASE WHEN d.data IS NULL THEN 'was never sent' WHEN coalesce(d.data->>'allowed_plugins', '') IN ('', 'null') THEN 'leaves nothing out'
    ELSE 'leaves out ' || coalesce((SELECT string_agg(a, ', ' ORDER BY a) FROM unnest($areas) a WHERE NOT (d.data->>'allowed_plugins')::jsonb ? a), 'nothing') END
  FROM unnest(ARRAY['cortex', 'supacharge', 'polaris', 'sticks-platforms']) WITH ORDINALITY b(key, nr)
  LEFT JOIN (SELECT tenant, data::jsonb AS data FROM \"tabPulsar Document\" WHERE doctype = 'Hub Features') d ON d.tenant = b.key ORDER BY b.nr" ||
  stop "the plans' lists could not be read"
ask "$hub_db" "
  SELECT 'cortex ' || p.name || ': ' || CASE WHEN d.data IS NULL THEN 'not there' WHEN d.data->>'status' IN ('Open', 'Completed', 'Cancelled') THEN d.data->>'status' ELSE 'another state' END
    || ', tasks still open ' || (SELECT count(*) FROM \"tabPulsar Document\" t WHERE t.tenant = 'cortex' AND t.doctype = 'Task' AND t.data::jsonb->>'project' = p.name
                                 AND coalesce(t.data::jsonb->>'status', 'Open') NOT IN ('Completed', 'Cancelled'))
  FROM unnest(ARRAY['PROJ-0001', 'PROJ-0002']) p(name)
  LEFT JOIN (SELECT name, data::jsonb AS data FROM \"tabPulsar Document\" WHERE tenant = 'cortex' AND doctype = 'Project') d ON d.name = p.name ORDER BY p.name" ||
  stop "the projects could not be read"
ask sticks_shared "
  SELECT 'Sticks on a shared computer ' || count(*) FILTER (WHERE c.scope = 'team') || ', on one of their own ' || count(*) FILTER (WHERE c.scope = 'dedicated') || ', other ' || count(*) FILTER (WHERE c.scope IS NULL OR c.scope NOT IN ('team', 'dedicated'))
  FROM bots b LEFT JOIN computers c ON c.id = b.\"computerId\" WHERE b.\"archivedAt\" IS NULL" || stop "the computers could not be counted"

# Each call's end stands in the engine's database; its log held none of them when this looked there (2027-01-01).
ends=$(ask sticks_shared "
  SELECT jsonb_build_object('tool', payload->>'name', 'outcome', payload->>'outcome', 'why', left(payload->>'error', 2000), 'today', \"createdAt\" > now() - interval '1 day')
  FROM events WHERE type = 'agent.tool.completed' AND \"createdAt\" > now() - make_interval(days => $days)") || stop "the tools could not be read"
printf '%s\n' "$ends" | python3 -c '
import collections, json, re, sys
KNOWN = re.compile(r"^(shell|list_files|attach_file|read_file|write_file|connect_app|web_search|web_fetch|ask_user|pulsar_(find|get|create|update|submit)|documents_parse|tenders_[a-z]+|github_[a-z_]+|gmail_[a-z]+|email_[a-z]+|gdrive_[a-z_]+|calendar_[a-z_]+|ask_chief|business_job|schedule_[a-z]+|skill_[a-z]+|calculate)$")
WHY = (("the plan leaves it out", r"not in your plan"), ("a folder for the command is refused", r"cwd is not supported"), ("not there", r"ENOENT|not found|no such file"),
       ("cannot be connected right now", r"cannot be connected"), ("waits for the owner", r"owner has not said|said not now|waiting for"), ("not its job", r"Your job does not include"),
       ("no Pulsar account or tenant", r"no Pulsar account|tenant is not known"), ("took too long", r"timed? ?out|did not answer in time|too long"),
       ("asked with wrong words", r"is required|must be|[Ii]nvalid|[Uu]nrecognized"), ("a command that ended with a fault", r"^exit code"))
good, bad, today = collections.Counter(), collections.Counter(), collections.Counter()
for line in sys.stdin:
    try:
        r = json.loads(line[line.index("{"):])
    except ValueError:
        continue
    tool = str(r.get("tool") or "")
    tool = tool if KNOWN.match(tool) else "every other tool"
    if r.get("outcome") != "error":
        good[tool] += 1
        continue
    why = str(r.get("why") or "")
    key = tool, next((name for name, words in WHY if re.search(words, why)), "another reason")
    bad[key] += 1
    today[key] += r.get("today") is True
for (tool, why), n in sorted(bad.items(), key=lambda x: (x[0][0], -x[1], x[0][1])):
    print("failed | %s | %s | %d, %d of them in the last day, and %d went well" % (tool, why, n, today[tool, why], good[tool]))
print("all tools: %d went well, %d failed" % (sum(good.values()), sum(bad.values())))' || stop "the tools could not be added up"
exit 0
