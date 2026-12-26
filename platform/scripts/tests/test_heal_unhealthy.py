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


# Containers of a Master VPS, by the names the heal script must tell apart during an update.
SITE_HOSTING = "platform-site-hosting-1"
SITE_HOSTING_OLD = "0123456789ab_platform-site-hosting-1"  # the old one, renamed while its new one comes
SITE_STICKS = "platform-site-sticks-1"
SITE_HOSTING_TWO = "platform-site-hosting-two-1"
APP = "platform-app-1"
DB = "platform-db-1"
ENGINE = "rokct-sticks-engine"
INGRESS = "rokct-ingress"
CUSTOMER = "acme-app"  # a customer's own container
DEPLOY_RUN = PLATFORM / "scripts/pulsar_deploy_run.sh"


def turn_of_text():
    """The turn_of() function of the deploy script, exactly as written there."""
    lines = DEPLOY_RUN.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("turn_of()"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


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
             "ROKCT_HEAL_STATE": str(self.dir / "state"), "ROKCT_HEAL_LOG": str(self.dir / "heal.log"),
             "ROKCT_TURNS": str(self.dir / "turns"), **env}
        subprocess.run(["sh", str(HEAL)], env=e, check=True)
        restarted = self.dir / "restarted"
        return restarted.read_text().split() if restarted.exists() else []

    def log(self):
        return (self.dir / "heal.log").read_text()

    @staticmethod
    def started(seconds_ago):
        return time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z", time.gmtime(time.time() - seconds_ago))

    def fresh(self):
        # Forget the restarts, the log and the turn between two cases of one test.
        shutil.rmtree(self.dir / "state", ignore_errors=True)
        shutil.rmtree(self.dir / "turns", ignore_errors=True)
        for f in ("restarted", "heal.log"):
            (self.dir / f).unlink(missing_ok=True)

    def turn(self, text):
        # The turn file the deploy writes: "who|start epoch|limit"; text is written as it is.
        (self.dir / "turns").mkdir(exist_ok=True)
        (self.dir / "turns/now").write_text(text)

    def fleet(self, names, seconds_ago=3600):
        return [(n, n, "unless-stopped", self.started(seconds_ago), "<no value>", "unhealthy") for n in names]

    def assertLeftAlone(self, name, who):
        self.assertIn(f"{name} unhealthy, left alone for now: {who} is at work", self.log())
        self.assertFalse((self.dir / "state" / name).exists(), f"{name} got restart history while left alone")

    def test_website_update_leaves_its_own_site_alone(self):
        rows = self.fleet([SITE_HOSTING, SITE_HOSTING_OLD, SITE_STICKS, SITE_HOSTING_TWO, APP, INGRESS])
        self.turn(f"the update of website hosting|{int(time.time())}|900\n")
        self.assertEqual(sorted(self.run_heal(rows)), sorted([SITE_STICKS, SITE_HOSTING_TWO, APP, INGRESS]))
        self.assertLeftAlone(SITE_HOSTING, "the update of website hosting")
        self.assertLeftAlone(SITE_HOSTING_OLD, "the update of website hosting")

    def test_all_websites_update_leaves_every_site_alone(self):
        rows = self.fleet([SITE_HOSTING, SITE_HOSTING_OLD, SITE_STICKS, SITE_HOSTING_TWO, APP, INGRESS])
        self.turn(f"the update of all websites|{int(time.time())}|2700\n")
        self.assertEqual(sorted(self.run_heal(rows)), sorted([APP, INGRESS]))
        for site in (SITE_HOSTING, SITE_HOSTING_OLD, SITE_STICKS, SITE_HOSTING_TWO):
            self.assertLeftAlone(site, "the update of all websites")

    def test_hub_update_leaves_hub_containers_alone_not_customers(self):
        rows = self.fleet([INGRESS, SITE_HOSTING, APP, DB, ENGINE, CUSTOMER])
        self.turn(f"the hub update|{int(time.time())}|3600\n")
        self.assertEqual(sorted(self.run_heal(rows)), sorted([INGRESS, SITE_HOSTING, CUSTOMER]))
        for hub in (APP, DB, ENGINE):
            self.assertLeftAlone(hub, "the hub update")

    def test_an_update_older_than_leave_holds_nothing(self):
        for who, names in (
            ("the update of website hosting", [SITE_HOSTING]),
            ("the hub update", [APP, DB, ENGINE]),
        ):
            with self.subTest(update=who):
                self.fresh()
                self.turn(f"{who}|{int(time.time()) - 960}|3600\n")
                self.assertEqual(sorted(self.run_heal(self.fleet(names))), sorted(names))

    def test_an_update_just_under_leave_still_holds(self):
        self.turn(f"the hub update|{int(time.time()) - 300}|3600\n")
        self.assertEqual(self.run_heal(self.fleet([APP])), [])

    def test_next_run_after_the_turn_ends_restarts_it(self):
        rows = self.fleet([APP])
        self.turn(f"the hub update|{int(time.time())}|3600\n")
        self.assertEqual(self.run_heal(rows), [])
        self.assertFalse((self.dir / "state" / APP).exists())
        (self.dir / "turns/now").unlink()
        self.assertEqual(self.run_heal(rows), [APP])
        self.assertIn(f"{APP} was unhealthy: restarted", self.log())
        self.assertTrue((self.dir / "state" / APP).exists())

    def test_odd_turn_files_and_turns_that_replace_no_container_restart_everything(self):
        now = int(time.time())
        rows = self.fleet([SITE_HOSTING, APP, INGRESS, DB])
        cases = {
            "empty file": "",
            "no start epoch": "the hub update|soon|3600\n",
            "empty start": "the hub update||3600\n",
            "start in the future": f"the hub update|{now + 600}|3600\n",
            "daily clean-up": f"the daily clean-up|{now}|900\n",
            "hub update's files": f"the hub update (its files)|{now}|300\n",
            "mail server start": f"the start of the mail server|{now}|300\n",
        }
        for case, text in cases.items():
            with self.subTest(case=case):
                self.fresh()
                self.turn(text)
                self.assertEqual(sorted(self.run_heal(rows)), sorted([SITE_HOSTING, APP, INGRESS, DB]))
                self.assertNotIn("left alone", self.log())

    def test_turn_names_still_match_what_the_deploy_gives(self):
        cases = (
            (["site-up", "hosting"], SITE_HOSTING),
            (["sites-up"], SITE_STICKS),
            (["control-plane"], APP),
        )
        for args, target in cases:
            with self.subTest(action=" ".join(args)):
                self.fresh()
                out = subprocess.run(["bash", "-c", turn_of_text() + 'turn_of "$@" || exit 3\n'
                                      'printf "%s|%s|%s\\n" "$who" "$(date +%s)" "$limit"\n', "turn_of", *args],
                                     check=True, capture_output=True, text=True).stdout
                self.turn(out)
                rows = self.fleet([target, INGRESS])
                self.assertEqual(self.run_heal(rows), [INGRESS])
                self.assertLeftAlone(target, out.split("|")[0])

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
