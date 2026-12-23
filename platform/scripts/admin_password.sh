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
# A password changed in Occultation (production.env ADMIN_PASSWORD) is set on the live hub (Ray 2026-12-23: "if it's
# changed there it should update on deploy"). Deploy step, run from platform/ by deploy_master_control_plane.sh once the
# new hub has taken over. The hub itself looks whether the settings hold another password than last time (core
# pulsar.configured_password) and answers one word; an unchanged one signs nobody out. The password is in the hub's own
# environment already, so it is on no command line, and the hub's other words stay out of this log, which is public.
# Never stops a deploy: the sign-in check after it (signin_smoke.py) turns red when the two don't match.
said=$(timeout -k 10 "${ADMIN_PASSWORD_LIMIT:-120}" docker compose exec -T -u pulsar \
  -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
  app sh -c 'IGNITION_SITE="${IGNITION_SITE:-${PULSAR_SITE:-}}" exec python -m pulsar.configured_password' \
  2>/dev/null </dev/null | tail -1)
case "$said" in
kept) echo "Hub admin's password: not changed in the settings, left alone" ;;
changed) echo "Hub admin's password: changed in the settings, now set on the hub; sign-ins made with the old one have ended" ;;
changed-app-not-told)
  echo "::warning title=Hub admin's password::Changed in the settings and set on the hub, but the Sticks engine didn't answer: the app may stay signed in for up to 12 hours"
  ;;
empty) echo "::warning title=Hub admin's password::The settings hold none, so the one on the hub stays" ;;
*) echo "::warning title=Hub admin's password::The hub couldn't look whether it changed in the settings; the one on the hub stays as it was" ;;
esac
exit 0
