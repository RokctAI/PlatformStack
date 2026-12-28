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

"""The old Rakazo install goes for good, once (Ray 2026-12-27 "Yes, delete them"): its stopped containers, the volumes only they
use and the database rakazo_archive, and nothing when one thing is off. The script runs against a made-up docker that keeps
containers, volumes and databases in a file."""
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

PLATFORM = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = PLATFORM / "scripts/rakazo_delete.sh"
DEPLOY = (PLATFORM / "scripts/deploy_master_control_plane.sh").read_text()
ANON = "a" * 64

DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
path = os.environ["W"]
w = json.load(open(path))
c, v = w["containers"], w["volumes"]
def done(text="", code=0):
    json.dump(w, open(path, "w"))
    if text: print(text)
    sys.exit(code)
if a[:3] == ["ps", "-aq", "--no-trunc"] and len(a) == 5 and a[3] == "--filter":
    if a[4] == "label=com.docker.compose.project=rakazo":
        done("\n".join(i for i, x in c.items() if x["project"] == "rakazo"))
    if a[4].startswith("volume="):
        done("\n".join(i for i, x in c.items() if a[4][7:] in x["volumes"]))
if a[:2] == ["inspect", "-f"]:
    x = c.get(a[3]) or done(code=1)
    done(" ".join(x["volumes"]) if ".Mounts" in a[2] else "/%s %s %s %s" % (x["name"], x["status"], x["project"], x["service"]))
if a[:3] == ["volume", "inspect", "-f"]:
    done(v[a[4]] if a[4] in v else "", 0 if a[4] in v else 1)
if a[:2] == ["volume", "rm"] and len(a) == 3:
    if any(a[2] in x["volumes"] for x in c.values()): done(code=1)
    del v[a[2]]
    done()
if a[0] == "rm" and len(a) == 2:  # never with -f or -v
    i = next(i for i, x in c.items() if x["name"] == a[1])
    if c[i]["status"] == "running" or w.get("stuck") == a[1]: done(code=1)
    del c[i]
    done()
if a[:3] == ["exec", "platform-db-1", "psql"]:
    q = a[-1]
    if w.get("pg down"): done(code=2)
    if q == "SELECT count(*) FROM pg_database WHERE datname = 'rakazo_archive'":
        done(str(w["databases"].count("rakazo_archive")))
    if q == "DROP DATABASE rakazo_archive" and not w.get("connected"):
        w["databases"].remove("rakazo_archive")
        done()
    done(code=1)
sys.stderr.write("unexpected: %s\n" % a)
done(code=9)
"""


def box(name, service, project="rakazo", status="exited", volumes=()):
    return {"name": name, "service": service, "project": project, "status": status, "volumes": list(volumes)}


class OldInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = pathlib.Path(tmp.name)
        (self.t / "docker").write_text(DOCKER)
        (self.t / "docker").chmod(0o755)
        self.marker = self.t / "rakazo-archived"
        self.marker.write_text("done\n")
        (self.t / "backup-good").write_text(f"{int(time.time()) - 3600}\n")
        (self.t / "backup-last").write_text("yes\n")
        self.others = {"id-hub": box("platform-app-1", "app", "platform", "running", ["pulsar-hub-data"]),
                       "id-old-pg": box("sticks-engine-postgres-1", "postgres", "sticks-engine", "exited", ["engine-db"])}
        self.keep = {"pulsar-hub-data": "platform", "engine-db": "sticks-engine", "from-elsewhere": "platform"}
        self.save({
            "containers": {
                **{f"id-{s}": box(f"rakazo-{s}-1", s) for s in ("api", "web", "worker")},
                "id-supervisor": box("rakazo-supervisor-1", "supervisor", volumes=[ANON, "from-elsewhere"]),
                "id-postgres": box("rakazo-postgres-1", "postgres", volumes=["rakazo_pgdata"]),
                **self.others,
            },
            "volumes": {"rakazo_pgdata": "rakazo", ANON: "", **self.keep},
            "databases": ["p_hub", "rakazo", "rakazo_archive", "x_moved_20261219"],
        })

    def save(self, w):
        (self.t / "w").write_text(json.dumps(w))

    def load(self):
        return json.loads((self.t / "w").read_text())

    def run_it(self):
        r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, check=False, timeout=60, env={
            **os.environ, "PATH": f"{self.t}:{os.environ['PATH']}", "W": str(self.t / "w"),
            "RAKAZO_ARCHIVE_MARKER": str(self.marker), "ROKCT_BACKUP_STATE": str(self.t)})
        self.assertEqual((r.returncode, r.stderr), (0, ""))  # never blocks a deploy
        return r.stdout

    def test_it_all_goes_and_nothing_else(self):
        said = self.run_it()
        w = self.load()
        self.assertEqual(w["containers"], self.others)
        self.assertEqual(w["volumes"], self.keep)
        self.assertEqual(w["databases"], ["p_hub", "rakazo", "x_moved_20261219"])
        self.assertIn("5 containers, 2 volumes, 1 database", said)
        self.assertIn("Kept: volume from-elsewhere", said)
        self.assertFalse(self.marker.exists())

    def test_the_next_deploy_does_nothing(self):
        self.run_it()
        w = self.load()
        w["containers"]["id-new"] = box("rakazo-api-1", "api")
        self.save(w)
        self.assertEqual(self.run_it(), "")
        self.assertEqual(self.load(), w)

    def test_nothing_changes_when_something_is_off(self):
        def running(w): w["containers"]["id-web"]["status"] = "running"
        def restarting(w): w["containers"]["id-web"]["status"] = "restarting"
        def name(w): w["containers"]["id-web"]["name"] = "rakazo-shop-1"
        def swapped(w): w["containers"]["id-web"]["name"] = "rakazo-api-2"
        def six(w): w["containers"]["id-six"] = box("rakazo-web-2", "web")
        def pg(w): w["pg down"] = True
        def connected(w): w["connected"] = True
        def no_copy(w): (self.t / "backup-good").unlink()
        def old_copy(w): (self.t / "backup-good").write_text(f"{int(time.time()) - 30 * 3600}\n")
        def failed_copy(w): (self.t / "backup-last").write_text("no\n")
        for case in (running, restarting, name, swapped, six, pg, connected, no_copy, old_copy, failed_copy):
            with self.subTest(case=case.__name__):
                self.setUp()
                w = self.load()
                case(w)
                self.save(w)
                self.assertIn("::warning title=Old Rakazo install::not deleted", self.run_it())
                self.assertEqual(self.load(), w)
                self.assertTrue(self.marker.exists())

    def test_a_volume_that_somebody_else_uses_stays(self):
        w = self.load()
        w["containers"]["id-hub"]["volumes"].append("rakazo_pgdata")
        self.save(w)
        self.assertIn("another container uses too", self.run_it())
        self.assertIn("rakazo_pgdata", self.load()["volumes"])

    def test_a_run_that_was_cut_off_is_finished_by_the_next(self):
        w = self.load()
        w["stuck"] = "rakazo-worker-1"
        self.save(w)
        self.assertIn("goes on from here", self.run_it())
        w = self.load()
        w["stuck"] = ""
        self.save(w)
        self.run_it()
        self.assertEqual(self.load()["containers"], self.others)
        self.assertFalse(self.marker.exists())

    def test_the_deploy_does_it_once_the_new_hub_is_up_and_names_what_is_stopped(self):
        step = DEPLOY.index("(bash scripts/rakazo_delete.sh || true) &&")
        self.assertLess(DEPLOY.index("bash scripts/hub_db_backup.sh &&"), step)
        self.assertLess(DEPLOY.index("\n  docker compose up -d &&\n"), step)
        self.assertLess(step, DEPLOY.index('echo "Stopped and kept, by name:"'))


if __name__ == "__main__":
    unittest.main()
