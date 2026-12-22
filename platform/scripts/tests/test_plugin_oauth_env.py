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
"""Plugin OAuth apps (core #1930/#1931) reach the hub and every tenant docker from production.env, and an empty
value is fine (the provider is just not offered)."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
KEYS = [f"{p}_CLIENT_{s}" for p in ("GOOGLE_OAUTH", "MS_GRAPH", "QBO", "XERO") for s in ("ID", "SECRET")]


class PluginOAuthEnv(unittest.TestCase):
    def test_hub_and_tenant_compose_pass_them_with_defaults(self):
        hub = (ROOT / "platform/docker-compose.yml").read_text()
        tenant = (ROOT / "platform/docker-compose.tenant.yml").read_text()
        for k in KEYS:
            self.assertIn(f"{k}: ${{{k}:-}}", hub)
            self.assertIn(f"- {k}=${{{k}:-}}", tenant)
        self.assertIn("OAUTH_CALLBACK_BASE: ${OAUTH_CALLBACK_BASE:-https://platform.usesticks.com}", hub)
        self.assertIn("- OAUTH_CALLBACK_BASE=${OAUTH_CALLBACK_BASE:-https://platform.usesticks.com}", tenant)

    def test_the_apps_google_client_id_reaches_the_hub_and_every_tenant(self):
        """"Continue with Google" (queue item 540): the line the app build reads is the id the server checks for, and
        core reads it as GOOGLE_CLIENT_IDS (pulsar/google_sign_in.py)."""
        hub = (ROOT / "platform/docker-compose.yml").read_text()
        tenant = (ROOT / "platform/docker-compose.tenant.yml").read_text()
        self.assertIn("GOOGLE_CLIENT_IDS: ${GOOGLE_SERVER_CLIENT_ID:-}", hub)
        self.assertIn("- GOOGLE_CLIENT_IDS=${GOOGLE_CLIENT_IDS:-}", tenant)

    def test_deploy_copies_them_from_production_env(self):
        build = (ROOT / ".github/workflows/build.yml").read_text()
        hub_keys = re.search(r"HUB_ENV_KEYS='([^']+)'", build).group(1)
        allowed = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text()
        allowed = re.search(r"allowed = re.compile\(r'([^']+)'\)", allowed).group(1)
        for k in KEYS + ["OAUTH_CALLBACK_BASE", "GOOGLE_SERVER_CLIENT_ID"]:
            self.assertRegex(k + "=x", hub_keys)
            self.assertRegex(k, allowed)


if __name__ == "__main__":
    unittest.main()
