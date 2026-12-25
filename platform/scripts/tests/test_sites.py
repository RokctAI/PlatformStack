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
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("sites", Path(__file__).resolve().parent.parent / "sites.py")
sites = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sites)

GOOD = {"name": "polaris", "repo": "https://github.com/RokctAI/polaris-web", "ref": "abc123",
        "domains": ["polaris.example.co.za", "www.polaris.example.co.za"], "memory": "512m"}


def load(entries):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.json"
        p.write_text(json.dumps({"sites": entries}))
        return sites.load(p)


class SitesTest(unittest.TestCase):
    def test_render(self):
        s = load([GOOD])
        c = sites.render_compose(s)
        self.assertIn("site-polaris:", c)
        self.assertIn('image: "ghcr.io/rokctai/site-polaris:latest"', c)
        self.assertNotIn("build:", c)
        self.assertIn('memory: 512m\n          cpus: "1.0"', c)  # a busy site leaves the hub its processors
        r = sites.render_routes(s)
        self.assertIn("polaris.example.co.za http://site-polaris:3000", r)
        self.assertIn("www.polaris.example.co.za http://site-polaris:3000", r)

    def test_a_site_knows_the_inside_way_to_the_hub(self):
        """Signing in goes there with the visitor's address. The name, the port and the domains are those of the hub."""
        c = sites.render_compose(load([GOOD]))
        self.assertIn("- ROKCT_INNER_ORIGIN=http://hub-app:8000\n", c)
        self.assertIn("- ROKCT_INNER_HOSTS=${SITE_NAME:-platform.usesticks.com},"
                      "${BUSINESS_BASE_DOMAIN:+.}${BUSINESS_BASE_DOMAIN:-}\n", c)
        hub = (sites.HERE / "docker-compose.yml").read_text()
        app = hub.split("\n  app:\n")[1].split("\n  ocr:\n")[0]
        self.assertIn("rokct_tenants:\n        aliases: [hub-app]", app)
        self.assertIn("HUB_UPSTREAM: http://app:8000", hub)
        self.assertNotRegex(app, r"(?m)^    ports:")  # nobody outside can reach it, so nobody can write an address there

    def test_static(self):
        s = load([GOOD, {**GOOD, "name": "river", "static": True, "domains": ["river.example.co.za"]}])
        c = sites.render_compose(s)
        self.assertIn("site-polaris:", c)
        self.assertNotIn("site-river", c)
        self.assertIn("river.example.co.za static:river", sites.render_routes(s))
        with self.assertRaises(SystemExit):
            load([{**GOOD, "static": "yes"}])

    def test_empty(self):
        self.assertIn("services: {}", sites.render_compose([]))

    def test_rejects(self):
        for bad in ({"name": "Bad Name"}, {"repo": "http://evil"}, {"domains": []},
                    {"domains": ["x;rm -rf"]}, {"ref": "a b"}, {"memory": "lots"}):
            with self.assertRaises(SystemExit):
                load([{**GOOD, **bad}])
        with self.assertRaises(SystemExit):
            load([GOOD, {**GOOD, "name": "other"}])  # same domain twice

    def test_committed_files_current(self):
        self.assertEqual(sites.main(["--check"]), 0)


if __name__ == "__main__":
    unittest.main()
