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
"""Monthly archive sweep (platform/archive/archivekit.py): what it picks, that a local copy goes only after the
stored copy checks out, restore, parts, and the switches that keep it off. Temp folders only; needs openssl."""
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "platform/archive"))
import archivekit  # noqa: E402

YEAR = 365 * 86400
OLD = time.time() - 400 * 86400


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.src = os.path.join(self.tmp, "src")
        self.store = os.path.join(self.tmp, "store")
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.src)
        os.environ["ARCHIVE_PASSPHRASE"] = "test-only-passphrase"

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, rel, data, mtime=OLD):
        p = os.path.join(self.src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        os.utime(p, (mtime, mtime))
        return p

    def sweep(self, apply=True, target=None, **kw):
        return archivekit.sweep([self.src], 365, target or "dir:" + self.store, apply=apply, work_root=self.work,
                                run="r1", **kw)


class Picks(Base):
    def test_only_files_older_than_the_age(self):
        old = self.put("a/old.pgdump", b"old")
        self.put("a/new.pgdump", b"new", mtime=time.time())
        os.symlink(old, os.path.join(self.src, "link"))
        self.assertEqual([f["path"] for f in archivekit.plan([self.src], 365)], [os.path.realpath(old)])

    def test_refuses_system_folders_and_their_parents(self):
        for bad in ["/", "/etc", "/var", "/var/lib/docker/volumes", "/usr/local"]:
            with self.subTest(folder=bad), self.assertRaises(SystemExit):
                archivekit.check_folders([bad])
        with self.assertRaises(SystemExit):
            archivekit.check_folders(["relative/path"])


class Sweep(Base):
    def test_dry_run_changes_nothing(self):
        p = self.put("old.txt", b"x" * 10)
        out = self.sweep(apply=False)
        self.assertEqual(len(out["files"]), 1)
        self.assertTrue(os.path.exists(p))
        self.assertFalse(os.path.exists(self.store))

    def test_moves_old_files_and_restores_them(self):
        a = self.put("x/a.pgdump", os.urandom(5000))
        b = self.put("b.log", b"hello")
        keep = self.put("today.log", b"keep", mtime=time.time())
        want = {a: open(a, "rb").read(), b: open(b, "rb").read()}
        out = self.sweep(part_bytes=1500)  # several parts
        self.assertEqual(sorted(out["removed"]), sorted([os.path.realpath(a), os.path.realpath(b)]))
        self.assertFalse(os.path.exists(a) or os.path.exists(b))
        self.assertTrue(os.path.exists(keep))
        target = archivekit.target_from("dir:" + self.store)
        self.assertGreater(len(target.manifest("r1")["parts"]), 1)
        dest = os.path.join(self.tmp, "restored")
        archivekit.restore(target, "r1", dest)
        for path, data in want.items():
            with open(os.path.join(dest, os.path.realpath(path).lstrip("/")), "rb") as f:
                self.assertEqual(f.read(), data)

    def test_stored_files_are_encrypted(self):
        self.put("secret.txt", b"customer-data-in-clear")
        self.sweep()
        for name in os.listdir(os.path.join(self.store, "runs", "r1")):
            with open(os.path.join(self.store, "runs", "r1", name), "rb") as f:
                if name != "MANIFEST.json":
                    self.assertNotIn(b"customer-data-in-clear", f.read())

    def test_nothing_removed_when_the_stored_copy_is_wrong(self):
        p = self.put("old.txt", b"precious")

        class Broken(archivekit.DirTarget):
            def fetch(self, run, name, dest):
                with open(dest, "wb") as f:
                    f.write(b"corrupt")

        with mock.patch.object(archivekit, "target_from", return_value=Broken(self.store)):
            with self.assertRaises(SystemExit):
                self.sweep()
        self.assertTrue(os.path.exists(p))

    def test_file_changed_after_packing_is_kept(self):
        p = self.put("old.txt", b"one")
        f = archivekit.plan([self.src], 365)[0]
        f["sha256"] = "0" * 64  # what was archived differs from what is on disk now
        removed, kept = archivekit.remove_originals([f])
        self.assertEqual((removed, kept), ([], [os.path.realpath(p)]))
        self.assertTrue(os.path.exists(p))

    def test_no_passphrase_no_run(self):
        self.put("old.txt", b"x")
        del os.environ["ARCHIVE_PASSPHRASE"]
        with self.assertRaises(SystemExit):
            self.sweep()


class Targets(unittest.TestCase):
    def test_bucket_target_is_one_setting_but_not_built_yet(self):
        with self.assertRaises(SystemExit) as e:
            archivekit.target_from("s3://bucket/prefix")
        self.assertIn("not built yet", str(e.exception))

    def test_github_download_link_gets_no_token(self):
        t = archivekit.GitHubTarget("RokctAI/platform-archive", token="tok-123")
        redirect = mock.Mock()
        redirect.getcode.return_value = 302
        redirect.headers = {"Location": "https://objects.example/signed"}
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["headers"] = dict(req.header_items())
            import io
            return io.BytesIO(b"data")

        with mock.patch.object(t, "_asset", return_value={"id": 7}), \
                mock.patch.object(t, "_req", return_value=redirect), \
                mock.patch.object(archivekit.urllib.request, "urlopen", fake_urlopen), \
                tempfile.TemporaryDirectory() as d:
            t.fetch("r1", "bundle.tar.enc.part000", os.path.join(d, "out"))
        self.assertNotIn("Authorization", seen["headers"])


class Install(unittest.TestCase):
    def test_off_unless_enabled(self):
        text = (ROOT / "platform/archive/install.sh").read_text()
        self.assertIn('"$(env_value ARCHIVE_ENABLED)" != yes', text)
        self.assertLess(text.index("ARCHIVE_ENABLED)\" != yes"), text.index("systemctl enable --now rokct-archive"))


if __name__ == "__main__":
    unittest.main()
