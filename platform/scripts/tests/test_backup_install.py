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
"""The deploy's backup step (platform/backup/install.sh) on a made-up server: with an empty BACKUP_PASSPHRASE it passes,
the daily backup and the weekly test run too, and the first backup with a password starts with the deploy that brings it."""
import os
import pathlib
import subprocess
import tempfile
import unittest

INSTALL = pathlib.Path(__file__).resolve().parents[3] / "platform/backup/install.sh"


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        for d in ("bin", "etc", "units", "lib", "state"):
            (self.tmp / d).mkdir()
        (self.tmp / "bin/systemctl").write_text('#!/bin/sh\necho "$@" >>"$CALLS"\n')
        (self.tmp / "bin/systemctl").chmod(0o755)
        text = INSTALL.read_text().replace('HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)', f'HERE="{INSTALL.parent}"')
        for real, here in (("/etc/rokct", "etc"), ("/etc/systemd/system", "units"), ("/usr/local/lib/rokct-backup", "lib")):
            self.assertIn(real, text)
            text = text.replace(real, str(self.tmp / here))
        (self.tmp / "install.sh").write_text(text)

    def deploy(self, password, token="t0ken"):
        (self.tmp / ".env").write_text(f"BACKUP_PASSPHRASE={password}\nMONOREPO_PAT={token}\n")
        calls = self.tmp / "calls"
        calls.write_text("")
        r = subprocess.run(["bash", str(self.tmp / "install.sh"), str(self.tmp / ".env")], capture_output=True, text=True,
                           env=dict(os.environ, PATH=f"{self.tmp}/bin:{os.environ['PATH']}", CALLS=str(calls),
                                    ROKCT_BACKUP_STATE=str(self.tmp / "state")))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("t0ken", r.stdout + r.stderr)
        return r.stdout, calls.read_text()

    def test_an_empty_password_keeps_the_backup_running_here(self):
        said, calls = self.deploy("")
        self.assertIn("nothing leaves it", said)
        self.assertIn("enable --now rokct-backup.timer rokct-backup-restore-test.timer", calls)
        self.assertRegex(calls, r"enable --now .* rokct-backup-look\.timer\n")
        self.assertIn("start --no-block rokct-backup.service", calls)
        self.assertEqual((self.tmp / "etc/backup.env").read_text(), "BACKUP_PASSPHRASE=\nMONOREPO_PAT=t0ken\n")
        self.assertEqual((self.tmp / "etc/backup.env").stat().st_mode & 0o077, 0)
        (self.tmp / "state/last-fingerprint-local").write_text("x")
        self.assertNotIn("start --no-block", self.deploy("")[1])

    def test_every_morning_it_looks_whether_the_night_worked(self):
        self.deploy("")
        self.assertIn(f"ExecStart={self.tmp}/lib/look.sh tell\n", (self.tmp / "units/rokct-backup-look.service").read_text())
        self.assertIn("OnCalendar=*-*-* 08:00:00 Africa/Johannesburg\n", (self.tmp / "units/rokct-backup-look.timer").read_text())
        self.assertTrue(os.access(self.tmp / "lib/look.sh", os.X_OK))
        # the first night is waited for once, not again after each deploy
        (self.tmp / "state/watched-since").write_text("1700000000\n")
        self.deploy("")
        self.assertEqual((self.tmp / "state/watched-since").read_text(), "1700000000\n")

    def test_the_first_locked_copy_starts_with_the_deploy_that_brings_the_password(self):
        (self.tmp / "state/last-fingerprint-local").write_text("x")
        said, calls = self.deploy("a long one")
        self.assertIn("start --no-block rokct-backup.service", calls)
        self.assertNotIn("a long one", said)


if __name__ == "__main__":
    unittest.main()
