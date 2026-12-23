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
"""The map and weather services' keys (agent queue item 583) reach the hub and every tenant docker from production.env,
where Pulsar reads them; an empty one switches that service off."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]


class MapServicesEnv(unittest.TestCase):
    def test_hub_and_tenant_compose_pass_them(self):
        hub = (ROOT / "platform/docker-compose.yml").read_text()
        tenant = (ROOT / "platform/docker-compose.tenant.yml").read_text()
        for k in ("ROUTING_KEY", "OPEN_WEATHER_API_KEY"):
            self.assertIn(f"      {k}: ${{{k}:-}}\n", hub)
        self.assertIn("GOOGLE_PLACES_KEY: ${GOOGLE_PLACES_KEY:-${GOOGLE_MAPS_API_KEY:-}}", hub)
        for k in ("ROUTING_KEY", "GOOGLE_PLACES_KEY", "OPEN_WEATHER_API_KEY"):
            self.assertIn(f"- {k}=${{{k}:-}}", tenant)

    def test_deploy_copies_them_from_production_env(self):
        build = (ROOT / ".github/workflows/build.yml").read_text()
        hub_keys = re.search(r"HUB_ENV_KEYS='([^']+)'", build).group(1)
        allowed = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text()
        allowed = re.search(r"allowed = re.compile\(r'([^']+)'\)", allowed).group(1)
        for k in ("ROUTING_KEY", "GOOGLE_PLACES_KEY", "GOOGLE_MAPS_API_KEY", "OPEN_WEATHER_API_KEY"):
            self.assertRegex(k + "=x", hub_keys)
            self.assertRegex(k, allowed)


if __name__ == "__main__":
    unittest.main()
