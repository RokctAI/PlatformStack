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
"""VPS backup helpers (platform/backup/backupkit.py): split into parts, manifest and verify, reassemble, and the
retention rule (7 daily + 4 Sunday folders). Runs on temp files only; no docker."""
import datetime
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "platform/backup"))
import backupkit  # noqa: E402


class SplitAndManifest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _read(path):
        with open(path, "rb") as f:
            return f.read()

    def _write(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_small_file_is_not_split(self):
        path = self._write("small.enc", b"x" * 100)
        self.assertEqual(backupkit.split_file(path, part_bytes=100), [path])
        self.assertTrue(os.path.exists(path))

    def test_large_file_splits_and_reassembles(self):
        data = bytes(range(256)) * 10  # 2560 bytes
        path = self._write("big.enc", data)
        parts = backupkit.split_file(path, part_bytes=1000)
        self.assertEqual(len(parts), 3)
        self.assertFalse(os.path.exists(path), "original is removed after a split")
        self.assertEqual([os.path.getsize(p) for p in parts], [1000, 1000, 560])
        joined = b"".join(self._read(p) for p in parts)
        self.assertEqual(joined, data)

    def test_default_part_size_is_under_github_limit(self):
        self.assertLessEqual(backupkit.PART_BYTES, 90 * 1000 * 1000)

    def test_manifest_verify_and_assemble_roundtrip(self):
        folder = os.path.join(self.dir, "2026-12-13")
        os.mkdir(folder)
        whole = bytes(i % 251 for i in range(5000))
        with open(os.path.join(folder, "hub-db-p_platform_x.pgdump.enc"), "wb") as f:
            f.write(whole)
        with open(os.path.join(folder, "hub-files.tar.enc"), "wb") as f:
            f.write(b"small")
        for f in list(os.listdir(folder)):
            backupkit.split_file(os.path.join(folder, f), part_bytes=2000)
        backupkit.write_manifest(folder, "2026-12-13")
        self.assertEqual(backupkit.verify_folder(folder), [])
        out = os.path.join(self.dir, "out.enc")
        backupkit.assemble(folder, "hub-db-p_platform_x.pgdump.enc", out)
        self.assertEqual(self._read(out), whole)

    def test_verify_detects_corruption_and_unlisted_files(self):
        folder = os.path.join(self.dir, "2026-12-12")
        os.mkdir(folder)
        p = os.path.join(folder, "a.enc")
        with open(p, "wb") as f:
            f.write(b"hello world")
        backupkit.write_manifest(folder, "2026-12-12")
        with open(p, "r+b") as f:
            f.write(b"J")
        problems = backupkit.verify_folder(folder)
        self.assertTrue(any("mismatch a.enc" in x for x in problems), problems)
        with open(os.path.join(folder, "stray.enc"), "wb") as f:
            f.write(b"x")
        self.assertTrue(any("stray.enc" in x for x in backupkit.verify_folder(folder)))


class Rotation(unittest.TestCase):
    def test_keeps_seven_daily_and_four_sundays(self):
        today = datetime.date(2026, 12, 13)
        names = [(today - datetime.timedelta(days=i)).isoformat() for i in range(120)]
        doomed = set(backupkit.folders_to_delete(names))
        kept = set(names) - doomed
        newest7 = names[:7]
        self.assertTrue(set(newest7) <= kept)
        older = [n for n in names[7:] if datetime.date.fromisoformat(n).isoweekday() == 7]
        self.assertEqual(len(kept - set(newest7)), 4)
        self.assertEqual(kept - set(newest7), set(older[:4]))
        self.assertEqual(len(kept), 11)

    def test_ignores_non_date_names(self):
        names = ["2026-12-13", "not-a-folder", "2026-13-45", "MANIFEST.json"]
        self.assertEqual(backupkit.folders_to_delete(names), [])

    def test_few_folders_delete_nothing(self):
        names = ["2026-12-10", "2026-12-11", "2026-12-12"]
        self.assertEqual(backupkit.folders_to_delete(names), [])


if __name__ == "__main__":
    unittest.main()
