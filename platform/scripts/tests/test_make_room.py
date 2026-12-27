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
"""The server's watch over its own disk (platform/room/make_room.sh) on a made-up server with a small disk that really fills:
a disk of its own in a file (needs root), a stand-in for docker, the real cold.py and, with ROKCT_COLD_S3 (test_cold.py), a
real S3 service."""
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
ROOM = ROOT / "platform/room"
MB = 1024 * 1024
DOCKER = r"""#!/usr/bin/env bash
echo "$*" >>"$SAID/docker"
case "$*" in
"builder prune -af") rm -rf "$SMALL/cache" ;;
"inspect -f {{.State.Running}} rokct-cold") [ -n "${COLD_RUNS:-}" ] && echo true || exit 1 ;;
"exec rokct-cold python3 /room/cold.py "*) shift 4; [ -z "${COLD_DUMB:-}" ] || exit 1; exec python3 "$COLD_PY" "$@" ;;
"ps --filter name=^platform-app-"*) [ -n "${NO_HUB:-}" ] || echo platform-app-1 ;;
"exec -i -u pulsar platform-app-1 python - "*) cat >/dev/null; printf '%s|%s|%s\n' "$8" "$9" "${10}" >>"$SAID/mail" ;;
"system df"*) printf 'Images: 1.2GB\nContainers: 0B\nBuild Cache: 300MB\n' ;;
"volume inspect"*) echo "$SMALL/${!#}" ;;
esac
"""
CLEAN = '#!/bin/sh\n[ "$ROKCT_TURN" = held ] || exit 9\nrm -rf "$SMALL/images"\n'


@unittest.skipUnless(os.geteuid() == 0, "a disk of its own needs root")
class SmallDisk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.small, self.said, self.state = self.tmp / "small", self.tmp / "said", self.tmp / "state"
        for d in (self.small, self.said, self.tmp / "bin"):
            d.mkdir()
        subprocess.run(["truncate", "-s", "200M", self.tmp / "disk"], check=True)
        subprocess.run(["mkfs.ext4", "-q", "-m", "0", self.tmp / "disk"], check=True)
        subprocess.run(["mount", "-o", "loop", self.tmp / "disk", self.small], check=True)
        self.addCleanup(lambda: subprocess.run(["umount", "-l", self.small], check=False))
        for name, text in (("docker", DOCKER), ("clean", CLEAN)):
            (self.tmp / "bin" / name).write_text(text)
            (self.tmp / "bin" / name).chmod(0o755)
        self.settings = self.tmp / "room.env"
        self.settings.write_text("")
        self.env = {**os.environ, "PATH": "%s:%s" % (self.tmp / "bin", os.environ["PATH"]), "SMALL": str(self.small),
                    "SAID": str(self.said), "COLD_PY": str(ROOM / "cold.py"), "ROKCT_ROOM_ENV": str(self.settings),
                    "ROKCT_ROOM_STATE": str(self.state), "ROKCT_ROOM_DISK": str(self.small),
                    "ROKCT_ROOM_CLEAN": str(self.tmp / "bin/clean"), "ROKCT_DEPLOY_LOCK": str(self.tmp / "lock"),
                    "ROKCT_TURNS": str(self.tmp / "turns"), "COLD_HUB_ROOT": str(self.small / "hub/files"),
                    "COLD_ENGINE_ROOT": str(self.small / "engine"), "COLD_ENDPOINT": os.environ.get("ROKCT_COLD_S3", ""),
                    "COLD_BUCKET": "sticks-cold", "COLD_ACCESS_KEY": "tester", "COLD_SECRET_KEY": "tester-secret",
                    "COLD_REGION": "us-east-1", "COLD_PLAIN_HTTP": "for-a-test"}

    def fill(self, folder, megabytes, days=400):
        d = self.small / folder
        d.mkdir(parents=True, exist_ok=True)
        out = []
        for i in range(megabytes // 5):
            f = d / ("%s-%d" % (len(list(d.iterdir())), i))
            f.write_bytes(os.urandom(5 * MB))
            os.utime(f, (time.time() - (days - i) * 86400,) * 2)
            out.append(f)
        os.sync()
        return out

    def full(self):
        return int(subprocess.run(["df", "--output=pcent", self.small], capture_output=True, text=True, check=True).stdout.split()[1][:-1])

    def run_it(self, *args, code=0, **env):
        r = subprocess.run(["bash", str(ROOM / "make_room.sh"), *args], env={**self.env, **env}, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def mails(self):
        p = self.said / "mail"
        return [m.split("|") for m in p.read_text().splitlines()] if p.exists() else []

    def later(self, **hours):
        for name, h in hours.items():
            p = self.state / name.replace("_", "-")
            p.write_text("%d\n" % (time.time() - h * 3600))

    def test_a_disk_with_room_says_nothing(self):
        self.fill("engine/artifacts/s", 60)
        self.run_it()
        self.assertEqual(self.mails(), [])
        self.assertIn("needs a look: nothing", self.run_it("look"))

    def test_the_first_level_is_one_email_and_touches_nothing(self):
        self.fill("cache", 130)
        before = self.full()
        self.assertTrue(75 <= before < 85, before)
        self.run_it()
        self.run_it()
        (kind, title, words), = self.mails()
        self.assertEqual((kind, title, self.full()), ("warn", "The server's disk is %d percent full" % before, before))
        self.assertIn("at 85 percent it starts to make room by itself", words)
        self.assertIn("Images: 1.2GB, Build Cache: 300MB", words)
        self.later(told_warn=73)
        self.run_it()
        self.assertEqual(len(self.mails()), 2)

    def test_the_second_level_takes_the_cheapest_first_and_no_more_than_it_needs(self):
        self.fill("cache", 40)
        self.fill("images", 35)
        old = self.fill("engine/artifacts/s", 70)
        self.assertGreaterEqual(self.full(), 85)
        self.run_it(COLD_RUNS="1")
        self.assertFalse((self.small / "cache").exists())
        self.assertTrue((self.small / "images").exists() and all(f.exists() for f in old))
        (kind, title, words), = self.mails()
        self.assertEqual((kind, title), ("room", "The server made room on its disk"))
        self.assertIn("leftovers of updates", words)
        self.assertNotIn("images nobody uses", words)

    def test_files_stay_until_moving_is_switched_on_and_that_is_said(self):
        self.fill("cache", 5)
        old = self.fill("engine/artifacts/s", 145)
        self.run_it(COLD_RUNS="1")
        self.assertTrue(all(f.exists() for f in old))
        (kind, title, words), = self.mails()
        self.assertEqual(kind, "stuck")
        self.assertIn("needs you", title)
        self.assertIn("not switched on yet", words)
        self.assertNotIn("moved to cold storage (", words)
        self.run_it("look", code=1)

    def test_off_does_nothing_and_warn_only_tells(self):
        self.fill("cache", 150)
        self.settings.write_text("ROOM=off\n")
        self.run_it()
        self.assertEqual((self.mails(), (self.small / "cache").exists()), ([], True))
        self.settings.write_text("ROOM=warn\n")
        self.run_it()
        self.assertEqual((self.mails()[0][0], (self.small / "cache").exists()), ("warn", True))
        self.assertIn("switched off", self.mails()[0][2])

    def real_clean(self):
        """The real daily clean-up in place of the stand-in, and a docker with images of every kind."""
        text = (ROOT / "platform/scripts/daily_clean.sh").read_text().replace("/var/lib/docker/containers", str(self.tmp / "logs"))
        (self.tmp / "bin/clean").write_text(text.replace("/etc/rokct/hub-previous.stamp", str(self.tmp / "stamp")))
        (self.tmp / "bin/journalctl").write_text("#!/bin/sh\n")
        (self.tmp / "bin/journalctl").chmod(0o755)
        (self.tmp / "bin/docker").write_text(DOCKER.replace('"system df"*)', """"ps -aq") [ -z "${NO_PS:-}" ] || exit 1; echo c-hub; echo c-old-install ;;
"inspect -f {{.Image}} c-hub c-old-install") echo sha-hub; [ -z "${HALF:-}" ] || exit 1; echo sha-old-install ;;
"images -q --no-trunc") printf 'sha-%s\\n' hub old-install previous unused ;;
"image inspect -f"*sha-previous) echo rokct/hub:previous ;;
"image inspect -f"*) echo rokct/other:1 ;;
"system df"*)"""))
        self.env["ROKCT_CLEAN_LOG"] = str(self.tmp / "clean.log")

    def nothing_lost(self, files):
        self.assertTrue(all(f.exists() for f in files))

    def gone(self):
        return [c.split()[-1] for c in (self.said / "docker").read_text().splitlines() if c.startswith("rmi")]

    def test_the_way_back_and_what_belongs_to_a_business_never_go(self):
        kept = [f for d in ("backups/fresh-start-20261227T144708Z", "backups/nightly", "platform_control-db-data",
                            "engine/home/s") for f in self.fill(d, 30, days=900)]
        files = self.fill("hub/files/tenants/a/private", 15, days=900) + self.fill("engine/artifacts/s", 15, days=900)
        self.fill("cache", 5)
        was = [f.read_bytes() for f in kept]
        self.assertGreaterEqual(self.full(), 85)
        self.real_clean()  # and no stamp: the previous images are of any age
        self.run_it()
        self.assertEqual(self.gone(), ["sha-unused"])
        self.assertEqual([f.read_bytes() for f in kept], was)
        self.nothing_lost(files)
        may = ("builder prune ", "inspect -f ", "ps ", "exec ", "images -q", "image inspect ", "rmi -f sha-unused", "system df ", "volume inspect ")
        self.assertEqual([c for c in (self.said / "docker").read_text().splitlines() if not c.startswith(may)], [])

    def test_no_image_goes_when_docker_does_not_name_every_container(self):
        self.fill("engine/home/s", 155)
        self.real_clean()
        self.run_it(NO_PS="1")
        self.later(tried=2)
        self.run_it(HALF="1")
        self.assertEqual(self.gone(), [])
        self.assertEqual((self.tmp / "clean.log").read_text().count("no image removed"), 2)

    def test_a_wrong_setting_never_ends_the_watch(self):
        self.fill("cache", 130)
        self.settings.write_text("ROOM=yes please\nROOM_WARN_PERCENT=5\nROOM_ACT_PERCENT=lots\n")
        self.run_it()
        self.assertEqual(self.mails()[0][0], "warn")

    def test_a_hub_that_does_not_answer_is_asked_again(self):
        self.fill("cache", 130)
        self.run_it(NO_HUB="1")
        self.assertEqual(self.mails(), [])
        self.run_it()
        self.assertEqual(len(self.mails()), 1)

    def test_what_could_not_be_told_is_told_later_also_when_there_is_room_again(self):
        self.fill("cache", 150)
        self.run_it(NO_HUB="1")
        self.assertLess(self.full(), 10)
        self.run_it()
        self.run_it()
        self.assertEqual([m[0] for m in self.mails()], ["room"])

    def test_an_update_at_work_is_left_alone(self):
        self.fill("cache", 150)
        lock = subprocess.Popen(["flock", str(self.tmp / "lock"), "sleep", "60"])
        self.addCleanup(lambda: (lock.kill(), lock.wait()))
        time.sleep(0.5)
        script = (ROOM / "make_room.sh").read_text().replace("-w 300", "-w 1")
        (self.tmp / "quick.sh").write_text(script)
        r = subprocess.run(["bash", str(self.tmp / "quick.sh")], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.small / "cache").exists())
        self.assertIn("an update was running", self.mails()[0][2])

    def test_too_many_small_files_count_as_full(self):
        d = self.small / "cache"
        d.mkdir()
        free = int(subprocess.run(["df", "--output=iavail", self.small], capture_output=True, text=True, check=True).stdout.split()[1])
        for i in range(int(free * 0.8)):
            (d / str(i)).touch()
        self.assertLess(self.full(), 60)
        self.run_it()
        self.assertEqual(self.mails()[0][0], "warn")

    def test_the_pace_is_told(self):
        self.fill("cache", 130)
        self.state.mkdir()
        (self.state / "days").write_text("2026-01-01 %d %d\n" % (time.time() - 10 * 86400, 50 * MB))
        self.run_it()
        self.assertRegex(self.mails()[0][2], r"full in about \d+ days")

    def test_look_names_a_watch_that_stopped(self):
        self.state.mkdir()
        self.later(installed=5, looked=3)
        self.assertIn("it looked in the last hour: no", self.run_it("look", code=1))


@unittest.skipUnless(os.environ.get("ROKCT_COLD_S3") and os.geteuid() == 0, "no S3 service here")
class WithColdStorage(SmallDisk):
    def setUp(self):
        super().setUp()
        self.settings.write_text("COLD_MOVE=yes\n")
        self.env["COLD_RUNS"] = "1"

    def count(self):
        return json.loads(subprocess.run(["python3", str(ROOM / "cold.py"), "count"], env=self.env, capture_output=True, text=True, check=True).stdout)

    def nothing_lost(self, files):  # each one is on the disk or in cold storage, and all of those are there
        away = self.count()["away"]
        self.assertGreater(away, 0)
        self.assertEqual(sum(f.exists() for f in files) + away, len(files))
        subprocess.run(["python3", str(ROOM / "cold.py"), "check"], env=self.env, capture_output=True, check=True)

    test_files_stay_until_moving_is_switched_on_and_that_is_said = None

    def test_a_full_disk_moves_the_oldest_files_and_no_others(self):
        self.fill("cache", 10)
        old = self.fill("engine/artifacts/s", 80, days=900)
        papers = self.fill("hub/files/tenants/shop/private", 25, days=400)
        new = self.fill("engine/artifacts/s", 30, days=40)
        was = {f: f.read_bytes() for f in old}
        self.assertGreaterEqual(self.full(), 85)
        self.run_it()
        self.assertLessEqual(self.full(), 76)
        gone = [f for f in old if not f.exists()]
        self.assertTrue(gone and gone == old[:len(gone)])
        self.assertTrue(all(f.exists() for f in papers + new))
        kind, title, words = self.mails()[-1]
        self.assertEqual((kind, title), ("room", "The server made room on its disk"))
        self.assertIn("%d old photos and files moved to cold storage" % len(gone), words)
        self.assertIn("they still open", words)
        # and every one of them home again
        subprocess.run(["rm", "-rf", str(self.small / "hub")], check=True)
        r = subprocess.run(["python3", "-c", "import sys; sys.argv=['x','back','--apply']; sys.path.insert(0,%r); import cold; "
                            "cold.os.statvfs = lambda p: type('S', (), {'f_bavail': 1 << 40, 'f_frsize': 1}); cold.main()" % str(ROOM)],
                           env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(json.loads(r.stdout)["home"], len(gone), r.stderr)
        self.assertTrue(all(f.read_bytes() == data for f, data in was.items()))

    def test_a_disk_that_is_really_full_still_moves(self):
        self.fill("engine/artifacts/s", 140, days=900)
        with open(self.small / "rest", "wb", buffering=0) as f:  # nothing left over to write when it closes
            try:
                while True:
                    f.write(b"x" * 65536)
            except OSError:
                pass
        self.assertEqual(self.full(), 100)
        self.run_it()
        # not one byte for a marker: the files stay, and it is said
        if self.count()["away"] == 0:
            self.assertEqual(self.mails()[-1][0], "stuck")
        else:
            self.assertLess(self.full(), 100)

    def test_cold_storage_that_gives_no_answer(self):
        files = self.fill("engine/artifacts/s", 145, days=900)
        self.run_it(COLD_DUMB="1")
        self.assertIn("Cold storage gave no answer", self.mails()[-1][2])
        self.assertTrue(all(f.exists() for f in files))
        self.later(tried=2)
        self.run_it(COLD_ENDPOINT="http://127.0.0.1:9")
        self.assertTrue(all(f.exists() for f in files))

    def test_a_missing_file_is_found_by_the_weekly_look(self):
        self.fill("engine/artifacts/s", 145, days=900)
        self.run_it()
        self.assertGreater(self.count()["away"], 0)
        marker = json.loads(next((self.small / "engine/cold/s").iterdir()).read_text())
        subprocess.run(["python3", "-c", "import sys; sys.path.insert(0,%r); import cold; cold.Bucket().erase(%r)" % (str(ROOM), marker["object"])],
                       env=self.env, check=True)
        self.later(checked=24 * 8)
        self.run_it()
        self.assertEqual(self.mails()[-1][0], "missing")
        self.assertTrue(self.mails()[-1][2].startswith("1 of the old photos"))
        self.assertIn("a file is missing in cold storage: yes", self.run_it("look", code=1))


if __name__ == "__main__":
    unittest.main()
