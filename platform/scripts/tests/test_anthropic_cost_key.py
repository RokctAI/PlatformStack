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
"""ANTHROPIC_COST_KEY (an Admin API key of our Anthropic organization) reaches the hub from production.env, and nothing else."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
KEY = "ANTHROPIC_COST_KEY"


class AnthropicCostKey(unittest.TestCase):
    def test_the_deploy_copies_it_into_the_hubs_settings(self):
        build = (ROOT / ".github/workflows/build.yml").read_text()
        self.assertRegex(KEY + "=x", re.search(r"HUB_ENV_KEYS='([^']+)'", build).group(1))
        run = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text()
        self.assertRegex(KEY, re.search(r"allowed = re.compile\(r'([^']+)'\)", run).group(1))
        self.assertEqual(build.count(KEY), 1)

    def test_only_the_hub_gets_it_and_empty_is_fine(self):
        for path in sorted((ROOT / "platform").rglob("*.yml")) + sorted((ROOT / "platform").rglob("*.template")):
            text = path.read_text()
            if path.name == "docker-compose.yml" and path.parent.name == "platform":
                self.assertIn("%s: ${%s:-}" % (KEY, KEY), text)
                self.assertEqual(len(re.findall(r"\$\{%s" % KEY, text)), 1)
            else:
                self.assertNotIn(KEY, text, path)


if __name__ == "__main__":
    unittest.main()
