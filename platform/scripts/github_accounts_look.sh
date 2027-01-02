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
# Is the GitHub account RokctAI connected to Sticks, and how many other GitHub accounts are, for the hub's own business and for
# Ray's own three (Ray 2027-01-02: "Add the check"). It only looks, on a read-only connection. own-businesses-owner.yml sends it
# along for one call, so it needs no hub update. The logs are public: yes, no and counts only, never the name or number of
# another account; every other business is counted together, in one line. It doesn't ask GitHub anything.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

[ $# -eq 0 ] || stop "github_accounts_look.sh takes nothing"
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=20000' "${HUB_DB_CONTAINER:-platform-db-1}" \
  psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d sticks_shared <<'SQL' 2>/dev/null || stop "the GitHub accounts could not be looked at"
WITH place AS (
  SELECT DISTINCT 1 AS nr, 'the hub''s own business' AS name, org_id FROM sticks_hub_team_space
  UNION ALL SELECT 1 + array_position(ARRAY['supacharge', 'cortex', 'polaris'], tenant), tenant, org_id
  FROM sticks_tenants WHERE tenant IN ('supacharge', 'cortex', 'polaris')),
held AS (
  SELECT org_id, count(*) FILTER (WHERE lower(account) = 'rokctai') AS rokctai,
         count(*) FILTER (WHERE lower(account) IS DISTINCT FROM 'rokctai') AS other
  FROM sticks_github_installs GROUP BY org_id)
SELECT line FROM (
  SELECT p.nr, p.name || ': RokctAI connected ' || CASE WHEN coalesce(h.rokctai, 0) > 0 THEN 'yes' ELSE 'no' END ||
         ', other GitHub accounts ' || coalesce(h.other, 0) AS line
  FROM place p LEFT JOIN held h USING (org_id)
  UNION ALL
  SELECT 9, 'every other business together: RokctAI connected ' || CASE WHEN coalesce(sum(rokctai), 0) > 0 THEN 'yes' ELSE 'no' END ||
         ', other GitHub accounts ' || coalesce(sum(other), 0)
  FROM held WHERE org_id NOT IN (SELECT org_id FROM place)) l
ORDER BY nr;
SQL
