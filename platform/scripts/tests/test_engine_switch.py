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
stops, the old engine is resumed and the deploy fails. Older dumps beyond the kept number go; other files stay.

Queue item 90: a new image that never gets healthy is rolled back and written down as failed; later deploys that
pull the same image keep the old engine without draining it (for a day), and a new pin is tried at once. The database
is restored only when the old engine can't start on it either, and only after the database as it is has been saved.

Queue item 199: after the new engine takes work it is watched for a minute; one that then restarts, stops or turns
unhealthy is drained again and rolled back the same way, and written down as failed."""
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
#   tag: the image id the engine's tag points at; running: the image id the engine container runs.
#   bad-<id>: that image never gets healthy; old-needs-restore: the old image is unhealthy until a restore.
#   crash-<id> (restart, stopped or unhealthy): that image is healthy until it takes work (/internal/resume), then
#   restarts, stops or turns unhealthy.
set -euo pipefail
echo "$*" >>"$FAKE/calls.log"
cmd=$1; shift
case "$cmd" in
compose)
  case "$*" in
  *"config --images"*) echo ghcr.io/rokctai/sticks-engine:new ;;
  *pull*) cat "$FAKE/pulled" 2>/dev/null >"$FAKE/tag" || echo sha256:new >"$FAKE/tag" ;;
  *"up -d"*) touch "$FAKE/switched"; cp "$FAKE/tag" "$FAKE/running" ;;
  *stop*) echo stopped >"$FAKE/running" ;;
  esac
  ;;
inspect)
  fmt=
  if [ "$1" = -f ]; then fmt=$2; shift 2; fi
  case "$1:$fmt" in
  rokct-sticks-engine:*.Image*) cat "$FAKE/running" ;;
  rokct-sticks-engine:*RestartCount*)
    id=$(cat "$FAKE/running")
    mode=; [ -f "$FAKE/crash-$id" ] && [ -f "$FAKE/resumed-$id" ] && mode=$(cat "$FAKE/crash-$id")
    restarts=0 running=true health=healthy
    case "$mode" in restart) restarts=2 ;; stopped) running=false ;; unhealthy) health=unhealthy ;; esac
    case "$fmt" in *Running*) echo "$restarts $running $health" ;; *) echo "$restarts" ;; esac
    ;;
  rokct-sticks-engine:*Health*)
    id=$(cat "$FAKE/running")
    if [ -f "$FAKE/bad-$id" ] || { [ "$id" = sha256:old ] && [ -f "$FAKE/old-needs-restore" ] && [ ! -f "$FAKE/restored" ]; }; then
      echo unhealthy
    else
      echo healthy
    fi
    ;;
  *:*State.Running*) [ -f "$FAKE/$1.running" ] && echo true || echo false ;;
  *) exit 1 ;;
  esac
  ;;
image) cat "$FAKE/tag" ;;
logs) : ;;
tag) echo "$1" >"$FAKE/tag" ;;
exec)
  [ "$1" = -i ] && shift
  name=$1; shift
  case "$name" in
  rokct-sticks-engine)
    case "$*" in
    *"/internal/idle"*) [ -f "$FAKE/busy" ] && echo '{"idle": false}' || echo '{"idle": true}' ;;
    *) echo '{}'; echo "${@: -1}" >>"$FAKE/engine-calls.log"
       case "$*" in *"/internal/resume"*) touch "$FAKE/resumed-$(cat "$FAKE/running")" ;; esac ;;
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
    pg_dump)
      [ -f "$FAKE/dump-fails" ] && exit 1
      [ -f "$FAKE/switched" ] && [ -f "$FAKE/safety-dump-fails" ] && exit 1
      printf 'PGDMP fake dump of %s\n' "${@: -1}" ;;
    pg_restore)
      case "$*" in
      *" -l"*) grep -q PGDMP && printf '3; 0 16390 TABLE DATA public organization sticks\n' ;;
      *) grep -q PGDMP; echo "$*" >>"$FAKE/restore.log"; touch "$FAKE/restored" ;;
      esac
      ;;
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

    def test_never_drops_and_restores_only_when_the_old_engine_fails_too(self):
        script = SWITCH.read_text()
        self.assertNotIn("DROP DATABASE", script.upper())
        body = script[script.index('old_image=$(docker inspect'):]
        self.assertEqual(body.count("restore_engine_db"), 1)
        self.assertLess(body.index("Old engine not healthy"), body.index("restore_engine_db"))
        fn = script[script.index("restore_engine_db() {"):script.index("wait_healthy() {")]
        # The database as it is now is saved before anything is restored, in one transaction.
        self.assertLess(fn.index("pg_dump"), fn.index("--single-transaction"))

    def test_the_watch_starts_after_the_engine_takes_work(self):
        script = SWITCH.read_text()
        body = script[script.index('"${compose[@]}" up -d\nif wait_healthy'):]
        self.assertLess(body.index("POST /internal/resume"), body.index("watch_engine"))
        self.assertLess(body.index("watch_engine"), body.index("New engine healthy and resumed"))
        # A failed watch drains again before the rollback.
        self.assertLess(body.index("Engine failed after taking work"), body.index("POST /internal/drain"))
        self.assertLess(body.index("POST /internal/drain"), body.index('docker tag "$old_image"'))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        (self.fake / "size").write_text("1000\n")
        (self.fake / "platform-db-1.running").touch()
        (self.fake / "running").write_text("sha256:old\n")
        self.bad_file = self.tmp / "state/engine-bad-image"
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
            "ENGINE_HEALTH_WAIT": "2",
            "ENGINE_SWITCH_STATE": str(self.bad_file),
            "ENGINE_WATCH": "1",
        }

    def run_switch(self, **env):
        return subprocess.run(["bash", str(SWITCH)], cwd=self.work, env={**self.env, **env},
                              capture_output=True, text=True, timeout=120)

    def dumps(self):
        return sorted(p.name for p in self.backups.glob("engine-before-switch-*.pgdump"))

    def engine_calls(self):
        f = self.fake / "engine-calls.log"
        return f.read_text().split() if f.exists() else []

class Switch(Fixture):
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


class Stopped(Fixture):
    """Queue item 707: an update stopped at its time limit never leaves the engine drained."""

    def test_an_engine_that_was_draining_takes_work_again(self):
        (self.fake / "busy").touch()
        # as pulsar_deploy_run.sh stops an update: `timeout` ends the script and whatever it started
        r = subprocess.run(["timeout", "3", "bash", str(SWITCH)], cwd=self.work, env={**self.env, "ENGINE_DRAIN_MAX": "60"},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
        self.assertEqual(self.engine_calls(), ["/internal/drain", "/internal/resume"])
        self.assertIn("the engine takes work again", r.stderr)
        self.assertFalse((self.fake / "switched").exists())


class Rollback(Fixture):
    """Queue item 90: a failed update is undone, remembered, and doesn't block later deploys."""

    def running(self):
        return (self.fake / "running").read_text().strip()

    def test_a_new_image_that_never_gets_healthy_is_rolled_back_and_written_down(self):
        (self.fake / "bad-sha256:new").touch()
        r = self.run_switch()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("rolling back", r.stdout + r.stderr)
        self.assertEqual(self.running(), "sha256:old")
        self.assertEqual(self.bad_file.read_text().split()[0], "sha256:new")
        self.assertEqual(self.engine_calls(), ["/internal/drain", "/internal/resume"])
        self.assertFalse((self.fake / "restored").exists(), "a healthy old engine keeps the database as it is")

    def test_the_same_failed_image_is_not_tried_again_and_the_deploy_goes_on(self):
        (self.fake / "bad-sha256:new").touch()
        self.run_switch()
        dumps = self.dumps()
        (self.fake / "switched").unlink()
        (self.fake / "engine-calls.log").unlink()
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Engine pin skipped", r.stdout + r.stderr)
        self.assertEqual(self.engine_calls(), [], "the old engine is not drained again")
        self.assertFalse((self.fake / "switched").exists())
        self.assertEqual(self.dumps(), dumps, "no new backup for a skipped switch")
        self.assertEqual(self.running(), "sha256:old")
        self.assertEqual((self.fake / "tag").read_text().strip(), "sha256:old", "the local tag points back at the good image")

    def test_the_failed_image_is_tried_again_after_the_hold(self):
        self.bad_file.parent.mkdir(parents=True)
        self.bad_file.write_text("sha256:new 2026-12-01T00:00:00Z\n")
        os.utime(self.bad_file, (0, 0))
        r = self.run_switch(ENGINE_BAD_HOLD_HOURS="24")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.running(), "sha256:new")
        self.assertFalse(self.bad_file.exists(), "a healthy switch clears the failed mark")

    def test_a_new_pin_is_tried_at_once(self):
        (self.fake / "bad-sha256:new").touch()
        self.run_switch()
        (self.fake / "pulled").write_text("sha256:newer\n")
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.running(), "sha256:newer")
        self.assertFalse(self.bad_file.exists())

    def test_restores_the_database_when_the_old_engine_cant_start_on_it(self):
        (self.fake / "bad-sha256:new").touch()
        (self.fake / "old-needs-restore").touch()
        r = self.run_switch()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue((self.fake / "restored").exists())
        restore = (self.fake / "restore.log").read_text()
        self.assertIn("--single-transaction", restore)
        self.assertIn("sticks_shared", restore)
        saved = list(self.backups.glob("engine-after-failed-switch-*.pgdump"))
        self.assertEqual(len(saved), 1, "the database as it was is saved before the restore")
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.running(), "sha256:old")
        self.assertEqual(self.engine_calls(), ["/internal/drain", "/internal/resume"])
        self.assertIn("Old engine restored on the database from before the switch", r.stdout)

    def test_no_restore_when_the_current_database_cant_be_saved(self):
        (self.fake / "bad-sha256:new").touch()
        (self.fake / "old-needs-restore").touch()
        (self.fake / "safety-dump-fails").touch()
        r = self.run_switch()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse((self.fake / "restored").exists())
        self.assertIn("not restoring", r.stderr)
        self.assertIn("Restore it by hand", r.stdout)
        self.assertEqual(list(self.backups.glob("engine-after-failed-switch-*.pgdump")), [])


class Watch(Fixture):
    """Queue item 199: the new engine is watched after it takes work."""

    def running(self):
        return (self.fake / "running").read_text().strip()

    def assert_rolled_back(self, r, why):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Engine failed after taking work", r.stdout)
        self.assertIn(why, r.stdout)
        self.assertEqual(self.running(), "sha256:old")
        self.assertEqual(self.bad_file.read_text().split()[0], "sha256:new")
        # Drained, resumed (new engine), drained again, resumed (old engine back).
        self.assertEqual(self.engine_calls(), ["/internal/drain", "/internal/resume", "/internal/drain", "/internal/resume"])
        self.assertIn("Old engine restored and resumed", r.stdout)
        self.assertFalse((self.fake / "restored").exists(), "work done in that minute stays in the database")

    def test_an_engine_that_restarts_after_taking_work_is_rolled_back(self):
        (self.fake / "crash-sha256:new").write_text("restart")
        self.assert_rolled_back(self.run_switch(), "the engine restarted (2 times)")

    def test_an_engine_that_stops_after_taking_work_is_rolled_back(self):
        (self.fake / "crash-sha256:new").write_text("stopped")
        self.assert_rolled_back(self.run_switch(), "the engine stopped")

    def test_an_engine_that_turns_unhealthy_after_taking_work_is_rolled_back(self):
        (self.fake / "crash-sha256:new").write_text("unhealthy")
        self.assert_rolled_back(self.run_switch(), "the engine turned unhealthy")

    def test_the_failed_image_is_skipped_on_the_next_deploy(self):
        (self.fake / "crash-sha256:new").write_text("restart")
        self.run_switch()
        (self.fake / "engine-calls.log").unlink()
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Engine pin skipped", r.stdout + r.stderr)
        self.assertEqual(self.engine_calls(), [])
        self.assertEqual(self.running(), "sha256:old")

    def test_restores_the_database_when_the_old_engine_cant_start_after_a_failed_watch(self):
        (self.fake / "crash-sha256:new").write_text("restart")
        (self.fake / "old-needs-restore").touch()
        r = self.run_switch()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        saved = list(self.backups.glob("engine-after-failed-switch-*.pgdump"))
        self.assertEqual(len(saved), 1, "the minute's work is saved before the restore")
        self.assertTrue((self.fake / "restored").exists())
        self.assertEqual(self.running(), "sha256:old")

    def test_a_healthy_engine_passes_the_watch(self):
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Watching the new engine for 1s", r.stderr)
        self.assertEqual(self.running(), "sha256:new")
        self.assertEqual(self.engine_calls(), ["/internal/drain", "/internal/resume"])

    def test_no_watch_without_a_switch(self):
        (self.fake / "pulled").write_text("sha256:old\n")
        (self.fake / "crash-sha256:old").write_text("restart")
        r = self.run_switch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Watching", r.stderr)

    def test_the_watch_can_be_turned_off(self):
        (self.fake / "crash-sha256:new").write_text("restart")
        r = self.run_switch(ENGINE_WATCH="0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Watching", r.stderr)
        self.assertEqual(self.running(), "sha256:new")


if __name__ == "__main__":
    unittest.main()
