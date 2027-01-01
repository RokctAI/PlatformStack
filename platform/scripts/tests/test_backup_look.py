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
"""Did the nightly backup work (platform/backup/look.sh, agent queue item 900): the real backup, its restore test and the
look at both, on the made-up server of test_backup_whole.py. How the hub's admin is told, by a real hub, is in
test_hub_check.py."""
import os
import re
import shutil
import signal
import subprocess
import time
import unittest

from test_backup_whole import BACKUP, DOCKER, ROOT, MadeUpServer

WRAPPER = ROOT / "platform/scripts/pulsar_deploy_run.sh"
HOUR, DAY = 3600, 86400
SYSTEMCTL = r"""#!/usr/bin/env bash
[ "$1" = is-active ] || { echo "systemctl $*" >>"$CHANGED"; exit 9; }
case "$2" in
rokct-backup.service) echo "${NIGHT_RUN:-inactive}" ;;
*.timer) echo "${CLOCK:-active}" ;;
esac
"""


class Look(MadeUpServer):
    def setUp(self):
        super().setUp()
        self.put("bin/systemctl", SYSTEMCTL, 0o755)
        self.put("backup.env", "BACKUP_PASSPHRASE=\nMONOREPO_PAT=x\n")
        self.put("state/watched-since", "%d\n" % (time.time() - 90 * DAY))
        self.env.update(CHANGED=str(self.tmp / "changed"), ROKCT_BACKUP_TELL_WAIT="0")

    def look(self, *args, code=None, **env):
        done = subprocess.run(["bash", str(BACKUP / "look.sh"), *args], env=dict(self.env, **env), capture_output=True, text=True)
        self.assertFalse((self.tmp / "changed").exists())
        if code is not None:
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout

    def ago(self, name, seconds):
        self.put("state/" + name, "%d\n" % (time.time() - seconds))

    def in_order(self):
        self.backup()
        self.assertEqual(self.run_script("restore_test.sh").returncode, 0)

    def test_a_good_night_and_a_good_test(self):
        self.in_order()
        said = self.look(code=0)
        self.assertEqual(said, "newest whole copy: 0 hours old\nlast nightly run ended well: yes\n"
                               "copies go to GitHub, locked: no, they stay on the server\n"
                               "a copy was opened again to test it: 0 days ago\nlast restore test ended well: yes\n"
                               "both start by themselves: yes\nneeds a look: nothing\n")
        self.put("backup.env", "BACKUP_PASSPHRASE=a long pass phrase\nMONOREPO_PAT=x\n")
        self.assertIn("copies go to GitHub, locked: yes\n", self.look(code=0))
        self.ago("backup-good", 25.5 * HOUR)
        self.ago("restore-good", 7.5 * DAY)
        self.assertIn("needs a look: nothing\n", self.look(code=0))

    def test_a_night_that_failed_is_named(self):
        self.in_order()
        self.ago("backup-good", 30 * HOUR)
        self.assertNotEqual(self.run_script("backup.sh", NO_ENGINE="1").returncode, 0)
        said = self.look(code=1)
        self.assertIn("last nightly run ended well: no\n", said)
        self.assertIn("needs a look: the newest whole copy is 30 hours old; the last nightly run did not end well\n", said)

    def test_a_run_that_breaks_before_it_starts_is_named_too(self):
        self.in_order()
        self.assertNotEqual(self.run_script("backup.sh", ROKCT_BACKUP_ENV=str(self.tmp / "gone")).returncode, 0)
        self.assertIn("needs a look: the last nightly run did not end well\n", self.look(code=1))

    def test_a_run_that_is_stopped_halfway_never_counts_as_good(self):
        self.in_order()
        self.ago("backup-good", 30 * HOUR)
        slow = DOCKER.replace('*pg_dump*) echo', '*pg_dump*) touch "$VOLUMES/../dumping"; sleep 30; echo')
        self.assertNotEqual(slow, DOCKER)
        self.put("bin/docker", slow, 0o755)
        self.put("volumes/hubvol/new.txt", "changed")
        for sig in (signal.SIGTERM, signal.SIGKILL):
            (self.tmp / "dumping").unlink(missing_ok=True)
            p = subprocess.Popen(["bash", str(BACKUP / "backup.sh")], env=self.env, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            end = time.time() + 20
            while not (self.tmp / "dumping").exists() and time.time() < end:
                time.sleep(0.05)
            os.killpg(p.pid, sig)  # as systemd ends a run that takes longer than its time
            self.assertNotEqual(p.wait(20), 0)
            self.assertIn("the newest whole copy is 30 hours old", self.look(code=1))

    def test_a_night_with_nothing_new_is_a_good_night(self):
        self.put("bin/date", '#!/bin/sh\n[ "$*" != +%%u ] || { echo 3; exit; }\nexec %s "$@"\n' % shutil.which("date"), 0o755)  # never a Sunday
        self.in_order()
        self.ago("backup-good", 30 * HOUR)
        self.assertIn("nothing changed", self.backup())
        self.look(code=0)

    def test_a_restore_test_that_fails_is_named_and_so_is_one_that_no_longer_runs(self):
        self.put("volumes/enginevol/secrets/content_key", "")
        self.backup()
        self.ago("restore-good", 3 * DAY)
        self.assertNotEqual(self.run_script("restore_test.sh").returncode, 0)
        self.assertIn("needs a look: the last restore test did not end well\n", self.look(code=1))
        self.put("state/restore-last", "yes\n")
        self.ago("restore-good", 9 * DAY)
        self.assertIn("needs a look: no copy was opened again for 9 days\n", self.look(code=1))
        (self.tmp / "state/restore-good").unlink()
        self.assertIn("needs a look: no copy was ever opened again to test it\n", self.look(code=1))

    def test_a_backup_that_was_switched_off_and_a_copy_that_is_gone(self):
        self.in_order()
        self.assertIn("needs a look: the backup or its test no longer starts by itself\n", self.look(code=1, CLOCK="inactive"))
        shutil.rmtree(self.tmp / "nightly")
        self.assertIn("needs a look: the newest copy is gone from the server\n", self.look(code=1))
        self.put("backup.env", "BACKUP_PASSPHRASE=a long pass phrase\nMONOREPO_PAT=x\n")  # then it is kept elsewhere
        self.look(code=0)

    def test_a_long_night_has_its_time(self):
        self.in_order()
        self.ago("backup-good", 30 * HOUR)
        self.look(code=0, NIGHT_RUN="activating")
        self.ago("backup-good", 34 * HOUR)
        self.look(code=1, NIGHT_RUN="activating")

    def test_the_first_night_and_the_first_sunday_are_waited_for_and_no_longer(self):
        self.ago("watched-since", 20 * HOUR)
        said = self.look(code=0)
        self.assertIn("not known yet, the first night is still to come", said)
        self.assertIn("not known yet, that is each Sunday", said)
        self.ago("watched-since", 27 * HOUR)
        self.assertIn("needs a look: there is no whole copy\n", self.look(code=1))
        self.ago("watched-since", 9 * DAY)
        both = "needs a look: there is no whole copy; no copy was ever opened again to test it\n"
        self.assertIn(both, self.look(code=1))
        (self.tmp / "state/watched-since").unlink()
        self.assertIn(both, self.look(code=1))

    def test_a_spoilt_note_is_no_good_night(self):
        self.in_order()
        for text in ("", "soon\n", "-5\n", "$(touch x)\n"):
            self.put("state/backup-good", text)
            self.assertIn("there is no whole copy", self.look(code=1))

    # ---- telling the hub's admin
    def tell(self, code=0, **env):
        """What the hub was told: every message, one a line."""
        self.put("bin/docker", '#!/usr/bin/env bash\ncase "$1" in\nps) [ -n "${NO_HUB:-}" ] || echo platform-app-1 ;;\n'
                 'exec) [ -z "${HUB_AWAY:-}" ] || exit 1; cat >/dev/null; echo "$*" >>"$VOLUMES/../told" ;;\nesac\n', 0o755)
        said = self.look("tell", code=code, **env)
        told = self.tmp / "told"
        return said, told.read_text().splitlines() if told.exists() else []

    def test_nobody_is_told_of_a_good_night(self):
        self.in_order()
        self.assertEqual(self.tell()[1], [])

    def test_the_hub_s_admin_is_told_once_and_again_after_three_days(self):
        self.in_order()
        self.ago("backup-good", 30 * HOUR)
        said, told = self.tell()
        self.assertIn("told the hub's admin: yes", said)
        self.assertEqual(len(told), 1)
        self.assertTrue(told[0].startswith("exec -i -u pulsar platform-app-1 python - Something is wrong with the server's nightly "
                                           "backup: the newest whole copy is 30 hours old. "), told[0])
        self.ago("backup-good", 54 * HOUR)  # the next morning: the same thing, only older
        self.assertEqual(len(self.tell()[1]), 1)
        self.put("state/backup-last", "no\n")  # something new
        self.assertEqual(len(self.tell()[1]), 2)
        first, rest = (self.tmp / "state/look-told").read_text().split("\n", 1)
        self.put("state/look-told", "%d\n%s" % (int(first) - 3 * DAY, rest))
        self.assertEqual(len(self.tell()[1]), 3)
        self.put("bin/docker", DOCKER, 0o755)
        self.backup()  # mended, and wrong again later: told at once
        self.tell()
        self.ago("backup-good", 30 * HOUR)
        self.assertEqual(len(self.tell()[1]), 4)

    def test_a_hub_that_is_away_is_asked_again_and_never_counts_as_told(self):
        self.in_order()
        self.ago("backup-good", 30 * HOUR)
        for away in ({"HUB_AWAY": "1"}, {"NO_HUB": "1"}):
            self.assertEqual(self.tell(code=1, **away)[1], [])
        self.assertEqual(len(self.tell()[1]), 1)


class Action(unittest.TestCase):
    def test_the_hub_check_s_action_only_looks(self):
        text = WRAPPER.read_text(encoding="utf-8")
        block = text[text.index("\nbackup-check)\n") + 1:]
        block = block[:block.index("\n  ;;\n") + 5]
        for code, extra in ((0, ""), (1, ""), (2, "backup check: could not run\n")):
            script = ('die() { echo "$*"; exit 9; }\nBACKUP_LOOK=/bin/sh\nbash() { echo "look $*"; echo secret >&2; return %d; }\n'
                      "case backup-check in\n%s\nesac\n" % (code, block))
            done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (code, "look /bin/sh\n" + extra, ""))
            self.assertEqual(subprocess.run(["bash", "-c", script, "x", "tell"], capture_output=True).returncode, 9)
        self.assertRegex(text, r"(?m)^BACKUP_LOOK=/usr/local/lib/rokct-backup/look\.sh$")

    def test_each_deploy_and_the_hub_check_ask_it(self):
        flows = ROOT / ".github/workflows"
        self.assertIn('RUN backup-check || echo "::warning', (flows / "build.yml").read_text(encoding="utf-8-sig"))
        live = (flows / "hub-check.yml").read_text().split("\n  live:")[1]
        self.assertTrue(re.search(r"RUN backup-check \|\| rc=\$\?\n", live))


if __name__ == "__main__":
    unittest.main()
