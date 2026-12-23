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


"""The hub admin's password follows Occultation at each deploy (Ray 2026-12-23): platform/.env takes it whole, an empty
one keeps the last, and scripts/admin_password.sh has the hub look (core pulsar.configured_password) without ever
showing it. Made-up passwords, a stand-in docker, and docker compose itself where it is installed."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import signin_smoke  # noqa: E402

SCRIPT = SCRIPTS / "admin_password.sh"
DEPLOY = (SCRIPTS / "deploy_master_control_plane.sh").read_text()
WRAPPER = (SCRIPTS / "pulsar_deploy_run.sh").read_text()
MERGE = re.search(r"^merge-hub-env\)\n.*?<<'PYEOF'\n(.*?)^PYEOF$", WRAPPER, re.S | re.M).group(1)
HARD = ["plain", "p=w", "two words", "a$b", "${HOME}", "$$", "a #b", "it's", 'say "hi"', "back\\slash", "ends\\", "\\n\\$x`id`",
        "é漢", "'\"$\\#"]
COMPOSE = shutil.which("docker") and subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = self.tmp / ".env"
        self.merge_py, n = re.subn(r'^p = ".*"$', "p = %r" % str(self.env), MERGE, flags=re.M)
        self.assertEqual(n, 1)

    def merge(self, *lines):
        r = subprocess.run([sys.executable, "-c", self.merge_py], input="\n".join(lines) + "\n", text=True, capture_output=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        return [line for line in self.env.read_text().splitlines() if line.startswith("ADMIN_PASSWORD=")]

    def test_an_empty_or_missing_one_keeps_the_last(self):
        kept = self.merge("ADMIN_PASSWORD=made-up", "ADMIN_EMAIL=a@x")
        self.assertEqual(kept, ['ADMIN_PASSWORD="made-up"'])
        for line in ("ADMIN_PASSWORD=", "ADMIN_PASSWORD=   ", 'ADMIN_PASSWORD=""', "ADMIN_PASSWORD=''", "TENANT_DOMAIN=x.example"):
            self.assertEqual(self.merge(line, "ADMIN_EMAIL=b@x"), kept, line)
        self.assertIn("ADMIN_EMAIL=b@x", self.env.read_text())
        self.assertEqual(self.merge("ADMIN_PASSWORD=other"), ['ADMIN_PASSWORD="other"'])

    @unittest.skipUnless(COMPOSE, "docker compose is not installed")
    def test_the_hub_gets_the_very_password_the_sign_in_check_types(self):
        (self.tmp / "docker-compose.yml").write_text(
            "services:\n  app:\n    image: x\n    environment:\n      P: ${ADMIN_PASSWORD:?set ADMIN_PASSWORD}\n      E: ${ADMIN_EMAIL}\n")
        production = self.tmp / "production.env"
        for password in HARD:
            for line in ("ADMIN_PASSWORD=" + password, 'ADMIN_PASSWORD="%s"' % password):
                production.write_text(line + "\n")
                typed = signin_smoke.read_env(str(production))["ADMIN_PASSWORD"]
                self.assertEqual(typed, password)
                self.merge(line, "ADMIN_EMAIL=a@x")
                r = subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=self.tmp, capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stderr), (0, ""), line)
                got = json.loads(r.stdout)["services"]["app"]["environment"]
                self.assertEqual(got["P"].replace("$$", "$"), password, line)  # config writes a $ as $$
                self.assertEqual(got["E"], "a@x")

    def test_an_empty_one_is_no_broken_sign_in(self):
        f = self.tmp / "production.env"
        f.write_text("ADMIN_EMAIL=a@x\nPLATFORM_DOMAIN=hub.example\nADMIN_PASSWORD=\n")
        self.assertEqual(signin_smoke.main(["--env-file", str(f)]), 0)
        f.write_text("PLATFORM_DOMAIN=hub.example\nADMIN_PASSWORD=x\n")
        self.assertEqual(signin_smoke.main(["--env-file", str(f)]), 1)


FAKE_DOCKER = """#!/bin/sh
printf '%s\\n' "$@" >"$FAKE/args"
echo "a warning with made-up-secret in it" >&2
echo "a line from the hub's own start"
[ -z "${SAYS:-}" ] || echo "$SAYS"
[ -z "${HANGS:-}" ] || exec sleep 30
exit "${CODE:-0}"
"""


class Step(unittest.TestCase):
    def run_step(self, **env):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "docker").write_text(FAKE_DOCKER)
        (tmp / "docker").chmod(0o755)
        r = subprocess.run(["bash", str(SCRIPT)], text=True, capture_output=True, stdin=subprocess.DEVNULL,
                           env={"PATH": "%s:%s" % (tmp, os.environ["PATH"]), "FAKE": str(tmp), "ADMIN_PASSWORD": "made-up-secret", **env})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertNotIn("made-up-secret", r.stdout)
        self.assertNotIn("own start", r.stdout)
        self.assertEqual(len(r.stdout.splitlines()), 1)
        self.args = (tmp / "args").read_text()
        self.assertNotIn("made-up-secret", self.args)
        return r.stdout

    def test_it_says_what_happened(self):
        self.assertIn("left alone", self.run_step(SAYS="kept"))
        self.assertIn("python -m pulsar.configured_password", self.args)
        changed = self.run_step(SAYS="changed")
        self.assertIn("now set on the hub", changed)
        self.assertNotIn("::warning", changed)
        self.assertRegex(self.run_step(SAYS="changed-app-not-told"), "^::warning.*12 hours")
        self.assertRegex(self.run_step(SAYS="empty"), "^::warning.*stays")

    def test_a_hub_that_can_t_look_never_stops_the_deploy(self):
        for env in ({"SAYS": "failed: OperationalError", "CODE": "1"}, {"CODE": "1"}, {"HANGS": "1", "ADMIN_PASSWORD_LIMIT": "1"}):
            self.assertRegex(self.run_step(**env), "^::warning.*stays as it was")

    def test_the_deploy_runs_it_once_the_old_hub_is_gone_and_never_on_a_new_server(self):
        step = DEPLOY.index('if [ -n "$old" ]; then (bash scripts/admin_password.sh || true); fi &&')
        self.assertLess(DEPLOY.index('docker rm "$old"'), step)
        self.assertLess(DEPLOY.index("\n  docker compose up -d &&\n"), step)
        self.assertEqual(DEPLOY.count("admin_password.sh"), 2)  # the step and its comment


if __name__ == "__main__":
    unittest.main()
