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
"""The sign-up check (pulsar_deploy_run.sh signup-diag) keeps working on the one site (queue item 251).

Today's single hub: the probe calls 127.0.0.1 as before and the capacity line signs in as the hub's admin. Business
mode: the probe names the platform address (the only place the sign-up token counts), and the capacity line reads
the hub's rows inside Sticks Platforms, because the configured admin password no longer signs in. The probe's Python
runs here against stand-ins for the pulsar package and the network."""
import contextlib
import io
import json
import os
import pathlib
import sys
import types
import unittest
import urllib.request
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text()


def probe_source():
    block = SCRIPT[SCRIPT.index("\nsignup-diag)"):]
    start = block.index("<<'PY'")
    body = block[block.index("\n", start) + 1:]
    return body[:body.index("\nPY\n")]


class Reply:
    def __init__(self, status, payload):
        self.status, self._raw = status, json.dumps(payload).encode()

    def read(self):
        return self._raw


class FakePulsar:
    """Stand-ins for the hub container's pulsar package."""

    def __init__(self, business_mode):
        self.business_mode, self.used = business_mode, []
        self.rows = {"Docker Instance": [{"docker_type": "shared", "state": "Running", "hosting_tier": "basic",
                                          "heartbeat_status": "green"}],
                     "Hosting Server": [{"max_dockers": 2, "accepting_new_dockers": 1}]}

    def modules(self):
        fake = self
        pulsar = types.ModuleType("pulsar")
        tenancy = types.ModuleType("pulsar.tenancy")
        tenancy.enabled = lambda: fake.business_mode

        @contextlib.contextmanager
        def use(key):
            fake.used.append(key)
            yield key
        tenancy.use = use
        hosts = types.ModuleType("pulsar.tenant_hosts")
        hosts.PLATFORM_LABEL = "platform"
        hosts.base_domain = lambda env=None: "usesticks.com"
        workspaces = types.ModuleType("pulsar.platform_workspaces")
        workspaces.home = lambda: "sticks-platforms"
        dbm = types.ModuleType("pulsar.db")
        dbm.connect = lambda url: types.SimpleNamespace(url=url, close=lambda: None)
        store = types.ModuleType("pulsar.sql_store")

        class SqlStore:
            def __init__(self, database):
                pass

            def rows_of(self, doctype):
                assert fake.used, "rows read outside Sticks Platforms"
                return fake.rows[doctype]
        store.SqlStore = SqlStore
        ignition = types.ModuleType("pulsar.ignition")
        api = types.ModuleType("pulsar.ignition.pulsar_api")
        api.db_url = lambda root, env: "postgresql://hub"
        for name, mod in (("tenancy", tenancy), ("tenant_hosts", hosts), ("platform_workspaces", workspaces),
                          ("db", dbm), ("sql_store", store)):
            setattr(pulsar, name, mod)
        pulsar.ignition, ignition.pulsar_api = ignition, api
        return {"pulsar": pulsar, "pulsar.tenancy": tenancy, "pulsar.tenant_hosts": hosts,
                "pulsar.platform_workspaces": workspaces, "pulsar.db": dbm, "pulsar.sql_store": store,
                "pulsar.ignition": ignition, "pulsar.ignition.pulsar_api": api}


class SignupDiag(unittest.TestCase):
    def run_probe(self, business_mode):
        fake, calls = FakePulsar(business_mode), []

        def urlopen(req, timeout=None):
            calls.append(req)
            if req.full_url.endswith("/login"):
                return Reply(200, {"token": "t"})
            cmd = json.loads(req.data)["cmd"]
            if cmd == "control:fleet_board":
                return Reply(200, {"message": {"servers": [], "dockers": [{"docker_type": "shared", "state": "Running"}]}})
            return Reply(200, {"message": {"status": "pending"}})
        out = io.StringIO()
        env = {"IGNITION_SIGNUP_TOKEN": "k:s", "IGNITION_ADMIN_PASSWORD": "pw", "PULSAR_SITE": "platform.usesticks.com"}
        with mock.patch.dict(sys.modules, fake.modules()), mock.patch.dict(os.environ, env), \
                mock.patch.object(urllib.request, "urlopen", urlopen), contextlib.redirect_stdout(out):
            exec(compile(probe_source(), "signup-diag", "exec"), {"__name__": "__main__"})
        return out.getvalue(), calls, fake

    def test_today_s_single_hub_runs_as_before(self):
        out, calls, fake = self.run_probe(False)
        probes = [c for c in calls if not c.full_url.endswith("/login") and b"provision_new_tenant" in c.data]
        self.assertEqual(len(probes), 2)
        self.assertTrue(all(c.get_header("Host") is None for c in probes))
        self.assertTrue(any(c.full_url.endswith("/login") for c in calls))
        self.assertIn("capacity: login ok", out)
        self.assertIn("dockers ('shared', 'Running', None, '-') x1", out)
        self.assertEqual(fake.used, [])

    def test_business_mode_names_the_platform_address_and_reads_rows_inside_sticks_platforms(self):
        out, calls, fake = self.run_probe(True)
        self.assertEqual(len(calls), 2)  # the two probes; no admin sign-in
        for c in calls:
            self.assertEqual(c.get_header("Host"), "platform.usesticks.com")
            self.assertEqual(json.loads(c.data)["cmd"], "control:provision_new_tenant")
        self.assertEqual(fake.used, ["sticks-platforms"])
        self.assertIn("probe empty: HTTP 200", out)
        self.assertIn("capacity: read inside Sticks Platforms", out)
        self.assertIn("dockers ('shared', 'Running', 'basic', 'green') x1", out)
        self.assertIn("servers: [(2, 1)]", out)

    def test_never_prints_the_token(self):
        for mode in (False, True):
            out, _, _ = self.run_probe(mode)
            self.assertNotIn("k:s", out)


if __name__ == "__main__":
    unittest.main()
