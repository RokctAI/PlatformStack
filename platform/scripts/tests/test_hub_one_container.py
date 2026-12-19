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

# Tests for the hub's web, job worker and scheduler in one container (Ray 2026-12-18: the server runs Postgres, the
# engine and Pulsar): platform/pulsar/entrypoint.sh `all`, platform/docker-compose.yml and the deploy's switch.
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

PLATFORM = Path(__file__).resolve().parent.parent.parent
ENTRYPOINT = PLATFORM / "pulsar" / "entrypoint.sh"

# A stand-in python: the health ping answers once serve is up, every heredoc at once; serve, worker and scheduler log their pid
# and wait, like the real long-running processes.
FAKE_PYTHON = """#!/bin/sh
if [ "$1" = - ]; then cat >/dev/null; exit 0; fi
if [ "$1" = -c ]; then until grep -q '^serve' "$FAKE_LOG"; do sleep 0.1; done; exit 0; fi
for a in "$@"; do
  case "$a" in
  serve | worker | scheduler) echo "$a $$" >>"$FAKE_LOG"; exec sleep 300 ;;
  esac
done
exit 0
"""


class OneContainerFiles(unittest.TestCase):
    def test_compose_runs_the_three_in_app(self):
        compose = (PLATFORM / "docker-compose.yml").read_text()
        self.assertNotIn("app-worker:", compose)
        self.assertNotIn("app-scheduler:", compose)
        app = compose[compose.index("\n  app:\n"):compose.index("\n  ocr:\n")]
        self.assertIn('command: ["all"]', app)
        self.assertIn("memory: 1792M", app)

    def test_deploy_drops_old_containers_before_the_old_hub_stops(self):
        deploy = (PLATFORM / "scripts" / "deploy_master_control_plane.sh").read_text()
        switch = deploy[deploy.index("old=$(docker compose ps -q app)"):]
        self.assertLess(switch.index("for svc in app-worker app-scheduler"), switch.index('docker stop -t 20 "$old"'))
        self.assertIn("for svc in app-worker app-scheduler", deploy)


class AllMode(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "python").write_text(FAKE_PYTHON)
        (bin_dir / "id").write_text("#!/bin/sh\necho 1000\n")
        for f in bin_dir.iterdir():
            f.chmod(0o755)
        self.log = self.tmp / "log"
        self.log.touch()
        self.env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "FAKE_LOG": str(self.log),
            "IGNITION_ROOT": str(self.tmp / "root"),
            "IGNITION_SITE": "hub.example",
            "IGNITION_ADMIN_PASSWORD": "x",
            "STICKS_LINK": "0",
        }
        self.procs = []
        # "$0" runs itself again for each process, so the copy must be executable (the image installs it 0755).
        self.entry = self.tmp / "pulsar-entrypoint"
        shutil.copy(ENTRYPOINT, self.entry)
        self.entry.chmod(0o755)

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self):
        p = subprocess.Popen([str(self.entry), "all"], env=self.env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def lines(self):
        return [l.split() for l in self.log.read_text().splitlines()]

    def wait_for(self, check, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            if check():
                return True
            time.sleep(0.2)
        return False

    def test_starts_serve_then_worker_and_scheduler(self):
        self.start()
        self.assertTrue(self.wait_for(lambda: len(self.lines()) == 3))
        self.assertEqual([l[0] for l in self.lines()][0], "serve")
        self.assertEqual(sorted(l[0] for l in self.lines()[1:]), ["scheduler", "worker"])

    def test_one_stopping_stops_the_container(self):
        p = self.start()
        self.assertTrue(self.wait_for(lambda: len(self.lines()) == 3))
        pids = {name: int(pid) for name, pid in self.lines()}
        os.kill(pids["worker"], signal.SIGKILL)
        self.assertEqual(p.wait(timeout=20), 1)

        def gone(pid):
            try:
                os.kill(pid, 0)
                return False
            except ProcessLookupError:
                return True

        self.assertTrue(self.wait_for(lambda: gone(pids["serve"])))

    def test_only_one_scheduler_while_two_hubs_run(self):
        first = self.start()
        self.assertTrue(self.wait_for(lambda: len(self.lines()) == 3))
        self.start()
        self.assertTrue(self.wait_for(lambda: [l[0] for l in self.lines()].count("worker") == 2))
        time.sleep(1)
        self.assertEqual([l[0] for l in self.lines()].count("scheduler"), 1)
        # The old hub goes: the new one's scheduler takes the lock and starts.
        os.killpg(first.pid, signal.SIGKILL)
        first.wait()
        self.assertTrue(self.wait_for(lambda: [l[0] for l in self.lines()].count("scheduler") == 2))


if __name__ == "__main__":
    unittest.main()
