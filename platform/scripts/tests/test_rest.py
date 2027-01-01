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
"""Moving the platform to a fresh server (agent queue item 1147): backup/rest.sh, its actions in pulsar_deploy_run.sh and the
workflow. A made-up server with a real Postgres is put to rest, its last copy is put back as on an empty one, and it is woken
again. Needs root and Docker, and a computer without a hub: elsewhere those tests are skipped.
    sudo python3 -W ignore platform/scripts/tests/test_rest.py"""
import datetime
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

import test_bring_back as back
from test_bring_back import PG, ROOT, VOLUMES, WRAPPER, sh

REST = ROOT / "platform/backup/rest.sh"
FLOW = (ROOT / ".github/workflows/move-server.yml").read_text(encoding="utf-8")
STEPS = (ROOT / "platform/backup/MOVE.md").read_text(encoding="utf-8")
KEYS, BOXES = "platform_control-exim4-config", "platform_control-exim4-mailboxes"
# writes down what it is asked; the machine that runs the tests is left alone
SYSTEMCTL = '#!/usr/bin/env bash\necho "$*" >>"$CALLS"\n'
# a mail server with two mails that wait, and one goes out each time somebody asks
EXIM = "#!/bin/sh\nn=$(cat /n 2>/dev/null || echo 3); n=$((n - 1)); [ $n -ge 1 ] || n=${LAST:-0}; echo $n >/n; echo $n\n"
TODAY = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
LABEL = "com.docker.compose.service=hub-mail"


class Rest(back.BringBack):
    """Inherits the lost server's databases and files; here it isn't lost but still runs."""
    test_all_of_it = None

    def lost_server(self):
        self.addCleanup(self.gone, back.clear)
        self.put("bin/systemctl", SYSTEMCTL, 0o755)
        self.env.update(ROKCT_RESTING=str(self.tmp / "etc/resting"), ROKCT_REST_LOG=str(self.tmp / "rest.log"), ROKCT_REST_SAYS="2", ROKCT_REST_GRACE="0",
                        ROKCT_BRING_BACK_MAIL=str(self.tmp / "host/exim4"), CALLS=str(self.tmp / "calls"))
        for v in (KEYS, BOXES):
            sh("docker", "volume", "create", v)
        sh("docker", "run", "--rm", "-v", KEYS + ":/k", "-v", BOXES + ":/b", "alpine:3.20", "sh", "-c",
           "mkdir -p /k/dkim/x.test; echo private >/k/dkim/x.test/mail.private; chown 0:101 /k/dkim/x.test/mail.private; chmod 640 /k/dkim/x.test/mail.private;"
           "echo 'the smtp password' >/k/passwd; echo 'a letter' >/b/info; chown 1001:8 /b/info; chmod 660 /b/info", check=True)
        self.backup, backup = lambda: None, self.backup  # the last copy is made by rest itself
        keep, back.clear = back.clear, lambda: None
        super().lost_server()
        self.backup, back.clear = backup, keep
        self.put("exim", EXIM, 0o755)
        for name, more in (("platform-hub-mail-1", ("--label", LABEL, "-v", f"{self.tmp}/exim:/usr/sbin/exim:ro", "-v", KEYS + ":/etc/exim4", "-v", BOXES + ":/var/mail")),
                           ("rokct-ingress", ()), ("site-x", ())):
            sh("docker", "run", "-d", "--restart", "unless-stopped", "--name", name, *more, "alpine:3.20", "sleep", "900", check=True)

    @staticmethod
    def gone(clear):
        clear()  # first the containers that hold them
        sh("docker", "rm", "-f", "rokct-ingress", "site-x")
        sh("docker", "volume", "rm", "-f", KEYS, BOXES)

    def rest(self, mode, **env):
        done = sh("bash", str(REST), mode, env=dict(self.env, ROKCT_BACKUP_ENV=str(self.tmp / "backup.env"), **env))
        for secret in ("a long pass phrase", '"made"', "p_platform_x", "content_key", "site-x"):
            self.assertNotIn(secret, done.stdout + done.stderr)  # the log is public
        return done

    def up(self):
        return sorted(sh("docker", "ps", "--format", "{{.Names}}").stdout.split())

    def test_rest_copy_back_and_wake(self):
        before = self.up()
        self.assertEqual(before, ["platform-app-1", "platform-db-1", "platform-hub-mail-1", "rokct-ingress", "rokct-sticks-engine", "site-x"])
        look = self.rest("look")
        self.assertEqual(look.returncode, 0, look.stderr)
        self.assertIn("this server rests: no\nprograms that run, besides the database: 5\nmails that wait to go out: 2\n", look.stdout)
        self.assertTrue(look.stdout.endswith("it could rest and make its last copy: yes\n"), look.stdout)
        self.assertIn("doesn't rest; nothing changed", self.rest("wake").stderr)
        # never without a copy that leaves the server
        self.put("backup.env", "BACKUP_PASSPHRASE=\nMONOREPO_PAT=x\n")
        self.assertIn("nothing changed", self.rest("rest").stderr)
        self.assertIn("make its last copy: no", self.rest("look").stdout)
        self.assertEqual(self.up(), before)
        self.put("backup.env", "BACKUP_PASSPHRASE=a long pass phrase\nMONOREPO_PAT=x\n")

        # somebody writes until the very end, and GitHub doesn't answer at first
        sh("docker", "exec", "platform-db-1", "psql", "-U", "postgres", "-d", "p_platform_x", "-c",
           'INSERT INTO "tabPulsar Document" VALUES (\'bakery\', \'the last one\'); CREATE TABLE a1 AS SELECT 1 n; CREATE TABLE a2 AS SELECT 1 n', check=True)
        curl = (self.tmp / "bin/curl").read_text()
        self.put("bin/curl", "#!/bin/sh\nprintf 401\n", 0o755)
        done = self.rest("rest")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Where it stopped: the copy was ready, but GitHub doesn't accept the token. Run rest again, or wake", done.stderr)
        self.assertIn("mails that could not go out yet and stay on this server: 0\n", done.stdout)
        self.assertEqual(self.up(), ["platform-db-1"])
        self.put("bin/curl", curl, 0o755)
        done = self.rest("rest")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + (self.tmp / "rest.log").read_text())
        self.assertRegex(done.stdout, r"DONE\. This server rests, and its last copy \(\d{4}-\d\d-\d\d\) is at GitHub, locked, and was opened again")
        self.assertIn("this server rests: yes", self.rest("look").stdout)
        self.assertEqual(self.up(), ["platform-db-1"])
        calls = (self.tmp / "calls").read_text()
        self.assertIn("disable --now rokct-backup.timer rokct-backup-restore-test.timer rokct-backup-look.timer", calls)
        self.assertNotIn("enable --now", calls.replace("disable", ""))

        # the same copy on an empty server: another computer, so the old one's volumes step aside
        stays = {}
        for v in (*VOLUMES, BOXES):
            stays[v] = v + "-old"
            sh("docker", "run", "--rm", "-v", v + ":/a", "-v", v + "-old:/b", "alpine:3.20", "cp", "-a", "/a/.", "/b/", check=True)
            self.addCleanup(lambda v=v: sh("docker", "volume", "rm", "-f", v + "-old"))
        ids = sh("docker", "ps", "-aq", "--filter", "name=^platform-", "--filter", "name=^rokct-sticks-engine$").stdout.split()
        sh("docker", "rm", "-f", *ids)
        sh("docker", "volume", "rm", *VOLUMES, BOXES, KEYS, check=True)
        done = self.bring("put-back")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("the mailboxes are back, and the mail server's signing keys", done.stdout)
        self.assertEqual(self.sql("p_platform_x", 'SELECT count(*) FROM "tabPulsar Document"'), "501")
        key = self.tmp / "host/exim4/dkim/x.test/mail.private"
        self.assertEqual((key.read_text(), key.stat().st_gid, key.stat().st_mode & 0o777), ("private\n", 101, 0o640))
        self.assertEqual((self.tmp / "host/exim4").stat().st_mode & 0o077, 0)
        self.assertFalse((self.tmp / "host/exim4/passwd").exists())  # settings come from production.env
        self.assertEqual(sh("docker", "run", "--rm", "-v", BOXES + ":/b", "alpine:3.20", "sh", "-c", "cat /b/info; stat -c '%u %g %a' /b/info").stdout,
                         "a letter\n1001 8 660\n")

    def test_wake_starts_all_that_ran_and_only_that(self):
        sh("docker", "stop", "-t", "0", "site-x")  # it was off before
        before = self.up()
        self.put("bin/curl", "#!/bin/sh\nprintf 401\n", 0o755)
        self.assertNotEqual(self.rest("rest", LAST="4").returncode, 0)
        self.assertNotEqual(self.rest("rest").returncode, 0)  # a second try must not forget what the first one stopped
        done = self.rest("wake")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.up(), before)
        self.assertIn("enable --now rokct-backup.timer", (self.tmp / "calls").read_text())
        self.assertFalse((self.tmp / "etc/resting").exists())
        self.assertIn("this server rests: no", self.rest("look").stdout)

    def test_never_beside_an_update(self):
        before = self.up()
        held = subprocess.Popen(["flock", str(self.tmp / "deploy.lock"), "sleep", "30"])
        self.addCleanup(held.wait)
        self.addCleanup(held.terminate)
        self.assertIn("still running; nothing changed", self.rest("rest", ROKCT_REST_WAITS="1").stderr)
        self.assertEqual(self.up(), before)


class TheActions(unittest.TestCase):
    """The wrapper itself, in a copy whose places are in a folder of ours."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = pathlib.Path(tmp.name)
        (self.d / "rokct").mkdir()
        text = WRAPPER.replace("/etc/rokct/", f"{self.d}/rokct/").replace("/usr/local/lib/rokct-backup/rest.sh", f"{self.d}/rest.sh")
        text = text.replace("/etc/os-release", f"{self.d}/os-release").replace("export PATH=", f"export PATH={self.d}/bin:")
        (self.d / "bin").mkdir()
        for name, body in (("id", "echo 0"), ("docker", "exit 0")):
            (self.d / "bin" / name).write_text(f"#!/bin/bash\n{body}\n")
            (self.d / "bin" / name).chmod(0o755)
        (self.d / "wrapper.sh").write_text(text)
        (self.d / "rest.sh").write_text("echo did $*\n")

    def act(self, *args, **env):
        done = sh("bash", str(self.d / "wrapper.sh"), *args, env={"PATH": "/usr/bin:/bin", **env})
        return done.stdout + done.stderr

    def test_only_with_their_words(self):
        for words in ("", "rest", "rest 2020-01-01", f"rest {TODAY} x", f"wake {TODAY}"):
            self.assertIn("nothing done", self.act("server-rest", words))
        self.assertEqual(self.act("server-rest", f"rest {TODAY}"), "did rest\n")
        self.assertIn("nothing done", self.act("server-wake", f"wake {TODAY}"))
        self.assertEqual(self.act("server-wake", f"wake {TODAY}, the new server is off"), "did wake\n")
        self.assertEqual(self.act("rest-look"), "did look\n")

    def test_the_new_server_isn_t_stopped_by_a_slip(self):
        (self.d / "rokct/bring-back").write_text("phase=done\n")
        self.assertIn("it is the new one", self.act("server-rest", f"rest {TODAY}"))
        self.assertEqual(self.act("server-rest", f"rest {TODAY}, this is the new server"), "did rest\n")

    def test_no_update_touches_a_server_that_rests(self):
        (self.d / "rokct/resting").write_text("phase=resting\n")
        for action in ("control-plane", "sites-up", "site-up", "mail-start", "merge-hub-env", "bring-back"):
            self.assertIn("this server rests because it is being moved", self.act(action, ROKCT_TURN="held"))
        # every action that takes a turn goes through the same gate, so one that is added later does too
        gate = '[ "${ROKCT_TURN:-}" != held ] || [ "$action" = backup-setup ] || not_on_a_resting_server\n'
        self.assertLess(WRAPPER.index(gate), WRAPPER.index("\ncontrol-plane)\n"))

    def test_a_new_server_needs_a_system_that_lasts(self):
        year = datetime.date.today().year
        old = f"{(year - 2) % 100 | 1}.04"  # never one of the five years
        for release, refused in ((old, True), ("24.04", year >= 2029 or (year, datetime.date.today().month) > (2028, 6))):
            (self.d / "os-release").write_text(f'NAME="Ubuntu"\nVERSION_ID="{release}"\nID=ubuntu\nID_LIKE=debian\n')
            self.assertEqual("have it reinstalled with Ubuntu 24.04; nothing changed" in self.act("is-new"), refused, release)


class TheWay(unittest.TestCase):
    def test_only_by_hand_and_on_main(self):
        flow = yaml.safe_load(FLOW)
        self.assertEqual(list(flow[True]), ["workflow_dispatch"])
        self.assertEqual(flow[True]["workflow_dispatch"]["inputs"]["action"]["default"], "look")
        self.assertIn("github.ref == 'refs/heads/main'", flow["jobs"]["move"]["if"])
        self.assertEqual(re.findall(r"RUN ([a-z-]+)", FLOW), ["server-check", "rest-look", "server-rest", "server-wake"])

    def test_the_steps_name_buttons_that_are_there(self):
        names = {yaml.safe_load(p.read_text(encoding="utf-8"))["name"] for p in (ROOT / ".github/workflows").glob("*.yml")}
        asked = set(re.findall(r'\*\*Actions, "([^"]+)"\*\*', STEPS))
        self.assertIn("Move the server", asked)
        self.assertLessEqual(asked, names)
        self.assertIn("wake 2027-01-31, the new server is off", STEPS)

    def test_the_names_are_the_compose_files_own(self):
        hub = yaml.safe_load((ROOT / "platform/docker-compose.yml").read_text())["services"]["hub-mail"]["volumes"]
        lib = (ROOT / "platform/backup/lib.sh").read_text()
        self.assertIn(f"MAIL_KEYS_VOLUME={KEYS} MAIL_BOXES_VOLUME={BOXES}\n", lib)
        self.assertIn("control-exim4-config:/etc/exim4", hub)
        self.assertIn("control-exim4-mailboxes:/var/mail", hub)
        # where bring_back.sh leaves the keys is where the update looks for them
        self.assertIn("-v /etc/exim4:/host-exim4:ro", (ROOT / "platform/scripts/deploy_master_control_plane.sh").read_text())
        self.assertIn("ROKCT_BRING_BACK_MAIL:-/etc/exim4}", (ROOT / "platform/backup/bring_back.sh").read_text())


if __name__ == "__main__":
    unittest.main()
