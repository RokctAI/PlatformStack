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

"""The old Rakazo archive (scripts/rakazo_archive.sh, Ray 2026-12-18: one Postgres per server).

The deploy checks always run. The archive itself runs against two real local Postgres servers (one plays
rakazo-postgres-1, one platform-db-1) behind a stand-in `docker` command, when initdb is installed and the test does
not run as root (Postgres refuses root). It checks that every row arrives, that the old install is stopped and kept,
and that a difference puts the old install back without failing the deploy."""
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
PLATFORM = ROOT / "platform"
ARCHIVE = PLATFORM / "scripts/rakazo_archive.sh"
DEPLOY = (PLATFORM / "scripts/deploy_master_control_plane.sh").read_text()
OLD_APPS = ("rakazo-api-1", "rakazo-web-1", "rakazo-worker-1", "rakazo-supervisor-1")
OLD_DB = "rakazo-postgres-1"


class SetupFiles(unittest.TestCase):
    def test_archive_runs_after_the_hub_postgres_is_up(self):
        step = DEPLOY.index("bash scripts/rakazo_archive.sh")
        self.assertLess(DEPLOY.index("docker compose up -d db"), step)
        self.assertLess(DEPLOY.index("bash scripts/engine_db_move.sh"), step)

    def test_archive_never_deletes_anything(self):
        script = ARCHIVE.read_text()
        self.assertNotIn("DROP DATABASE", script.upper())
        self.assertNotIn("docker rm", script)
        self.assertNotIn("docker volume rm", script)
        self.assertIn("chmod 600", script)


# Stand-in for docker: rakazo-postgres-1 and platform-db-1 are local Postgres servers; state lives in $FAKE.
FAKE_DOCKER = r"""#!/usr/bin/env bash
set -euo pipefail
db_port() { case "$1" in rakazo-postgres-1) echo "$OLD_PORT" ;; platform-db-1) echo "$NEW_PORT" ;; *) return 1 ;; esac; }
running() { [ -f "$FAKE/$1.running" ]; }
cmd=$1; shift
case "$cmd" in
ps)
  service=
  for a in "$@"; do case "$a" in label=com.docker.compose.service=*) service=${a#*service=} ;; esac; done
  for c in rakazo-api-1 rakazo-web-1 rakazo-worker-1 rakazo-supervisor-1 rakazo-postgres-1; do
    [ -f "$FAKE/$c.exists" ] || continue
    if [ -z "$service" ] || [ "$c" = "rakazo-$service-1" ]; then echo "$c"; fi
  done
  ;;
inspect)
  [ "$1" = -f ] && shift 2
  running "$1" && echo true || echo false
  ;;
stop)
  for a in "$@"; do case "$a" in -t | [0-9]*) ;; *) rm -f "$FAKE/$a.running"; echo "$a" >>"$FAKE/stopped.log" ;; esac; done
  ;;
start) for a in "$@"; do touch "$FAKE/$a.running"; echo "$a" >>"$FAKE/started.log"; done ;;
update) for a in "$@"; do case "$a" in --restart=*) ;; *) echo "$a" >>"$FAKE/norestart.log" ;; esac; done ;;
exec)
  [ "$1" = -i ] && shift
  name=$1; shift
  running "$name" || { echo "container $name is not running" >&2; exit 1; }
  port=$(db_port "$name")
  if [ "$name" = rakazo-postgres-1 ]; then
    PGHOST="$FAKE/sock" PGPORT="$port" POSTGRES_USER=rakazo POSTGRES_DB=rakazo exec "$@"
  fi
  PGHOST="$FAKE/sock" PGPORT="$port" exec "$@"
  ;;
*) echo "fake docker: $cmd not handled" >&2; exit 1 ;;
esac
"""

SEED = """
CREATE TABLE bots (id text PRIMARY KEY, name text, created timestamptz DEFAULT now());
INSERT INTO bots VALUES ('b1', 'First chief of staff', '2026-11-20 09:00+02'), ('b2', 'Market watch', now());
CREATE TABLE messages (id serial PRIMARY KEY, bot text REFERENCES bots, body bytea, score float8);
INSERT INTO messages (bot, body, score) SELECT 'b1', decode(md5(g::text), 'hex'), g / 3.0 FROM generate_series(1, 300) g;
CREATE TABLE "rateLimit" (key text PRIMARY KEY, count int);
INSERT INTO "rateLimit" VALUES ('a', 1);
"""


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("initdb") or pathlib.Path("/usr/lib/postgresql").exists(), "no local Postgres")
@unittest.skipIf(os.geteuid() == 0, "Postgres does not run as root")
class Archive(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.fake = self.tmp / "fake"
        (self.fake / "sock").mkdir(parents=True)
        bindirs = sorted(pathlib.Path("/usr/lib/postgresql").glob("*/bin"))
        self.bin = str(bindirs[-1]) if bindirs else str(pathlib.Path(shutil.which("initdb")).parent)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "docker").write_text(FAKE_DOCKER)
        (bindir / "docker").chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bindir}:{self.bin}:{os.environ['PATH']}", FAKE=str(self.fake))
        self.ports = {}
        for name in ("old", "new"):
            data = self.tmp / name
            user = "rakazo" if name == "old" else "postgres"
            subprocess.run([f"{self.bin}/initdb", "--no-sync", "-U", user, "-A", "trust", "-D", str(data)], check=True,
                           stdout=subprocess.DEVNULL)
            port = _free_port()
            self.ports[name] = port
            subprocess.run([f"{self.bin}/pg_ctl", "-s", "-w", "-D", str(data), "-l", str(self.tmp / f"{name}.log"),
                            "-o", f"-p {port} -k {self.fake / 'sock'} -c listen_addresses=''", "start"], check=True)
        self.env.update(OLD_PORT=str(self.ports["old"]), NEW_PORT=str(self.ports["new"]),
                        RAKAZO_ARCHIVE_MARKER=str(self.tmp / "etc/rakazo-archived"),
                        RAKAZO_ARCHIVE_BACKUPS=str(self.tmp / "backups"))
        for c in OLD_APPS + (OLD_DB, "platform-db-1"):
            (self.fake / f"{c}.exists").touch()
            (self.fake / f"{c}.running").touch()
        self.psql("old", "postgres", "CREATE DATABASE rakazo", user="rakazo")
        self.psql("old", "rakazo", SEED, user="rakazo")

    def tearDown(self):
        for name in ("old", "new"):
            subprocess.run([f"{self.bin}/pg_ctl", "-s", "-D", str(self.tmp / name), "-m", "immediate", "stop"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def psql(self, server, db, sql, user="postgres"):
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", str(self.fake / "sock"), "-p",
                               str(self.ports[server]), "-U", user, "-d", db], input=sql, text=True, check=True,
                              capture_output=True, env=self.env).stdout.strip()

    def archive(self):
        return subprocess.run(["bash", str(ARCHIVE)], env=self.env, capture_output=True, text=True)

    def test_every_row_arrives_and_the_old_install_is_stopped_and_kept(self):
        r = self.archive()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Copy matches the original", r.stdout)
        q = "SELECT count(*), sum(score)::text, md5(string_agg(encode(body, 'hex'), '' ORDER BY id)) FROM messages"
        self.assertEqual(self.psql("new", "rakazo_archive", q), self.psql("old", "rakazo", q, user="rakazo"))
        self.assertEqual(self.psql("new", "rakazo_archive", 'SELECT count(*) FROM "rateLimit"'), "1")
        # Every old container is stopped with restart off, none removed, and the old database still holds every row.
        stopped = (self.fake / "stopped.log").read_text().split()
        self.assertEqual(sorted(stopped), sorted(OLD_APPS + (OLD_DB,)))
        self.assertEqual(sorted((self.fake / "norestart.log").read_text().split()), sorted(OLD_APPS + (OLD_DB,)))
        self.assertTrue(all((self.fake / f"{c}.exists").exists() for c in OLD_APPS + (OLD_DB,)))
        (self.fake / f"{OLD_DB}.running").touch()
        self.assertEqual(self.psql("old", "rakazo", "SELECT count(*) FROM messages", user="rakazo"), "300")
        backups = list((self.tmp / "backups").glob("old-rakazo-archive-*.pgdump"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.tmp / "etc/rakazo-archived").exists())

    def test_next_deploy_does_nothing(self):
        self.assertEqual(self.archive().returncode, 0)
        r = self.archive()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Old Rakazo data is in the hub Postgres", r.stdout)
        self.assertEqual(len(list((self.tmp / "backups").glob("*.pgdump"))), 1)

    def test_a_difference_puts_the_old_install_back_and_the_deploy_goes_on(self):
        # An event trigger in the hub Postgres's template quietly drops one row as the copy is restored.
        self.psql("new", "template1", textwrap.dedent("""
            CREATE OR REPLACE FUNCTION public.lose_a_row() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.id = 7 THEN RETURN NULL; END IF; RETURN NEW; END $$;
            CREATE OR REPLACE FUNCTION public.arm() RETURNS event_trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF to_regclass('public.messages') IS NOT NULL AND NOT EXISTS
                 (SELECT 1 FROM pg_trigger WHERE tgname = 'lose_a_row') THEN
                CREATE TRIGGER lose_a_row BEFORE INSERT ON public.messages FOR EACH ROW EXECUTE FUNCTION public.lose_a_row();
              END IF;
            END $$;
            CREATE EVENT TRIGGER arm ON ddl_command_end EXECUTE FUNCTION public.arm();
        """))
        r = self.archive()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("left as it was", r.stderr)
        self.assertFalse((self.tmp / "etc/rakazo-archived").exists())
        dbs = self.psql("new", "postgres", "SELECT datname FROM pg_database WHERE datname LIKE 'rakazo_archive%'")
        self.assertRegex(dbs, r"^rakazo_archive_failed_\d{8}T\d{6}Z$")
        self.assertTrue(all((self.fake / f"{c}.running").exists() for c in OLD_APPS + (OLD_DB,)))

    def test_no_old_install_is_fine(self):
        for c in OLD_APPS + (OLD_DB,):
            (self.fake / f"{c}.exists").unlink()
        r = self.archive()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("nothing to archive", r.stdout)


if __name__ == "__main__":
    unittest.main()
