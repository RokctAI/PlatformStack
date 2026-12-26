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

"""A server update is tried before it goes live, and its version number is saved (agent queue item 309).

From 14 to 26 December 2026 the lint pipeline was red over two false alarms. The try-out of each new hub waited for that
pipeline, so it was skipped without a word on 61 updates, and every one of those builds read "failed" though it was live.
Before that, the scanner's own log commit landed on the branch first and the version number could never be saved."""
import os
import pathlib
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
BUILD = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8-sig"))["jobs"]


def needs(job):
    found = BUILD[job].get("needs") or []
    return [found] if isinstance(found, str) else found


class TriedFirst(unittest.TestCase):
    def test_the_try_out_waits_for_the_images_only(self):
        self.assertEqual(needs("upgrade-test"), ["docker-release"])
        self.assertNotIn("if", BUILD["upgrade-test"])

    def test_nothing_goes_live_before_the_try_out(self):
        self.assertIn("upgrade-test", needs("deploy-master"))
        self.assertIn("needs.upgrade-test.result == 'success'", BUILD["deploy-master"]["if"])


class VersionSaved(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.at = pathlib.Path(folder.name)
        step = next(s for s in BUILD["bump-version"]["steps"] if s.get("name", "").startswith("Auto-Bump"))
        # From the commit on: what stands before it writes the numbers and asks GitHub.
        self.save = step["run"][step["run"].index("git config --global user.name"):]
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.at), "GITHUB_REF": "refs/heads/main",
                    "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.org",
                    "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example.org"}
        self.git(self.at, "init", "-q", "--bare", "-b", "main", "hub.git")
        self.git(self.at, "clone", "-q", "hub.git", "other")
        self.write(self.at / "other", "version.json", "2.5.1")
        self.write(self.at / "other", "build_state.json", "one")
        self.write(self.at / "other", "scan.log", "one")
        self.commit_and_push("first")
        # As actions/checkout does: the newest commit only.
        self.git(self.at, "clone", "-q", "--depth", "1", "file://%s/hub.git" % self.at, "build")
        self.write(self.at / "build", "version.json", "2.5.2")
        self.write(self.at / "build", "build_state.json", "two")

    def git(self, where, *args):
        return subprocess.run(["git", *args], cwd=where, env=self.env, check=True, capture_output=True, text=True).stdout

    def write(self, where, name, text):
        (where / name).write_text(text + "\n")

    def commit_and_push(self, words):
        self.git(self.at / "other", "add", "-A")
        self.git(self.at / "other", "commit", "-q", "-m", words)
        self.git(self.at / "other", "push", "-q", "origin", "HEAD:main")

    def run_save(self):
        return subprocess.run(["bash", "-e", "-c", self.save], cwd=self.at / "build", env=self.env,
                              capture_output=True, text=True, timeout=60)

    def on_main(self, name):
        return self.git(self.at / "hub.git", "show", "main:" + name).strip()

    def test_a_quiet_branch(self):
        done = self.run_save()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.on_main("version.json"), "2.5.2")

    def test_the_scanners_log_came_first(self):
        self.write(self.at / "other", "scan.log", "two")
        self.commit_and_push("docs: auto-heal API documentation and logs [skip ci]")
        done = self.run_save()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.on_main("version.json"), self.on_main("scan.log")), ("2.5.2", "two"))

    def test_somebody_elses_number_is_never_overwritten(self):
        self.write(self.at / "other", "version.json", "3.0.0")
        self.commit_and_push("another version")
        done = self.run_save()
        self.assertEqual(done.returncode, 1)
        self.assertIn("could not be saved", done.stdout)
        self.assertEqual(self.on_main("version.json"), "3.0.0")


if __name__ == "__main__":
    unittest.main()
