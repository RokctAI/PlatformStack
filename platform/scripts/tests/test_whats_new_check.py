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
"""The list of what each server update brings people: the real one is well made, and a build without its entry stops."""

import contextlib
import copy
import importlib.util
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("whats_new_check", SCRIPTS / "whats_new_check.py")
wn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wn)

LINE = {"text": "Ask a Stick to send an invoice.", "way": "Home, tap a Stick", "who": "business", "needs": ["erp"], "apps": {"sticks": "1.2.59"}}
GOOD = {"updates": [{"update": "2.5.9", "date": "2027-01-01", "nothing": "only mends"},
                    {"update": "2.5.10", "date": "2027-01-02", "lines": [LINE]}]}


class TheList(unittest.TestCase):
    def test_the_real_one(self):
        self.assertEqual(wn.faults(json.loads(wn.LIST.read_text(encoding="utf-8"))), [])

    def test_a_good_one(self):
        self.assertEqual(wn.faults(GOOD, "2.5.10", {"erp"}), [])

    def test_a_build_without_its_entry_stops(self):
        for building in ("2.5.11", "2.5.9"):
            self.assertIn(f"this build makes update {building}", wn.faults(GOOD, building)[0])

    def test_what_is_wrong_is_named(self):
        def with_line(**more):
            d = copy.deepcopy(GOOD)
            d["updates"][1]["lines"][0].update(more)
            return wn.faults(d, sdks={"erp"})
        for more, word in (({"text": " "}, "no text"), ({"way": ""}, "how people get there"), ({"text": "x" * 131}, "131 letters"),
                           ({"who": "ray"}, "who is one of"), ({"apps": {}}, "apps names"), ({"apps": {"sticks": "next"}}, "no version"),
                           ({"needs": ["books"]}, "no SDK in this build"), ({"needs": "erp"}, "a list"), ({"note": "x"}, "unknown field note")):
            found = with_line(**more)
            self.assertEqual(len(found), 1, (more, found))
            self.assertIn(word, found[0])

        def with_row(**more):
            d = copy.deepcopy(GOOD)
            d["updates"][1].update(more)
            return " ".join(wn.faults(d))
        self.assertIn("after a later one", with_row(update="2.5.8"))
        self.assertIn("no update number", with_row(update="next"))
        self.assertIn("no day", with_row(date="2027-13-01"))
        self.assertIn("before the one above", with_row(date="2026-12-31"))
        self.assertIn('either "lines"', with_row(nothing="both"))
        self.assertIn('either "lines"', with_row(lines=[]))
        for bad in ([], {}, {"updates": []}, {"updates": ["x"]}, {"updates": [{"update": "1.1", "date": "2027-01-01", "lines": ["x"]}]}):
            self.assertTrue(wn.faults(bad), bad)

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as d:
            f, sdk = Path(d) / "n.json", Path(d) / "sdk"
            (sdk / "pay" / "erp").mkdir(parents=True)
            f.write_text(json.dumps(GOOD), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(wn.main(["--file", str(f), "--for", "2.5.10", "--sdks", str(sdk)]), 0)
                self.assertEqual(wn.main(["--file", str(f), "--for", "2.5.11"]), 1)
                f.write_text("{", encoding="utf-8")
                self.assertEqual(wn.main(["--file", str(f)]), 1)
            self.assertEqual(out.getvalue().count("::error"), 2)

    def test_the_build_asks_and_the_image_holds_it(self):
        build = (SCRIPTS.parents[1] / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        self.assertLess(build.index('whats_new_check.py --for "$VERSION"'), build.index("Fetch the repos and put the apps together"))
        self.assertRegex(build, r"whats_new_check\.py --sdks pulsar-stage/sdk")
        docker = (SCRIPTS.parent / "pulsar" / "Dockerfile").read_text(encoding="utf-8")
        place = re.search(r"PULSAR_WHATS_NEW_FILE=(\S+)", docker)[1]
        self.assertRegex(docker, r"COPY .*whats_new\.json " + re.escape(place))


if __name__ == "__main__":
    unittest.main()
