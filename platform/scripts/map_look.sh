#!/usr/bin/env bash
# Copyright (c) 2027 ROKCT INTELLIGENCE (PTY) LTD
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
# Does the Sticks' map work on the live server (Ray 2026-12-30: "Can sticks get a map? Say google map so they can search for
# businesses or poi on it by location")? It says whether the hub has the three Google settings, and when it does, asks Google
# for one search and one picture with the hub's own code. Nobody is asked about and nothing is kept: no card, no count, no row.
# own-businesses-owner.yml sends it along for one call, so it needs no hub update. The logs are public: yes/no, counts and
# Google's own word for a refusal only, never a setting's value, a place or an address.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

[ $# -eq 0 ] || stop "map_look.sh takes nothing"
cd "${ROOT_DIR:-/home/frappe/PlatformStack/platform}" || stop "no platform folder"
docker compose exec -T -u pulsar app python - <<'PY' 2>/dev/null || stop "the map does not work yet, or could not be looked at; the lines above say what was seen"
import importlib.util
import os
import re
import sys
import types

NAMES = ("GOOGLE_STICKS_MAP_KEY", "GOOGLE_MAP_PICTURE_KEY", "GOOGLE_MAP_PICTURE_SECRET")


def yes(value):
    return "yes" if value else "no"


def why(answer):
    """Google's own word for a refusal, such as API_KEY_IP_ADDRESS_BLOCKED: capitals only, so never a key or an address."""
    try:
        error = answer.json()["error"]
        words = [str(d.get("reason") or "") for d in error.get("details") or [] if isinstance(d, dict)] + [str(error.get("status") or "")]
    except Exception:
        words = []
    return next((w for w in words if re.fullmatch(r"[A-Z]+(_[A-Z]+)+", w)), "no reason given")


have = {n: str(os.environ.get(n) or "").strip() for n in NAMES}
for n in NAMES:
    print("%s is on the hub: %s" % (n, yes(have[n])))
if not have[NAMES[0]]:
    print("without the first one the map stays hidden; nothing was asked")
    sys.exit(1)
print("one key for both: %s" % yes(have[NAMES[0]] == have[NAMES[1]]))

path = os.path.join(os.environ.get("PULSAR_PLUGINS_ROOT") or "", "plugins", "google_maps", "pulsar", "cmds.py")
# The gateway's own list of calls isn't needed for this, and loading it would load every SDK.
sys.modules["pulsar.sdk_cmds_v16"] = types.SimpleNamespace(fn=lambda *a, **k: None)
import pulsar
from pulsar import sdk_paths
sdk_paths.install()
pulsar.sdk_cmds_v16 = sys.modules["pulsar.sdk_cmds_v16"]
spec = importlib.util.spec_from_file_location("map_look", path)
maps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(maps)

seen, ask = [], maps.fx.requests.post
maps.fx.requests.post = lambda *a, **k: seen.append(ask(*a, **k)) or seen[-1]
try:
    places, about = maps.places_of(maps._ask_google("hardware stores in Musina", "ZA"))
except Exception:
    print("search: refused, HTTP %s, %s" % (seen[-1].status_code, why(seen[-1])) if seen else "search: no answer from Google")
    sys.exit(1)
print("search: works, %d places, with words: %s" % (len(places), yes(about)))
url = maps.picture_url(places)
if not url:
    print("picture: no address could be made, so the card stands without its map")
    sys.exit(1)
try:
    got = maps.fx.requests.get(url, timeout=20)
except Exception:
    print("picture: no answer from Google")
    sys.exit(1)
fine = got.status_code == 200 and got.content[:8] == b"\x89PNG\r\n\x1a\n"
print("picture: %s, HTTP %s" % ("works" if fine else "refused", got.status_code))
sys.exit(0 if fine and places else 1)
PY
