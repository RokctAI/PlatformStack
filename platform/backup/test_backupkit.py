#!/usr/bin/env python3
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
# Split, manifest, verify and rotation helpers for platform/backup (stdlib only, no docker).
# Used by backup.sh, restore_test.sh and install.sh; tested by platform/scripts/tests/test_backup.py.
#
#   backupkit.py split <file>                  split a file into <=PART_BYTES parts, remove the original
#   backupkit.py manifest <folder> <date>      write <folder>/MANIFEST.json (sizes and sha256 of every file)
#   backupkit.py verify <folder>               re-hash everything in MANIFEST.json, exit 1 on any mismatch
#   backupkit.py assemble <folder> <name> <out> verify one file, then join its parts into <out>
#   backupkit.py rotate <repo_dir> [--apply]   list (or with --apply, delete) dated folders past retention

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
