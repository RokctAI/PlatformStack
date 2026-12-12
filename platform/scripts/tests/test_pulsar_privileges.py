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

# Tests for the Pulsar image privileges (platform/pulsar/Dockerfile, platform/pulsar/entrypoint.sh): the Pulsar
# processes run as the fixed pulsar user (uid/gid 999), and the entrypoint hands a root-owned volume to it once.
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PULSAR = Path(__file__).resolve().parent.parent.parent / "pulsar"

STUB_ID = "#!/bin/sh\necho 0\n"
STUB_SETPRIV = "#!/bin/sh\necho \"setpriv $*\" >> \"$FAKE_LOG\"\nexit 0\n"
STUB_CHOWN = "#!/bin/sh\necho \"chown $*\" >> \"$FAKE_LOG\"\nexit 0\n"


class PulsarDockerfileTest(unittest.TestCase):
    def setUp(self):
        self.dockerfile = (PULSAR / "Dockerfile").read_text()

    def test_pulsar_user_has_fixed_ids(self):
        line = next(l for l in self.dockerfile.splitlines() if "useradd" in l and " pulsar" in l)
        self.assertRegex(line, r"groupadd --system --gid 999 pulsar")
        self.assertRegex(line, r"useradd --system --uid 999 --gid 999 ")

    def test_container_starts_root_only_for_the_entrypoint_hand_off(self):
        # The only USER line is the root start in pulsar-base; the entrypoint drops to pulsar before any Pulsar code runs.
        user_lines = [l.strip() for l in self.dockerfile.splitlines() if re.match(r"^\s*USER\s", l)]
        self.assertEqual(user_lines, ["USER root"])
        self.assertIn('ENTRYPOINT ["pulsar-entrypoint"]', self.dockerfile)

    def test_runtime_targets_inherit_the_entrypoint(self):
        # Every Pulsar runtime target is built on pulsar-base (or the tenant base on it), so the drop applies to all.
        for target in ["pulsar-hub", "pulsar-tenant-base", "pulsar-drone"]:
            self.assertRegex(self.dockerfile, rf"FROM pulsar-base AS {target}\b")
        self.assertRegex(self.dockerfile, r"FROM pulsar-tenant-base AS pulsar-tenant\b")
        self.assertRegex(self.dockerfile, r"FROM pulsar-tenant-base AS pulsar-supacharge\b")
        self.assertRegex(self.dockerfile, r"FROM pulsar-tenant-base AS pulsar-tenant-composed\b")


class PulsarEntrypointPrivilegeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.bin = root / "bin"
        self.bin.mkdir()
        for name, body in [("id", STUB_ID), ("setpriv", STUB_SETPRIV), ("chown", STUB_CHOWN)]:
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.log = root / "calls.log"
        self.log.write_text("")
        self.volume = root / "srv-pulsar"
        (self.volume / "sites").mkdir(parents=True)
        self.owned_elsewhere = self.volume / "sites" / "apps.txt"
        self.owned_elsewhere.write_text("")

    def tearDown(self):
        self.tmp.cleanup()

    def run_as_root_entrypoint(self):
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "IGNITION_ROOT": str(self.volume),
            "FAKE_LOG": str(self.log),
        }
        return subprocess.run(["sh", str(PULSAR / "entrypoint.sh"), "serve"], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_root_start_hands_over_to_pulsar_with_setpriv(self):
        r = self.run_as_root_entrypoint()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.log.read_text()
        self.assertIn(f"setpriv --reuid=pulsar --regid=pulsar --init-groups {PULSAR / 'entrypoint.sh'} serve", calls)

    def test_root_start_changes_only_files_not_already_pulsar(self):
        if os.getuid() == 999:
            self.skipTest("test files already belong to uid 999")
        r = self.run_as_root_entrypoint()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        chown = [l for l in self.log.read_text().splitlines() if l.startswith("chown ")]
        self.assertEqual(len(chown), 1, chown)
        self.assertTrue(chown[0].startswith("chown -h 999:999 "), chown[0])
        self.assertIn(str(self.owned_elsewhere), chown[0])

    def test_drop_happens_before_any_pulsar_step(self):
        text = (PULSAR / "entrypoint.sh").read_text()
        self.assertLess(text.index("setpriv --reuid=pulsar"), text.index("wait_db()"))
        self.assertLess(text.index('if [ "$(id -u)" = 0 ]'), text.index("set -eu"))

    def test_entrypoint_parses(self):
        r = subprocess.run(["sh", "-n", str(PULSAR / "entrypoint.sh")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
