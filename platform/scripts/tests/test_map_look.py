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
"""The look at the Sticks' map (scripts/map_look.sh) with a stand-in for the hub and for Google: what it says for each state, and
that no setting, address or place ever reaches the log. MAP_PLUGIN=<plugins checkout> runs it on the real plugin's code."""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "map_look.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
# docker compose exec -T -u pulsar app python -: the program itself, here.
DOCKER = 'docker() { [ "$*" = "compose exec -T -u pulsar app python -" ] || return 9; python3 -; }'
KEYS = {"GOOGLE_STICKS_MAP_KEY": "hush-search", "GOOGLE_MAP_PICTURE_KEY": "hush-picture", "GOOGLE_MAP_PICTURE_SECRET": "aHVzaA=="}
GOOGLE = '''
import json, os
class Answer:
    def __init__(self, code, body): self.status_code, self.content = code, body
    def json(self): return json.loads(self.content)
def post(url, **kw):
    assert kw["headers"] == {"X-Goog-Api-Key": "hush-search"}
    code, body = json.loads(os.environ["SEARCH"])
    if not code: raise OSError("hush-search")
    return Answer(code, json.dumps(body).encode())
def get(url, **kw):
    assert "hush-picture" in url and "signature=" in url
    return Answer(int(os.environ["PICTURE"]), b"\\x89PNG\\r\\n\\x1a\\n" if os.environ["PICTURE"] == "200" else b"no")
'''
FX = "import types\nfrom pulsar import google as requests\nsession = db = None\ndef log_error(*a): pass\n"
PLUGIN = '''
import os
from pulsar import sdk_fx_v16 as fx
def _ask_google(words, country):
    r = fx.requests.post("https://search", headers={"X-Goog-Api-Key": os.environ["GOOGLE_STICKS_MAP_KEY"]})
    if r.status_code != 200: raise ValueError("refused")
    return r.json()
def places_of(answer): return answer["places"], answer.get("summary", "")
def picture_url(places):
    key, secret = os.environ.get("GOOGLE_MAP_PICTURE_KEY"), os.environ.get("GOOGLE_MAP_PICTURE_SECRET", "").strip()
    return "https://picture?key=%s&signature=x" % key if key and secret and places else ""
from pulsar import sdk_cmds_v16 as sc
sc.fn("api.sticks.places.ready", [], picture_url)
'''
PLACE = {"attribution": {"title": "Hush Shop", "url": "https://maps.google.com/?cid=1"}, "location": {"latitude": -22.3, "longitude": 30.0}}


class Look(unittest.TestCase):
    def look(self, *args, search=(200, {"places": [PLACE], "summary": "Hush words"}), picture="200", **keys):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "pulsar").mkdir()
            for name, text in (("__init__", ""), ("google", GOOGLE), ("sdk_fx_v16", FX), ("tenancy", ""), ("sdk_paths", "def install(): pass\n"), ("connector_access", "kept_under = stick_requester = None\n")):
                (tmp / "pulsar" / (name + ".py")).write_text(text)
            plugins = os.environ.get("MAP_PLUGIN")
            if not plugins:
                plugins = tmp
                (tmp / "plugins/google_maps/pulsar").mkdir(parents=True)
                (tmp / "plugins/google_maps/pulsar/cmds.py").write_text(PLUGIN)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_")}
            env.update(keys, ROOT_DIR=str(tmp), PYTHONPATH=str(tmp), PULSAR_PLUGINS_ROOT=str(plugins), SEARCH=json.dumps(search), PICTURE=picture)
            r = subprocess.run(["bash", "-c", '%s\nexport -f docker; bash "$@"' % DOCKER, "x", str(SCRIPT), *args], capture_output=True, text=True, env=env)
        self.assertNotIn("hush", (r.stdout + r.stderr).lower())
        self.assertNotIn("https", r.stdout + r.stderr)
        return r.returncode, r.stdout

    def test_all_there_and_working(self):
        code, said = self.look(**KEYS)
        self.assertEqual(code, 0, said)
        self.assertEqual(said, "".join("%s is on the hub: yes\n" % k for k in KEYS) + "one key for both: no\nsearch: works, 1 places, with words: yes\npicture: works, HTTP 200\n")

    def test_without_the_search_key_nothing_is_asked(self):
        code, said = self.look(search=(0, {}))
        self.assertEqual((code, said.count(": no\n")), (2, 3))
        self.assertIn("the map stays hidden; nothing was asked", said)

    def test_without_the_secret_the_picture_is_missing(self):
        code, said = self.look(**dict(KEYS, GOOGLE_MAP_PICTURE_SECRET=" "))
        self.assertEqual(code, 2)
        self.assertIn("GOOGLE_MAP_PICTURE_SECRET is on the hub: no\n", said)
        self.assertIn("search: works", said)
        self.assertIn("picture: no address could be made", said)

    def test_google_says_no_in_its_own_word_only(self):
        for error, word in (({"status": "PERMISSION_DENIED", "message": "hush-search", "details": [{"reason": "API_KEY_IP_ADDRESS_BLOCKED"}]}, "API_KEY_IP_ADDRESS_BLOCKED"),
                            ({"status": "PERMISSION_DENIED", "details": [{"reason": "hush-search"}]}, "PERMISSION_DENIED"), ({"status": "hush"}, "no reason given")):
            code, said = self.look(search=(403, {"error": error}), **KEYS)
            self.assertEqual(code, 2)
            self.assertIn("search: refused, HTTP 403, %s\n" % word, said)

    def test_no_answer_and_a_refused_picture(self):
        self.assertIn("search: no answer from Google\n", self.look(search=(0, {}), **KEYS)[1])
        code, said = self.look(picture="403", **KEYS)
        self.assertEqual(code, 2)
        self.assertIn("picture: refused, HTTP 403\n", said)

    def test_it_takes_nothing(self):
        self.assertEqual(self.look("x", **KEYS), (2, ""))

    def test_the_workflow_offers_it(self):
        self.assertIn("failed-tools, map-look,", WORKFLOW)
        self.assertIn("map-look) file=map_look.sh ACTION= ;;", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
