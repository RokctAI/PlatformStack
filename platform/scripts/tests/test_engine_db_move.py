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
"""The engine database move (scripts/engine_db_move.sh, Ray 2026-12-18: one Postgres per server).

The compose and deploy checks always run. The move itself runs against two real local Postgres servers (one plays
sticks-engine-postgres-1, one platform-db-1) behind a stand-in `docker` command, when initdb is installed and the
test does not run as root (Postgres refuses root). It checks that every row arrives, that a difference stops the
move and puts the engine back, and that the old database is kept, never deleted."""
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
MOVE = PLATFORM / "scripts/engine_db_move.sh"
DEPLOY = (PLATFORM / "scripts/deploy_master_control_plane.sh").read_text()
ENGINE_COMPOSE = (PLATFORM / "docker-compose.sticks-engine.yml").read_text()
HUB_COMPOSE = (PLATFORM / "docker-compose.yml").read_text()
BACKUP = (PLATFORM / "backup/backup.sh").read_text()


class SetupFiles(unittest.TestCase):
    def test_engine_uses_the_hub_postgres(self):
        self.assertIn("STICKS_DB_HOST: ${STICKS_DB_HOST:-platform-db}", ENGINE_COMPOSE)
        self.assertNotIn("depends_on:\n      postgres:", ENGINE_COMPOSE)
        self.assertIn("rokct_db:\n        aliases: [platform-db]", HUB_COMPOSE)

    def test_old_engine_postgres_is_kept_but_not_started(self):
        self.assertIn("  postgres:\n    profiles: [old-db]", ENGINE_COMPOSE)
        self.assertIn("  sticks-engine-db:\n", ENGINE_COMPOSE)  # the volume stays declared, so nothing removes it

    def test_move_runs_before_the_engine_switch(self):
        move = DEPLOY.index("bash scripts/engine_db_move.sh")
        self.assertLess(DEPLOY.index("docker compose up -d db"), move)
        self.assertLess(move, DEPLOY.index("bash scripts/engine_switch.sh"))
        self.assertIn("docker network create --internal rokct_db", DEPLOY)

    def test_move_never_drops_a_database(self):
        script = MOVE.read_text()
        self.assertNotIn("DROP DATABASE", script.upper())
        self.assertNotIn("docker rm", script)
        self.assertNotIn("docker volume rm", script)

    def test_backup_covers_the_engine_database_where_it_lives(self):
        self.assertIn('if [ "$(docker inspect -f \'{{.State.Running}}\' "$ENGINE_DB_CONTAINER" 2>/dev/null)" = true ]', BACKUP)


FAKE_DOCKER = r"""#!/usr/bin/env bash
# Stand-in for docker: containers are local Postgres servers or a fake engine; state lives in $FAKE.
set -euo pipefail
db_port() { case "$1" in sticks-engine-postgres-1) echo "$OLD_PORT" ;; platform-db-1) echo "$NEW_PORT" ;; *) return 1 ;; esac; }
running() { [ -f "$FAKE/$1.running" ]; }
cmd=$1; shift
case "$cmd" in
inspect)
  fmt=
  if [ "$1" = -f ]; then fmt=$2; shift 2; fi
  [ -f "$FAKE/$1.exists" ] || exit 1
  case "$fmt" in
  *State.Running*) running "$1" && echo true || echo false ;;
  *Health.Status*) running "$1" && echo healthy || echo exited ;;
  esac
  ;;
volume) [ -f "$FAKE/volume.$2" ] ;;
stop)
  while [ "${1#-}" != "$1" ]; do shift 2; done
  rm -f "$FAKE/$1.running"
  echo "$1" >>"$FAKE/stopped.log"
  ;;
start) touch "$FAKE/$1.running"; echo "$1" >>"$FAKE/started.log" ;;
exec)
  [ "$1" = -i ] && shift
  name=$1; shift
  running "$name" || { echo "container $name is not running" >&2; exit 1; }
  if port=$(db_port "$name"); then
    PGHOST="$FAKE/sock" PGPORT="$port" exec "$@"
  fi
  # The engine: the drain, idle and resume routes.
  echo "$*" | grep -q '/internal/idle' && echo '{"idle": true}' || echo '{}'
  echo "$*" | grep -q 'POST' && echo "${@: -1}" >>"$FAKE/engine-calls.log"
  ;;
*) echo "fake docker: $cmd not handled" >&2; exit 1 ;;
esac
"""

SEED = """
CREATE ROLE rakazo_app NOLOGIN;
CREATE ROLE sticks_engine NOLOGIN;
GRANT rakazo_app TO sticks_engine;
CREATE EXTENSION cube;
CREATE SCHEMA rakazo_private;
CREATE TABLE rakazo_private.rls_bypass_keys (digest text);
INSERT INTO rakazo_private.rls_bypass_keys VALUES ('abc');
CREATE TABLE organization (id text PRIMARY KEY, name text, created timestamptz DEFAULT now(), size cube);
INSERT INTO organization VALUES ('o1', 'Sticks Platforms', '2026-12-01 10:00+02', '(1,2)'), ('o2', 'Acme', now(), NULL);
CREATE TABLE message (id serial PRIMARY KEY, org text REFERENCES organization, body bytea, score float8);
INSERT INTO message (org, body, score) SELECT 'o1', decode(md5(g::text), 'hex'), g / 3.0 FROM generate_series(1, 500) g;
ALTER TABLE message ENABLE ROW LEVEL SECURITY;
ALTER TABLE message FORCE ROW LEVEL SECURITY;
CREATE POLICY by_org ON message TO rakazo_app USING (org = current_setting('app.org', true));
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO rakazo_app;
ALTER DATABASE sticks_shared SET app.org = 'o1';
"""


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("initdb") or pathlib.Path("/usr/lib/postgresql").exists(), "no local Postgres")
@unittest.skipIf(os.geteuid() == 0, "Postgres does not run as root")
class Move(unittest.TestCase):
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
            subprocess.run([f"{self.bin}/initdb", "--no-sync", "-U", "postgres", "-A", "trust", "-D", str(data)], check=True,
                           stdout=subprocess.DEVNULL)
            port = _free_port()
            self.ports[name] = port
            subprocess.run([f"{self.bin}/pg_ctl", "-s", "-w", "-D", str(data), "-l", str(self.tmp / f"{name}.log"),
                            "-o", f"-p {port} -k {self.fake / 'sock'} -c listen_addresses=''", "start"], check=True)
        self.env.update(OLD_PORT=str(self.ports["old"]), NEW_PORT=str(self.ports["new"]))
        for c in ("sticks-engine-postgres-1", "platform-db-1", "rokct-sticks-engine"):
            (self.fake / f"{c}.exists").touch()
            (self.fake / f"{c}.running").touch()
        (self.fake / "volume.sticks-engine_sticks-engine-db").touch()
        self.psql("old", "postgres", "CREATE DATABASE sticks_shared")
        self.psql("old", "sticks_shared", SEED)
        self.psql("new", "postgres", "CREATE ROLE rakazo_app NOLOGIN; CREATE DATABASE p_platform_hub")
        self.work = self.tmp / "platform"
        self.work.mkdir()
        (self.work / "sticks-engine.env").write_text("STICKS_DB_PASSWORD=oldpass\nSTICKS_GATEWAY_KEY=k\n")
        self.env.update(ENGINE_DB_MOVE_MARKER=str(self.tmp / "etc/engine-db-moved"),
                        ENGINE_DB_MOVE_BACKUPS=str(self.tmp / "backups"), DBPW="hubpass", ENGINE_DRAIN_MAX="5")

    def tearDown(self):
        for name in ("old", "new"):
            subprocess.run([f"{self.bin}/pg_ctl", "-s", "-D", str(self.tmp / name), "-m", "immediate", "stop"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def psql(self, server, db, sql):
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", str(self.fake / "sock"), "-p",
                               str(self.ports[server]), "-U", "postgres", "-d", db], input=sql, text=True, check=True,
                              capture_output=True, env=self.env).stdout.strip()

    def move(self):
        return subprocess.run(["bash", str(MOVE)], cwd=self.work, env=self.env, capture_output=True, text=True)

    def test_every_row_arrives_and_the_old_database_is_kept(self):
        r = self.move()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Copy matches the original", r.stdout)
        q = "SELECT count(*), sum(score)::text, md5(string_agg(encode(body, 'hex'), '' ORDER BY id)) FROM message"
        self.assertEqual(self.psql("new", "sticks_shared", q), self.psql("old", "sticks_shared", q))
        self.assertEqual(self.psql("new", "sticks_shared", "SELECT name FROM organization ORDER BY id"),
                         "Sticks Platforms\nAcme")
        self.assertEqual(self.psql("new", "sticks_shared", "SELECT relforcerowsecurity FROM pg_class WHERE relname = 'message'"), "t")
        self.assertEqual(self.psql("new", "sticks_shared", "SHOW app.org"), "o1")
        self.assertEqual(self.psql("new", "postgres", "SELECT pg_has_role('sticks_engine', 'rakazo_app', 'USAGE')"), "t")
        env = (self.work / "sticks-engine.env").read_text()
        self.assertIn("STICKS_DB_HOST=platform-db\n", env)
        self.assertIn("STICKS_DB_PASSWORD=hubpass\n", env)
        self.assertIn("STICKS_OLD_DB_PASSWORD=oldpass\n", env)
        # The old Postgres is stopped, not removed, and still holds every row.
        self.assertIn("sticks-engine-postgres-1", (self.fake / "stopped.log").read_text())
        self.assertTrue((self.fake / "sticks-engine-postgres-1.exists").exists())
        (self.fake / "sticks-engine-postgres-1.running").touch()
        self.assertEqual(self.psql("old", "sticks_shared", "SELECT count(*) FROM message"), "500")
        backups = list((self.tmp / "backups").glob("engine-db-move-*.pgdump"))
        self.assertEqual(len(backups), 1)
        self.assertTrue((self.tmp / "etc/engine-db-moved").exists())

    def test_next_deploy_only_keeps_the_password_current(self):
        self.assertEqual(self.move().returncode, 0)
        self.env["DBPW"] = "newhubpass"
        r = self.move()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Engine database is in the hub Postgres", r.stdout)
        self.assertIn("STICKS_DB_PASSWORD=newhubpass\n", (self.work / "sticks-engine.env").read_text())
        self.assertEqual(len(list((self.tmp / "backups").glob("*.pgdump"))), 1)

    def test_a_difference_stops_the_move_and_puts_the_engine_back(self):
        # An event trigger in the hub Postgres's template quietly drops one row as the copy is restored.
        self.psql("new", "template1", textwrap.dedent("""
            CREATE OR REPLACE FUNCTION public.drop_row_7() RETURNS event_trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF to_regclass('public.message') IS NOT NULL AND NOT EXISTS (
                   SELECT 1 FROM pg_trigger WHERE tgname = 'lose_row_7') THEN
                EXECUTE 'CREATE OR REPLACE FUNCTION public.lose_row_7() RETURNS trigger LANGUAGE plpgsql AS '
                        '$f$ BEGIN IF NEW.id = 7 THEN RETURN NULL; END IF; RETURN NEW; END $f$';
                EXECUTE 'CREATE TRIGGER lose_row_7 BEFORE INSERT ON public.message FOR EACH ROW EXECUTE FUNCTION public.lose_row_7()';
              END IF;
            END $$;
            CREATE EVENT TRIGGER damage ON ddl_command_end WHEN TAG IN ('CREATE TABLE', 'ALTER TABLE')
              EXECUTE FUNCTION public.drop_row_7();
        """))
        r = self.move()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("differs from the original", r.stderr)
        names = self.psql("new", "postgres", "SELECT datname FROM pg_database WHERE datname LIKE 'sticks_shared%'")
        self.assertRegex(names, r"^sticks_shared_failed_\d{8}T\d{6}Z$")  # kept aside for checking, not dropped
        self.assertTrue((self.fake / "sticks-engine-postgres-1.running").exists())  # old database still serving
        self.assertTrue((self.fake / "rokct-sticks-engine.running").exists())  # engine started again
        self.assertIn("/internal/resume", (self.fake / "engine-calls.log").read_text())
        env = (self.work / "sticks-engine.env").read_text()
        self.assertNotIn("STICKS_DB_HOST=platform-db", env)
        self.assertFalse((self.tmp / "etc/engine-db-moved").exists())

    def test_existing_copy_in_the_hub_postgres_stops_the_move(self):
        self.psql("new", "postgres", "CREATE DATABASE sticks_shared")
        r = self.move()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already exists in the hub Postgres", r.stderr)
        self.assertFalse((self.fake / "stopped.log").exists())  # nothing was stopped

    def test_new_server_has_nothing_to_move(self):
        for c in ("sticks-engine-postgres-1",):
            (self.fake / f"{c}.exists").unlink()
        (self.fake / "volume.sticks-engine_sticks-engine-db").unlink()
        r = self.move()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("STICKS_DB_HOST=platform-db\n", (self.work / "sticks-engine.env").read_text())

    def test_old_volume_without_its_container_stops_the_move(self):
        (self.fake / "sticks-engine-postgres-1.exists").unlink()
        r = self.move()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("exists but sticks-engine-postgres-1 does not", r.stderr)


if __name__ == "__main__":
    unittest.main()
