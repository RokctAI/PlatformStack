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

"""The hub Postgres backup before every deploy (scripts/hub_db_backup.sh, Ray 2026-12-19).

The deploy checks always run. The backup runs against a real local Postgres behind a stand-in `docker`, when initdb
is installed and the test does not run as root (Postgres refuses root)."""
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "platform/scripts/hub_db_backup.sh"
DEPLOY = (ROOT / "platform/scripts/deploy_master_control_plane.sh").read_text()


class Deploy(unittest.TestCase):
    def test_backup_comes_before_every_change(self):
        step = DEPLOY.index("bash scripts/hub_db_backup.sh")
        self.assertLess(DEPLOY.index("docker compose up -d db"), step)
        for later in ("bash scripts/engine_db_move.sh", "bash scripts/rakazo_archive.sh", "bash scripts/engine_switch.sh",
                      "old=$(docker compose ps -q app)"):
            self.assertLess(step, DEPLOY.index(later), later)

    def test_deploy_prints_the_container_count(self):
        self.assertIn("Containers running before this deploy", DEPLOY)
        self.assertIn("Containers running now", DEPLOY)


FAKE_DOCKER = r"""#!/usr/bin/env bash
set -euo pipefail
[ "$1" = exec ] || { echo "fake docker: $1 not handled" >&2; exit 1; }
shift
[ "$1" = -i ] && shift
shift  # container
if [ "$1" = pg_restore ] && [ -n "${BREAK_READBACK:-}" ]; then exit 1; fi
PGHOST="$FAKE/sock" PGPORT="$DB_PORT" exec "$@"
"""


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("initdb") or pathlib.Path("/usr/lib/postgresql").exists(), "no local Postgres")
@unittest.skipIf(os.geteuid() == 0, "Postgres does not run as root")
class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        fake = self.tmp / "fake"
        (fake / "sock").mkdir(parents=True)
        bindirs = sorted(pathlib.Path("/usr/lib/postgresql").glob("*/bin"))
        self.bin = str(bindirs[-1]) if bindirs else str(pathlib.Path(shutil.which("initdb")).parent)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "docker").write_text(FAKE_DOCKER)
        (bindir / "docker").chmod(0o755)
        self.port = _free_port()
        subprocess.run([f"{self.bin}/initdb", "--no-sync", "-U", "postgres", "-A", "trust", "-D", str(self.tmp / "pg")],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([f"{self.bin}/pg_ctl", "-s", "-w", "-D", str(self.tmp / "pg"), "-l", str(self.tmp / "pg.log"),
                        "-o", f"-p {self.port} -k {fake / 'sock'} -c listen_addresses=''", "start"], check=True)
        self.backups = self.tmp / "backups"
        self.env = dict(os.environ, PATH=f"{bindir}:{self.bin}:{os.environ['PATH']}", FAKE=str(fake),
                        DB_PORT=str(self.port), HUB_DB_BACKUPS=str(self.backups))
        for db in ("p_platform_hub", "sticks_shared"):
            subprocess.run(["psql", "-X", "-q", "-h", str(fake / "sock"), "-p", str(self.port), "-U", "postgres",
                            "-d", "postgres", "-c", f"CREATE DATABASE {db}"], check=True, env=self.env)

    def tearDown(self):
        subprocess.run([f"{self.bin}/pg_ctl", "-s", "-D", str(self.tmp / "pg"), "-m", "immediate", "stop"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_backup(self, **extra):
        return subprocess.run(["bash", str(SCRIPT)], env={**self.env, **extra}, capture_output=True, text=True)

    def test_every_database_is_backed_up_and_read_back(self):
        r = self.run_backup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("2 databases", r.stdout)
        (set_dir,) = list(self.backups.glob("hub-before-deploy-*"))
        dumps = sorted(p.name for p in set_dir.iterdir())
        self.assertEqual(dumps, ["p_platform_hub.pgdump", "sticks_shared.pgdump"])
        self.assertTrue(all((set_dir / d).stat().st_mode & 0o077 == 0 for d in dumps))

    def test_a_backup_that_does_not_read_back_stops_the_deploy(self):
        r = self.run_backup(BREAK_READBACK="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not read back", r.stderr)

    def test_keeps_the_newest_three_sets(self):
        for i in range(4):
            (self.backups / f"hub-before-deploy-2026010{i}T000000Z").mkdir(parents=True)
        self.assertEqual(self.run_backup().returncode, 0)
        sets = sorted(p.name for p in self.backups.glob("hub-before-deploy-*"))
        self.assertEqual(len(sets), 3)
        self.assertNotIn("hub-before-deploy-20260100T000000Z", sets)


if __name__ == "__main__":
    unittest.main()
