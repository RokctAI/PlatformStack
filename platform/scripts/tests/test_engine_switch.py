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
"""The engine switch backs up the engine database first (scripts/engine_switch.sh, queue item 82).

Runs the real script against a stand-in `docker` command: the old engine drains, the database is dumped to the
backups folder and read back, and only then does the new image start. When the backup can't be made the switch
stops, the old engine is resumed and the deploy fails. Older dumps beyond the kept number go; other files stay."""
import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
PLATFORM = ROOT / "platform"
SWITCH = PLATFORM / "scripts/engine_switch.sh"

FAKE_DOCKER = r"""#!/usr/bin/env bash
# Stand-in for docker. State lives in $FAKE; every call is logged to $FAKE/calls.log.
set -euo pipefail
echo "$*" >>"$FAKE/calls.log"
cmd=$1; shift
case "$cmd" in
compose)
  case "$*" in
  *"config --images"*) echo ghcr.io/rokctai/sticks-engine:new ;;
  *pull*) : ;;
  *"up -d"*) touch "$FAKE/switched" ;;
  esac
  ;;
inspect)
  fmt=
  if [ "$1" = -f ]; then fmt=$2; shift 2; fi
  case "$1:$fmt" in
  rokct-sticks-engine:*.Image*) echo sha256:old ;;
  rokct-sticks-engine:*Health*) echo healthy ;;
  *:*State.Running*) [ -f "$FAKE/$1.running" ] && echo true || echo false ;;
  *) exit 1 ;;
  esac
  ;;
image) echo sha256:new ;;
logs) : ;;
tag) : ;;
exec)
  [ "$1" = -i ] && shift
  name=$1; shift
  case "$name" in
  rokct-sticks-engine)
    case "$*" in
    *"/internal/idle"*) echo '{"idle": true}' ;;
    *) echo '{}'; echo "${@: -1}" >>"$FAKE/engine-calls.log" ;;
    esac
    ;;
  *)
    [ -f "$FAKE/$name.running" ] || exit 1
    echo "$name" >>"$FAKE/db-used.log"
    case "$1" in
    psql)
      case "$*" in
      *pg_database_size*) cat "$FAKE/size" ;;
      *"FROM pg_database"*) [ -f "$FAKE/no-db" ] && echo 0 || echo 1 ;;
      esac
      ;;
    pg_dump) [ -f "$FAKE/dump-fails" ] && exit 1; printf 'PGDMP fake dump of %s\n' "${@: -1}" ;;
    pg_restore) grep -q PGDMP && printf '3; 0 16390 TABLE DATA public organization sticks\n' ;;
    esac
    ;;
  esac
  ;;
*) echo "fake docker: $cmd not handled" >&2; exit 1 ;;
esac
"""


class Setup(unittest.TestCase):
    def test_backup_comes_after_the_drain_and_before_the_new_image_starts(self):
        script = SWITCH.read_text()
        body = script[script.index('old_image=$(docker inspect'):]
        self.assertLess(body.index("POST /internal/drain"), body.index("backup_engine_db"))
        self.assertLess(body.index("backup_engine_db"), body.index('"${compose[@]}" up -d'))

    def test_never_restores_or_drops_by_itself(self):
        script = SWITCH.read_text()
        self.assertNotIn("DROP DATABASE", script.upper())
        # The restore command is only printed for a person to run.
        self.assertNotIn("\n  docker exec -i $(db_container) pg_restore", script)


class Switch(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        (self.fake / "size").write_text("1000\n")
        (self.fake / "platform-db-1.running").touch()
        self.backups = self.tmp / "backups"
        self.work = self.tmp / "platform"
        self.work.mkdir()
        (self.work / "sticks-engine.env").write_text("STICKS_DB_HOST=platform-db\n")
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "docker").write_text(FAKE_DOCKER)
        (bindir / "docker").chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FAKE": str(self.fake),
            "ENGINE_SWITCH_BACKUPS": str(self.backups),
            "ENGINE_DRAIN_MAX": "5",
        }

    def run_switch(self, **env):
        return subprocess.run(["bash", str(SWITCH)], cwd=self.work, env={**self.env, **env},
                              capture_output=True, text=True, timeout=120)

    def dumps(self):
        return sorted(p.name for p in self.backups.glob("engine-before-switch-*.pgdump"))

    def engine_calls(self):
        f = self.fake / "engine-calls.log"
        return f.read_text().split() if f.exists() else []

    def test_backs_up_then_switches(self):
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.dumps()), 1)
        dump = self.backups / self.dumps()[0]
        self.assertIn("PGDMP fake dump of sticks_shared", dump.read_text())
        self.assertEqual(dump.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.backups.stat().st_mode & 0o777, 0o700)
        self.assertTrue((self.fake / "switched").exists())
        self.assertEqual(self.engine_calls(), ["/internal/drain", "/internal/resume"])

    def test_backs_up_the_old_engine_postgres_before_the_move(self):
        (self.work / "sticks-engine.env").write_text("STICKS_DB_HOST=postgres\n")
        (self.fake / "sticks-engine-postgres-1.running").touch()
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(set((self.fake / "db-used.log").read_text().split()), {"sticks-engine-postgres-1"})

    def assert_stopped(self, r, reason):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(reason, r.stderr)
        self.assertIn("not switching the engine", r.stderr)
        self.assertFalse((self.fake / "switched").exists(), "the new image must not start without a backup")
        self.assertEqual(self.engine_calls(), ["/internal/drain", "/internal/resume"])
        self.assertEqual(self.dumps(), [])

    def test_stops_when_pg_dump_fails(self):
        (self.fake / "dump-fails").touch()
        self.assert_stopped(self.run_switch(), "pg_dump of sticks_shared failed")

    def test_stops_when_the_database_is_missing(self):
        (self.fake / "no-db").touch()
        self.assert_stopped(self.run_switch(), "no sticks_shared database in platform-db-1")

    def test_stops_when_the_postgres_is_not_running(self):
        (self.fake / "platform-db-1.running").unlink()
        self.assert_stopped(self.run_switch(), "platform-db-1 is not running")

    def test_stops_when_the_disk_is_too_small(self):
        (self.fake / "size").write_text(f"{10**18}\n")
        self.assert_stopped(self.run_switch(), "not enough free disk")

    def test_keeps_the_newest_dumps_and_nothing_else_is_touched(self):
        self.backups.mkdir(mode=0o700)
        for stamp in ("20261201T000000Z", "20261202T000000Z", "20261203T000000Z"):
            (self.backups / f"engine-before-switch-{stamp}.pgdump").write_text("old")
        other = self.backups / "engine-db-move-20261218T150000Z.pgdump"
        other.write_text("the move's own backup")
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        kept = self.dumps()
        self.assertEqual(len(kept), 3)
        self.assertNotIn("engine-before-switch-20261201T000000Z.pgdump", kept)  # the oldest goes
        self.assertIn("engine-before-switch-20261203T000000Z.pgdump", kept)
        self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
