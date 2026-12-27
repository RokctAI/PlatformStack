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
"""Cold storage for old photos and files (platform/room/cold.py), on made-up folders. With ROKCT_COLD_S3 (an S3 service's
address; user and key "tester") the whole way runs against that service too: room-check.yml starts one."""
import http.client
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve()
SCRIPT = HERE.parents[2] / "room" / "cold.py"
spec = importlib.util.spec_from_file_location("cold", SCRIPT)
cold = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cold)
YEAR = 365 * 86400
KB = 1024


class FakeBucket:
    def __init__(self):
        self.kept, self.down, self.spoil = {}, False, False

    def _up(self):
        if self.down:
            raise cold.Away("made up")

    def put(self, name, body):
        self._up()
        self.kept[name] = body

    def get(self, name):
        self._up()
        if name not in self.kept:
            raise cold.Missing()
        body = self.kept[name]
        return body[:-1] + bytes([body[-1] ^ 1]) if self.spoil else body

    def there(self, name):
        self._up()
        return name in self.kept

    def erase(self, name):
        self._up()
        self.kept.pop(name, None)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = pathlib.Path(tmp.name)
        self.hub, self.engine = self.top / "files", self.top / "data"
        for name, value in (("HUB", str(self.hub)), ("ENGINE", str(self.engine))):
            p = mock.patch.object(cold, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.bucket = self.a_bucket()

    def a_bucket(self):
        return FakeBucket()

    def file(self, path, data, age=YEAR):
        path = self.top / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (time.time() - age,) * 2)
        return path

    def move(self, want=1 << 40, apply=True):
        return cold.move(self.bucket, want, 180, 32 * KB, apply)

    def marker(self, path):
        return cold.marker_of((self.top / path).read_bytes())


class Moving(Case):
    def test_a_file_goes_and_comes_back_the_same(self):
        photo, bid = os.urandom(90 * KB), os.urandom(50 * KB)
        a = self.file("data/artifacts/space1/id1", photo)
        b = self.file("files/tenants/shop/private/bid.pdf", bid)
        os.chmod(b, 0o640)
        was = b.stat().st_mtime
        out = self.move()
        self.assertEqual((out["moved"], out["moved_bytes"], out["stopped"]), (2, 140 * KB, ""))
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(cold.fetch(self.bucket, self.marker("data/cold/space1/id1")), photo)
        self.assertEqual(cold.fetch(self.bucket, self.marker("files/tenants/shop/.cold/private/bid.pdf")), bid)
        self.assertEqual(cold.back(self.bucket, True)["home"], 2)
        self.assertEqual((a.read_bytes(), b.read_bytes()), (photo, bid))
        self.assertEqual((b.stat().st_mode & 0o777, round(b.stat().st_mtime)), (0o640, round(was)))
        self.assertEqual(list(cold.markers()), [])

    def test_only_old_private_files_worth_moving_and_the_oldest_first(self):
        big = b"x" * 40 * KB
        stay = [self.file("data/artifacts/s/new", big, age=100 * 86400), self.file("data/artifacts/s/small", b"x" * 100),
                self.file("files/tenants/shop/public/logo.png", big), self.file("files/exports/shop/copy.zip", big),
                self.file("data/home/sticks/one/work.txt", big), self.file("data/secrets/engine_secret", big),
                self.file("data/artifacts/s/id.sealing-1", big), self.file("files/tenants/.restore-1/private/x", big)]
        old, older = self.file("data/artifacts/s/old", big, YEAR), self.file("files/tenants/shop/private/older", big, 2 * YEAR)
        self.assertEqual(self.move(want=1)["moved"], 1)
        self.assertEqual((old.exists(), older.exists()), (True, False))
        self.move()
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in stay))

    def test_counting_changes_nothing(self):
        a = self.file("data/artifacts/s/a", b"x" * 40 * KB)
        out = self.move(apply=False)
        self.assertEqual((out["could"], out["moved"], a.exists(), self.bucket.kept), (1, 0, True, {}))

    def test_a_file_too_large_stays_and_is_counted(self):
        a = self.file("data/artifacts/s/a", b"x" * 40 * KB)
        with mock.patch.object(cold, "MAX_BYTES", 10 * KB):
            self.assertEqual(self.move()["too_large"], 1)
        self.assertTrue(a.exists())

    def test_nothing_goes_when_the_bucket_is_down_or_gives_something_else_back(self):
        files = [self.file("data/artifacts/s/%d" % i, os.urandom(40 * KB)) for i in range(5)]
        for fault in ("down", "spoil"):
            setattr(self.bucket, fault, True)
            out = self.move()
            setattr(self.bucket, fault, False)
            self.assertEqual((out["moved"], out["kept"]), (0, 3))
            self.assertTrue(out["stopped"])
            self.assertTrue(all(f.exists() for f in files))
            self.assertEqual((list(cold.markers()), self.bucket.kept), ([], {}))

    def test_a_file_changed_or_deleted_during_its_move_leaves_no_marker(self):
        for what in ("change", "delete"):
            a = self.file("data/artifacts/s/a", b"x" * 40 * KB)
            real = cold._write

            def meanwhile(path, data, like, mtime=None):
                real(path, data, like, mtime)
                a.write_bytes(b"new") if what == "change" else a.unlink()
            with mock.patch.object(cold, "_write", meanwhile):
                self.assertEqual(self.move()["moved"], 0)
            self.assertEqual((a.exists(), list(cold.markers()), self.bucket.kept), (what == "change", [], {}))

    def test_a_disk_without_room_for_the_marker_keeps_the_file(self):
        a = self.file("data/artifacts/s/a", b"x" * 40 * KB)
        with mock.patch.object(cold, "_write", side_effect=OSError(28, "No space left")):
            out = self.move()
        self.assertEqual((out["moved"], a.exists(), self.bucket.kept), (0, True, {}))
        self.assertIn("own disk", out["stopped"])

    def test_a_run_cut_off_before_the_file_went_is_finished_by_the_next(self):
        a = self.file("data/artifacts/s/a", b"x" * 40 * KB)
        with mock.patch.object(cold.os, "unlink", side_effect=KeyboardInterrupt), \
                mock.patch.object(cold, "_gone"), mock.patch.object(cold, "_try_erase"), self.assertRaises(KeyboardInterrupt):
            self.move()
        self.assertTrue(a.exists() and (self.top / "data/cold/s/a").exists())
        self.assertEqual(self.move()["moved"], 1)
        self.assertEqual((a.exists(), len(self.bucket.kept)), (False, 1))

    def test_the_bucket_sees_no_name_and_no_content(self):
        self.file("files/tenants/shop/private/salaries.pdf", b"secret words " * 4000)
        self.move()
        (name, body), = self.bucket.kept.items()
        self.assertRegex(name, r"^v1/[0-9a-f]{32}$")
        self.assertNotIn(b"secret", body)

    def test_one_business_marker_never_opens_the_other_ones_file(self):
        self.file("files/tenants/a/private/x", b"a" * 40 * KB)
        self.file("files/tenants/b/private/x", b"b" * 40 * KB)
        self.move()
        mine, theirs = self.marker("files/tenants/a/.cold/private/x"), self.marker("files/tenants/b/.cold/private/x")
        with self.assertRaises(cold.Wrong):
            cold.fetch(self.bucket, dict(mine, object=theirs["object"]))

    def test_back_leaves_what_the_bucket_does_not_give(self):
        self.file("data/artifacts/s/a", b"x" * 40 * KB)
        self.move()
        self.bucket.down = True
        self.assertEqual(cold.back(self.bucket, True)["not_now"], 1)
        self.assertEqual(len(list(cold.markers())), 1)


class Deleting(Case):
    def test_a_dropped_marker_erases_its_object_also_after_a_bad_minute(self):
        self.file("files/tenants/shop/private/x", b"x" * 40 * KB)
        self.file("files/tenants/other/private/x", b"x" * 40 * KB)
        self.move()
        drop = self.hub / "cold-drop"
        drop.mkdir()
        os.rename(self.hub / "tenants/shop/.cold", drop / "whole-business")
        self.bucket.down = True
        self.assertEqual(cold.sweep_drops(self.bucket), (0, 1))
        self.bucket.down = False
        self.assertEqual(cold.sweep_drops(self.bucket), (1, 0))
        self.assertEqual((len(self.bucket.kept), list(drop.iterdir())), (1, []))
        self.assertEqual(cold.fetch(self.bucket, self.marker("files/tenants/other/.cold/private/x")), b"x" * 40 * KB)


class Reading(Case):
    def setUp(self):
        super().setUp()
        self.file("data/artifacts/s/a", b"photo" * 10 * KB)
        self.move()
        self.raw = (self.top / "data/cold/s/a").read_bytes()
        handler = type("Handler", (cold.Service,), {"bucket": self.bucket})
        self.server = cold.http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        p = mock.patch.object(cold, "log")
        p.start()
        self.addCleanup(p.stop)

    def ask(self, body, path="/read", method="POST"):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        c.request(method, path, body)
        r = c.getresponse()
        return r.status, r.read()

    def test_the_service(self):
        self.assertEqual(self.ask(self.raw), (200, b"photo" * 10 * KB))
        self.assertEqual(self.ask(None, "/health", "GET")[0], 200)
        self.assertEqual(self.ask(b"x" * 5000)[0], 400)
        self.assertEqual(self.ask(json.dumps(dict(json.loads(self.raw), object="../x")))[0], 503)
        self.bucket.down = True
        self.assertEqual(self.ask(self.raw)[0], 503)
        self.bucket.down = False
        self.bucket.kept.clear()
        self.assertEqual(self.ask(self.raw)[0], 503)  # never "gone"


class Settings(Case):
    ENV = {"COLD_ENDPOINT": "https://bucket.example", "COLD_BUCKET": "b", "COLD_ACCESS_KEY": "a", "COLD_SECRET_KEY": "s"}

    def test_refusals(self):
        for change in ({"COLD_SECRET_KEY": ""}, {"COLD_ENDPOINT": "http://bucket.example"}):
            with self.assertRaises(SystemExit):
                cold.Bucket(dict(self.ENV, **change))
        for change in ({"COLD_AGE_DAYS": "1"}, {"COLD_AGE_DAYS": "a lot"}):
            with self.assertRaises(SystemExit):
                cold.main(["count"], dict(self.ENV, **change))


@unittest.skipUnless(os.environ.get("ROKCT_COLD_S3"), "no S3 service here")
class WithARealService(Moving, Deleting):
    """Every test above that a real service can take, and the command itself."""
    ENV = {"COLD_ENDPOINT": os.environ.get("ROKCT_COLD_S3", ""), "COLD_BUCKET": "sticks-cold", "COLD_ACCESS_KEY": "tester",
           "COLD_SECRET_KEY": "tester-secret", "COLD_REGION": "us-east-1", "COLD_PLAIN_HTTP": "for-a-test"}

    def a_bucket(self):
        real = cold.Bucket(self.ENV)

        class Watched(cold.Bucket):
            """The real one, with the faults of the made-up one."""
            def __init__(self, env):
                super().__init__(env)
                self.names, self.down, self.spoil = set(), False, False

            @property
            def kept(self):
                return {n: real.get(n) for n in self.names if real.there(n)}

            def _call(self, method, name, body=b""):
                if self.down:
                    raise cold.Away("made up")
                if method == "PUT":
                    self.names.add(name)
                body = super()._call(method, name, body)
                return body[:-1] + bytes([body[-1] ^ 1]) if self.spoil and method == "GET" else body
        return Watched(self.ENV)

    def run_it(self, *args, **env):
        return subprocess.run(["python3", str(SCRIPT), *args], capture_output=True, text=True, timeout=60, check=False,
                              env={**os.environ, **self.ENV, "COLD_HUB_ROOT": str(self.hub), "COLD_ENGINE_ROOT": str(self.engine), **env})

    def test_the_command(self):
        r = self.run_it("try")
        self.assertEqual((r.returncode, r.stdout), (0, "the bucket takes a file, gives it back and erases it\n"), r.stderr)
        self.file("data/artifacts/s/a", b"x" * 40 * KB)
        self.assertEqual(json.loads(self.run_it("move", "--bytes", "1").stdout)["moved"], 0)
        self.assertEqual(json.loads(self.run_it("move", "--bytes", "1", "--apply").stdout)["moved"], 1)
        self.assertEqual(json.loads(self.run_it("count").stdout)["away"], 1)
        self.assertEqual(json.loads(self.run_it("check").stdout), {"away": 1, "missing": 0})
        self.bucket.erase(self.marker("data/cold/s/a")["object"])
        r = self.run_it("check")
        self.assertEqual((r.returncode, json.loads(r.stdout)["missing"]), (1, 1))

    def test_wrong_settings_are_a_fault_and_not_a_lost_file(self):
        for wrong in ({"COLD_BUCKET": "not-there"}, {"COLD_SECRET_KEY": "wrong"}, {"COLD_ENDPOINT": "http://127.0.0.1:9"}):
            r = self.run_it("check", **wrong)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not usable", r.stderr)
            self.assertNotIn("missing", r.stdout)
            self.assertNotIn(self.ENV["COLD_SECRET_KEY"], r.stderr)


if __name__ == "__main__":
    unittest.main()
