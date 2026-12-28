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
# How many Sticks stand in Ray's own three businesses, in the hub's own business and in the hub's team, and of what kind
# Which settings and lists of the hub went with the clean start of 27 December 2026 and didn't come back (Ray 2026-12-28: "No
# weather in morning brief"), and whether our own businesses have a company address with a town, which the brief's weather
# uses. It only reads: the live database on a read-only connection, and the clean start's own copy as a stream that is never
# opened as a database. own-businesses-owner.yml sends it along for one call, so it needs no hub update. The logs are public:
# names of settings, yes/no and counts only, never a value, a person or another business.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

[ $# -eq 0 ] || stop "settings_after_clean_start.sh takes nothing"
db=${HUB_DB_CONTAINER:-platform-db-1}
copy=$(sed -n 's/^copy=//p' "${FRESH_STATE_DIR:-/etc/rokct/fresh-start}/state" 2>/dev/null | tail -1)
[ -n "$copy" ] && [ -s "$copy/whole" ] || stop "the copy of the clean start is not on the server"
hub_db=$(cat "$copy/hub_db") || stop "the copy names no database"
work=$(mktemp -d) || stop "no room to work in"
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"
live() { # database, sql
  docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000' "$db" \
    psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d "$1" -c "$2" </dev/null 2>/dev/null
}
{
  echo 'COPY now (tenant, doctype, name, data) FROM stdin;'
  live "$hub_db" 'COPY (SELECT tenant, doctype, name, data::text FROM "tabPulsar Document") TO STDOUT' || exit 1
} >"$work/now" || stop "the live settings could not be read"
docker exec -i "$db" pg_restore -a -t 'tabPulsar Document' -f - <"$copy/$hub_db.pgdump" >"$work/before" 2>/dev/null || stop "the copy could not be read"
python3 - "$work/before" "$work/now" <<'PY' 2>/dev/null || stop "the settings could not be compared"
import collections, json, re, sys

HOME, OWN = "sticks-platforms", ("sticks-platforms", "supacharge", "cortex", "polaris")
PLACES = ((HOME, "Sticks Platforms"), ("_shared", "what every business starts with"), ("_platform", "the platform's own list"))
STAMPS = {"name", "doctype", "creation", "modified", "modified_by", "owner", "docstatus", "idx", "parent", "parenttype", "parentfield"}
SECRET = "Pulsar Secret"
ESC = {"\\": "\\", "n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}


def rows(path):
    order = None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            head = re.match(r"COPY .*?\((.*)\) FROM stdin;$", line)
            if head:
                order = [c.strip().strip('"') for c in head.group(1).split(",")]
            elif order and line.startswith("\\."):
                order = None
            elif order and "\t" in line:
                cells = [re.sub(r"\\(.)", lambda m: ESC.get(m.group(1), m.group(1)), c) for c in line.rstrip("\n").split("\t")]
                r = dict(zip(order, cells))
                yield r["tenant"], r["doctype"], r["name"], json.loads(r["data"])


def read(path):
    settings, secrets, counts = {}, {}, collections.Counter()
    town, office = set(), set()
    for tenant, doctype, name, data in rows(path):
        if doctype == name:
            settings[tenant, doctype] = {k: v for k, v in data.items() if k not in STAMPS and v not in (None, "", 0, "0", 0.0, False, [], {})}
        elif doctype == SECRET:
            one = data.get("docname") == data.get("doctype_name")
            key = "%s: %s" % (data.get("doctype_name"), data.get("fieldname")) if one else "%s (one of its rows): %s" % (data.get("doctype_name"), data.get("fieldname"))
            secrets.setdefault(tenant, set()).add(key)
        else:
            counts[tenant, doctype] += 1
        if doctype == "Address" and data.get("is_your_company_address") and str(data.get("city") or "").strip():
            town.add(tenant)
        if doctype == "Plan Answer" and data.get("question_key") == "head_office" and str(data.get("answer") or "").strip():
            office.add(tenant)
    return settings, secrets, counts, town, office


before, now = read(sys.argv[1]), read(sys.argv[2])
yes = lambda b: "yes" if b else "no"
for key in OWN:
    print("%s: company address with a town %s (before: %s), head office answered %s (before: %s)" % (
        key, yes(key in now[3]), yes(key in before[3]), yes(key in now[4]), yes(key in before[4])))
for key, label in PLACES:
    print("== " + label)
    for (tenant, doctype), was in sorted(before[0].items()):
        if tenant != key:
            continue
        have = now[0].get((tenant, doctype), {})
        gone = sorted(k for k in was if k not in have)
        other = sorted(k for k in was if k in have and have[k] != was[k])
        if gone or other:
            print("setting %s%s%s" % (doctype, ", gone: " + ", ".join(gone) if gone else "", ", different: " + ", ".join(other) if other else ""))
    for s in sorted(before[1].get(key, set()) - now[1].get(key, set())):
        print("key gone: " + s)
    for (tenant, doctype), n in sorted(before[2].items()):
        if tenant == key and not now[2].get((tenant, doctype)):
            print("list empty now: %s (%d)" % (doctype, n))
PY
