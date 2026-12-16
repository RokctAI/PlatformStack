import os
import tempfile
import unittest

import backupkit


class InsideTest(unittest.TestCase):
    def test_accepts_a_name_in_the_folder(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(
                backupkit._inside(d, "db.dump.part1"),
                os.path.join(os.path.realpath(d), "db.dump.part1"),
            )

    def test_refuses_parent_and_absolute_names(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in ["../secret", "a/../../secret", "/etc/passwd", ".", ""]:
                with self.subTest(name=bad):
                    with self.assertRaises(ValueError):
                        backupkit._inside(d, bad)


class FoldersToDeleteTest(unittest.TestCase):
    def test_keeps_newest_daily_and_ignores_other_names(self):
        names = ["2026-12-14", "2026-12-15", "2026-12-16", "notes", "MANIFEST.json"]
        self.assertEqual(backupkit.folders_to_delete(names, daily=2, weekly=0), ["2026-12-14"])


if __name__ == "__main__":
    unittest.main()
