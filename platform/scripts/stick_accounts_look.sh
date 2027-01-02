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
# Whether the Sticks at work have their account and the accounts of Sticks that are gone are switched off (Ray 2027-01-02:
# "Even a stateless stick? Board sticks?"). It only looks: read-only connections to the hub's and the engine's database, and
# the engine's own log. own-businesses-owner.yml sends it along for one call, so it needs no hub update. The logs are public:
# it prints counts only, never a Stick, a business or an account's name.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

[ $# -eq 0 ] || stop "stick_accounts_look.sh takes nothing"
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

sticks=$(ask sticks_shared "SELECT 'stick|' || id || '|' || CASE WHEN \"archivedAt\" IS NULL THEN 'work' ELSE 'archived' END FROM bots") || stop "the Sticks could not be read"
tokens=$(ask sticks_shared "SELECT 'token|' || stick_id || '|' FROM sticks_pulsar_tokens") || stop "the keys could not be read"
accounts=$(ask "$hub_db" "SELECT 'account|' || (data::jsonb->>'stick_id') || '|' || CASE WHEN coalesce(data::jsonb->>'enabled', '1') IN ('1', 'true') THEN 'on' ELSE 'off' END
  || CASE WHEN coalesce(data::jsonb->>'gone_on', '') <> '' THEN ' gone' ELSE '' END
  FROM \"tabPulsar Document\" WHERE doctype = 'Pulsar User' AND data::jsonb->>'is_stick' IN ('1', 'true') AND data::jsonb->>'stick_id' <> ''") || stop "the accounts could not be read"

printf '%s\n' "$sticks" "$tokens" "$accounts" | python3 -c '
import sys
sticks, tokens, accounts = {}, set(), {}
for line in sys.stdin:
    part = line.rstrip("\n").split("|")
    if part[0] == "stick":
        sticks[part[1]] = part[2]
    elif part[0] == "token":
        tokens.add(part[1])
    elif part[0] == "account":
        accounts.setdefault(part[1], set()).add(part[2])
for state, words in (("work", "Sticks at work"), ("archived", "archived Sticks")):
    here = [s for s in sticks if sticks[s] == state]
    on = [s for s in here if "on" in accounts.get(s, ())]
    off = [s for s in here if s in accounts and s not in on]
    print("%s: %d, account open %d, switched off %d (as gone %d), no account %d, no key %d" % (words, len(here), len(on), len(off),
          sum(any("gone" in a for a in accounts[s]) for s in off), sum(s not in accounts for s in here), sum(s not in tokens for s in here)))
gone = [s for s in accounts if s not in sticks]
print("Sticks that are gone: %d, account still open %d, switched off %d (as gone %d), key still kept %d" % (len(gone), sum("on" in accounts[s] for s in gone),
      sum("on" not in accounts[s] for s in gone), sum(any("gone" in a for a in accounts[s]) for s in gone), len(tokens - set(sticks))))' || stop "the counts could not be made"

# A made-up engine log for the tests stands in ENGINE_LOG.
if [ -n "${ENGINE_LOG:-}" ]; then log() { cat "$ENGINE_LOG"; }; else
  log() { journalctl -q -o cat --since "1 day ago" CONTAINER_NAME=rokct-sticks-engine 2>/dev/null; }
fi
log | { grep -aE 'the accounts of Sticks that are gone' || true; } | python3 -c '
import json, sys
passes = closed = failed = 0
for line in sys.stdin:
    if "switched off the accounts of Sticks that are gone" in line:
        passes += 1
        try:
            n = json.loads(line[line.index("{"):]).get("sticks")
        except ValueError:
            n = None
        closed += n if isinstance(n, int) else 0
    elif "closing the accounts of Sticks that are gone failed" in line:
        failed += 1
print("the engine in the last day: %d switched off in %d passes, %d calls failed" % (closed, passes, failed))' || stop "the log could not be read"
exit 0
