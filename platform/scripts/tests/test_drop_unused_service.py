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

"""The older copy of Juvo's website is off the server (Ray 2026-12-27 "Remove what we don't use"), and Redis with it:
out of the compose files, and the containers go at the next deploy, but only when nothing uses them. The script runs against
a fake docker."""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

import yaml

PLATFORM = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = PLATFORM / "scripts/drop_unused_service.sh"
DEPLOY = (PLATFORM / "scripts/deploy_master_control_plane.sh").read_text()

DOCKER = r"""#!/bin/sh
echo "$*" >>"$T/calls"
case "$*" in
"compose --profile * config --format json") cat "$T/shape" ;;
"ps -aq --filter label=com.docker.compose.project=platform --filter label=com.docker.compose.service=$SVC") cat "$T/ids" ;;
"exec old1 redis-cli info clients") cat "$T/clients" ;;
"exec rokct-ingress nginx -T") cat "$T/doors" ;;
"stats --no-stream --format {{.NetIO}} "*) echo "12kB / 0B" ;;
"rm -f "*) [ ! -e "$T/rm-fails" ] ;;
*) exit 9 ;;
esac
"""


class OlderJuvoCopy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = pathlib.Path(tmp.name)
        (self.t / "docker").write_text(DOCKER)
        (self.t / "docker").chmod(0o755)
        self.put(shape=json.dumps({"name": "platform", "services": {"app": {}, "site-juvo-platforms": {}}}), ids="old1\n",
                 doors="set $site_up http://site-juvo-platforms:3000;\n")

    def put(self, **files):
        for name, text in files.items():
            (self.t / name).write_text(text)

    def drop(self, svc="juvo-shell"):
        r = subprocess.run(["bash", str(SCRIPT), svc], capture_output=True, text=True, check=False, timeout=60,
                           env={**os.environ, "PATH": f"{self.t}:{os.environ['PATH']}", "T": str(self.t), "SVC": svc})
        self.assertEqual(r.returncode, 0, r.stderr)  # never blocks a deploy
        removed = [c for c in (self.t / "calls").read_text().splitlines() if c.startswith("rm ")]
        return removed, r.stdout

    def test_it_goes_when_nothing_names_it(self):
        removed, said = self.drop()
        self.assertEqual(removed, ["rm -f old1"])  # no -v: volumes stay
        self.assertIn("its container is gone", said)

    def test_nothing_to_do_once_it_is_gone(self):
        self.put(ids="")
        self.assertEqual(self.drop(), ([], ""))

    def test_it_stays_when_in_use_or_unknown(self):
        listed = json.dumps({"name": "platform", "services": {"juvo-shell": {}}})
        for case in ({"doors": "proxy_pass http://juvo-shell:3000;\n"}, {"doors": ""}, {"shape": listed}, {"shape": "no"}):
            with self.subTest(case=case):
                self.setUp()
                self.put(**case)
                removed, said = self.drop()
                self.assertEqual(removed, [])
                self.assertIn("::warning", said)

    def test_redis_goes_only_when_nobody_is_connected(self):
        for clients, removed in (("# Clients\r\nconnected_clients:1\r\n", ["rm -f old1"]), ("connected_clients:2\r\n", []), ("", [])):
            with self.subTest(clients=clients):
                self.setUp()
                self.put(clients=clients)
                self.assertEqual(self.drop("redis")[0], removed)

    def test_a_failed_removal_is_said(self):
        self.put(**{"rm-fails": ""})
        self.assertNotIn("is gone", self.drop()[1])

    def test_the_files(self):
        hub = yaml.safe_load((PLATFORM / "docker-compose.yml").read_text())
        self.assertNotIn("juvo-shell", hub["services"])
        self.assertNotIn("redis", hub["services"])
        self.assertIn("control-redis-data", hub["volumes"])  # its volume stays
        self.assertNotIn("REDIS", str(hub).upper().replace("CONTROL-REDIS-DATA", ""))
        self.assertIn("site-juvo-platforms", yaml.safe_load((PLATFORM / "docker-compose.sites.yml").read_text())["services"])
        self.assertIn("platform.juvo.app http://site-juvo-platforms:3000", (PLATFORM / "sites/routes/routes.list").read_text())
        self.assertNotIn("juvo-shell", (PLATFORM / "sites/routes/routes.list").read_text())
        self.assertTrue((PLATFORM / "juvo-shell/Dockerfile").is_file())  # every website's image is built from it
        self.assertIn('"$here/juvo-shell"', (PLATFORM / "scripts/site_image.sh").read_text())

    def test_the_deploy_does_it_after_the_hub_is_up(self):
        step = DEPLOY.index("for svc in juvo-shell redis; do bash scripts/drop_unused_service.sh $svc || true; done &&")
        self.assertLess(DEPLOY.index("\n  docker compose up -d &&\n"), step)
        self.assertLess(step, DEPLOY.index("docker compose restart ingress &&"))


if __name__ == "__main__":
    unittest.main()
