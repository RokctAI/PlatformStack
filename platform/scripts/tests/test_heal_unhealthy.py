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
"""Containers come back by themselves (Ray 2026-12-19 "auto restart"): every long-running Master VPS container has a
restart policy and a health check, and rokct-heal restarts the ones Docker marks unhealthy (a hung container), with a
grace period after start and a cap on restarts. The heal script is run against a fake docker CLI."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
PLATFORM = ROOT / "platform"
HEAL = PLATFORM / "scripts/heal_unhealthy.sh"
DEPLOY = (PLATFORM / "scripts/deploy_master_control_plane.sh").read_text()
ENTRYPOINT = (PLATFORM / "pulsar/ingress/entrypoint.sh").read_text()

# Services whose image already carries a HEALTHCHECK (platform/pulsar/Dockerfile).
IMAGE_HEALTH = {"app", "sticks-engine"}
# Left without a health check on purpose: hub-cert is a renew loop that serves nothing; redis holds no Pulsar data;
# adding one to hub-mail recreates it, which takes mail down and needs Ray's yes (queued in the agent repo).
NO_HEALTH = {"redis", "hub-cert", "hub-mail"}


def services(name):
    data = yaml.safe_load((PLATFORM / name).read_text())
    return {k: v for k, v in (data.get("services") or {}).items() if "old-db" not in (v.get("profiles") or [])}


class EveryContainerComesBack(unittest.TestCase):
    def test_restart_policy_and_health_check(self):
        for f in ("docker-compose.yml", "docker-compose.sticks-engine.yml", "docker-compose.sites.yml"):
            for name, svc in services(f).items():
                with self.subTest(service=name):
                    self.assertEqual(svc.get("restart"), "unless-stopped")
                    if name in IMAGE_HEALTH or name in NO_HEALTH:
                        continue
                    hc = svc.get("healthcheck") or {}
                    self.assertTrue(hc.get("test"), f"{name} has no health check")
                    self.assertFalse(hc.get("disable"))

    def test_front_door_checks_its_own_loopback_answer(self):
        hc = services("docker-compose.yml")["ingress"]["healthcheck"]
        self.assertIn("http://127.0.0.1:8099/healthz", hc["test"])
        self.assertIn("listen 127.0.0.1:8099;", ENTRYPOINT)
        self.assertIn('location = /healthz { return 200 "ok\\n"; }', ENTRYPOINT)
        # Written before the reload loop and the final exec, so every start (and the test render) has it.
        self.assertLess(ENTRYPOINT.index("02-health.conf"), ENTRYPOINT.index("exec nginx -g"))

    def test_sites_checks_are_generated(self):
        for name, svc in services("docker-compose.sites.yml").items():
            with self.subTest(site=name):
                self.assertIn("favicon.ico", " ".join(svc["healthcheck"]["test"]))

    def test_deploy_installs_the_healer(self):
        self.assertIn("install -m 0755 scripts/heal_unhealthy.sh /usr/local/sbin/rokct-heal &&", DEPLOY)
        self.assertIn("'* * * * * root /usr/local/sbin/rokct-heal' >/etc/cron.d/rokct-heal &&", DEPLOY)


FAKE_DOCKER = r"""#!/bin/sh
# fake docker: containers come from $FAKE/containers, one line each: id|name|policy|started|label|health
db="$FAKE/containers"
case "$1" in
  ps) awk -F'|' '$6 == "unhealthy" {print $1}' "$db" ;;
  inspect) id=$(eval echo \${$#}); awk -F'|' -v id="$id" '$1 == id {printf "/%s|%s|%s|%s\n", $2, $3, $4, $5}' "$db" ;;
  restart) id=$(eval echo \${$#}); echo "$id" >>"$FAKE/restarted" ;;
esac
"""


class Healer(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        (self.dir / "bin").mkdir()
        docker = self.dir / "bin/docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_heal(self, rows, **env):
        (self.dir / "containers").write_text("".join("|".join(r) + "\n" for r in rows))
        e = {"PATH": f"{self.dir}/bin:{os.environ['PATH']}", "FAKE": str(self.dir),
             "ROKCT_HEAL_STATE": str(self.dir / "state"), "ROKCT_HEAL_LOG": str(self.dir / "heal.log"), **env}
        subprocess.run(["sh", str(HEAL)], env=e, check=True)
        restarted = self.dir / "restarted"
        return restarted.read_text().split() if restarted.exists() else []

    def log(self):
        return (self.dir / "heal.log").read_text()

    @staticmethod
    def started(seconds_ago):
        return time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z", time.gmtime(time.time() - seconds_ago))

    def test_restarts_a_hung_front_door(self):
        old = self.started(3600)
        rows = [("a1", "rokct-ingress", "unless-stopped", old, "<no value>", "unhealthy"),
                ("b2", "platform-db-1", "unless-stopped", old, "<no value>", "healthy")]
        self.assertEqual(self.run_heal(rows), ["a1"])
        self.assertIn("rokct-ingress was unhealthy: restarted", self.log())

    def test_leaves_alone_new_opted_out_and_unmanaged(self):
        rows = [("n1", "platform-app-2", "unless-stopped", self.started(60), "<no value>", "unhealthy"),
                ("o1", "keep-me", "unless-stopped", self.started(3600), "off", "unhealthy"),
                ("m1", "one-off", "no", self.started(3600), "<no value>", "unhealthy")]
        self.assertEqual(self.run_heal(rows), [])

    def test_stops_after_three_restarts_in_six_hours(self):
        row = [("a1", "rokct-ingress", "always", self.started(3600), "<no value>", "unhealthy")]
        for _ in range(3):
            self.run_heal(row)
        self.assertEqual(self.run_heal(row), ["a1", "a1", "a1"])
        self.assertIn("left alone: already restarted 3 times in 6h", self.log())
        # Restarts older than the window no longer count.
        (self.dir / "state/rokct-ingress").write_text("".join(f"{int(time.time()) - 30000}\n" for _ in range(3)))
        self.assertEqual(self.run_heal(row), ["a1"] * 4)
        self.assertEqual(len((self.dir / "state/rokct-ingress").read_text().split()), 1)


if __name__ == "__main__":
    unittest.main()
