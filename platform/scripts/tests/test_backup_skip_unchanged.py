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

"""The nightly backup skips a night with no changes (Ray 2026-12-18: "why not backup if there are new changes?").

backup.sh compares what it would back up with the last copy it pushed: fingerprint_db and fingerprint_volume in
platform/backup/lib.sh. The order checks always run. The fingerprints run against a real local Postgres and a temp
folder behind a stand-in `docker`, when initdb is installed and the test does not run as root (Postgres refuses root).
"""
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
LIB = ROOT / "platform/backup/lib.sh"
BACKUP = (ROOT / "platform/backup/backup.sh").read_text()


class Order(unittest.TestCase):
    def test_compares_before_dumping_and_skips_only_on_a_match_outside_sunday(self):
        compare = BACKUP.index('[ "$FP" = "$(cat "$FP_FILE"')
        self.assertLess(compare, BACKUP.index("pg_dump -U postgres -Fc"))
        self.assertIn('[ -n "$FP" ] && [ "$DOW" != 7 ]', BACKUP)
        self.assertIn("|| FP=", BACKUP)  # no fingerprint: the backup runs

    def test_saves_the_fingerprint_only_after_the_push(self):
        kept, pushed = [BACKUP.index(x) for x in ('mv "$LOCAL_DIR/new" "$LOCAL_DIR/$DATE"', 'send "$REPO" origin HEAD:main')]
        here, away = [i for i in range(len(BACKUP)) if BACKUP.startswith("save_fingerprint\n", i)]
        self.assertTrue(kept < here < pushed < away)
        self.assertIn('chmod 600 "$FP_FILE"', BACKUP)


FAKE_DOCKER = r"""#!/usr/bin/env bash
set -euo pipefail
cmd=$1; shift
case "$cmd" in
exec)
  [ "$1" = -i ] && shift
  shift  # container
  PGHOST="$FAKE/sock" PGPORT="$DB_PORT" exec "$@"
  ;;
run)
  script=${*: -1}
  exec sh -c "${script//\/v/$FAKE_VOL}"
  ;;
*) echo "fake docker: $cmd not handled" >&2; exit 1 ;;
esac
"""


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("initdb") or pathlib.Path("/usr/lib/postgresql").exists(), "no local Postgres")
@unittest.skipIf(os.geteuid() == 0, "Postgres does not run as root")
class Fingerprint(unittest.TestCase):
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
        self.vol = self.tmp / "vol"
        for d in ("sites/hub", "logs", "run"):
            (self.vol / d).mkdir(parents=True)
        (self.vol / "sites/hub/site_config.json").write_text("{}")
        (self.vol / "logs/web.log").write_text("start\n")
        self.port = _free_port()
        data = self.tmp / "pg"
        subprocess.run([f"{self.bin}/initdb", "--no-sync", "-U", "postgres", "-A", "trust", "-D", str(data)], check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run([f"{self.bin}/pg_ctl", "-s", "-w", "-D", str(data), "-l", str(self.tmp / "pg.log"),
                        "-o", f"-p {self.port} -k {fake / 'sock'} -c listen_addresses=''", "start"], check=True)
        self.env = dict(os.environ, PATH=f"{bindir}:{self.bin}:{os.environ['PATH']}", FAKE=str(fake),
                        DB_PORT=str(self.port), FAKE_VOL=str(self.vol))
        self.sql("postgres", "CREATE DATABASE hub")
        self.sql("hub", "CREATE TABLE invoices (id int PRIMARY KEY, total numeric); INSERT INTO invoices VALUES (1, 10), (2, 20);")

    def tearDown(self):
        subprocess.run([f"{self.bin}/pg_ctl", "-s", "-D", str(self.tmp / "pg"), "-m", "immediate", "stop"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sql(self, db, sql):
        subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", str(self.tmp / "fake/sock"), "-p", str(self.port),
                        "-U", "postgres", "-d", db], input=sql, text=True, check=True, capture_output=True, env=self.env)

    def fingerprint(self):
        script = f'. "{LIB}"; {{ fingerprint_db platform-db-1 hub; fingerprint_volume vol alpine; }} | sha256sum'
        r = subprocess.run(["bash", "-c", script], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.split()[0]

    def test_same_data_gives_the_same_fingerprint(self):
        self.assertEqual(self.fingerprint(), self.fingerprint())

    def test_a_changed_row_changes_it(self):
        before = self.fingerprint()
        self.sql("hub", "UPDATE invoices SET total = 11 WHERE id = 1")
        self.assertNotEqual(self.fingerprint(), before)

    def test_a_new_table_changes_it(self):
        before = self.fingerprint()
        self.sql("hub", "CREATE TABLE notes (id int)")
        self.assertNotEqual(self.fingerprint(), before)

    def test_a_changed_hub_file_changes_it(self):
        before = self.fingerprint()
        (self.vol / "sites/hub/upload.pdf").write_bytes(b"%PDF")
        self.assertNotEqual(self.fingerprint(), before)

    def test_logs_and_run_do_not_count(self):
        before = self.fingerprint()
        (self.vol / "logs/web.log").write_text("start\nmore\n")
        (self.vol / "run/scheduler.lock").write_text("")
        self.assertEqual(self.fingerprint(), before)


if __name__ == "__main__":
    unittest.main()
