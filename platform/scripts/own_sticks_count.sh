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
# (Ray 2026-12-28: "I have 16 sticks"). It only counts, on a read-only connection. own-businesses-owner.yml sends it along
# for one call, so it needs no hub update. The logs are public: kinds and counts only, never a Stick's name; every other
# business is counted together, in one line.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

[ $# -eq 0 ] || stop "own_sticks_count.sh takes nothing"
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=20000' "${HUB_DB_CONTAINER:-platform-db-1}" \
  psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d sticks_shared <<'SQL' 2>/dev/null || stop "the Sticks could not be counted"
WITH place AS (
  SELECT array_position(ARRAY['supacharge', 'cortex', 'polaris'], tenant) AS nr, tenant AS name, space_id
  FROM sticks_tenants WHERE tenant IN ('supacharge', 'cortex', 'polaris')
  UNION ALL SELECT 5, 'the hub''s own business', t.space_id FROM sticks_tenants t JOIN sticks_hub_team_space h ON h.org_id = t.org_id
  UNION ALL SELECT 6, 'the hub''s team', space_id FROM sticks_hub_team_space),
stick AS (
  SELECT coalesce(p.nr, 9) AS nr, coalesce(p.name, 'everybody else') AS name, b."archivedAt" IS NULL AS here,
         CASE WHEN k LIKE 'chief-of-staff:%' OR k IN ('sticks-hub-lead', 'sticks-hub-senior-chief-of-staff') THEN 'chief'
              WHEN k LIKE 'preset-team:%' THEN 'team' WHEN k = 'sticks-hub-reliability-engineer' THEN 'reliability'
              WHEN k LIKE 'sticks-market-watch:%' THEN 'market' ELSE 'other' END AS kind
  FROM (SELECT *, coalesce("spawnKey", '') AS k FROM bots) b LEFT JOIN place p ON p.space_id = b."spaceId"),
line AS (
  SELECT nr, name, count(*) FILTER (WHERE here) AS here, count(*) FILTER (WHERE here AND kind = 'chief') AS chief,
         count(*) FILTER (WHERE here AND kind = 'team') AS team, count(*) FILTER (WHERE here AND kind = 'market') AS market,
         count(*) FILTER (WHERE here AND kind = 'reliability') AS reliability, count(*) FILTER (WHERE here AND kind = 'other') AS other,
         count(*) FILTER (WHERE NOT here) AS away
  FROM stick GROUP BY nr, name)
SELECT name || ': ' || here || ' (who leads ' || chief || ', planned team ' || team || ', Market watch ' || market ||
       ', reliability engineer ' || reliability || ', other ' || other || '), archived ' || away
FROM (SELECT * FROM line UNION ALL
      SELECT 10, 'all together', coalesce(sum(here), 0), coalesce(sum(chief), 0), coalesce(sum(team), 0), coalesce(sum(market), 0),
             coalesce(sum(reliability), 0), coalesce(sum(other), 0), coalesce(sum(away), 0) FROM line) l
ORDER BY nr;
SQL
