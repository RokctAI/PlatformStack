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

# Tests for the build's engine pin fingerprint (Ray 2026-12-19: moving the upstream release alone rebuilds the engine,
# and neither the release nor the app repo name is printed). Runs the step's own script from build.yml with a stand-in gh.
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "build.yml"

FAKE_GH = """#!/bin/sh
# gh api <path> ...: answers the env file and the app's version.json from files in $FAKE_DIR
case "$2" in
*Occultation/contents/.env/production.env) cat "$FAKE_DIR/production.env" ;;
*/contents/version.json)
  if [ -f "$FAKE_DIR/version.json" ]; then cat "$FAKE_DIR/version.json"; else echo "gh: Not Found ($2)" >&2; exit 1; fi ;;
*) echo "unexpected $2" >&2; exit 1 ;;
esac
"""


def steps():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    for job in jobs.values():
        for step in job.get("steps", []):
            yield step


def step(name):
    for s in steps():
        if s.get("name") == name:
            return s
    raise AssertionError(f"no step named {name!r}")


class EnginePinFingerprint(unittest.TestCase):
    def run_step(self, app_repo="secretapp", pin="v9.8.7", token="tok-1", with_version=True):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "bin").mkdir()
        gh = tmp / "bin" / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        (tmp / "production.env").write_text(f"OTHER=1\r\nSTICKS_APP_REPO={app_repo}\r\n" if app_repo else "OTHER=1\n")
        if with_version:
            (tmp / "version.json").write_text('{"upstream": "%s", "version": "1.2.3"}' % pin)
        out = tmp / "output"
        out.touch()
        env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ['PATH']}", FAKE_DIR=str(tmp), GIT_TOKEN=token,
                   STICKS_SERVER_REF="abcdef0123456789",
                   GITHUB_REPOSITORY="Owner/PlatformStack", RUNNER_TEMP=str(tmp), GITHUB_OUTPUT=str(out))
        script = step("Fingerprint the engine's upstream pin")["run"]
        p = subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=env, capture_output=True, text=True)
        key = dict(line.split("=", 1) for line in out.read_text().splitlines()).get("key")
        name_file = tmp / "sticks-app-repo"
        return p, key, (name_file.read_text() if name_file.exists() else None), name_file

    def test_key_is_a_short_fingerprint_that_prints_nothing(self):
        p, key, name, name_file = self.run_step()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(key, r"^[0-9a-f]{16}$")
        self.assertEqual(name, "secretapp")
        self.assertEqual(name_file.stat().st_mode & 0o777, 0o600)
        printed = p.stdout + p.stderr
        self.assertNotIn("secretapp", printed)
        self.assertNotIn("9.8.7", printed.replace("::add-mask::v9.8.7", ""))
        self.assertNotIn("secretapp", key)

    def test_moving_the_release_alone_changes_the_key(self):
        _, a, _, _ = self.run_step(pin="v1.0.0")
        _, b, _, _ = self.run_step(pin="v1.0.0")
        _, c, _, _ = self.run_step(pin="v1.0.1")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_key_cannot_be_worked_out_without_the_token(self):
        _, a, _, _ = self.run_step(token="tok-1")
        _, b, _, _ = self.run_step(token="tok-2")
        self.assertNotEqual(a, b)

    def test_missing_name_or_release_stops_without_printing_them(self):
        p, key, _, _ = self.run_step(app_repo="")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("STICKS_APP_REPO is not set", p.stdout)
        self.assertIsNone(key)
        for kwargs in ({"with_version": False}, {"pin": "main"}):
            p, key, _, _ = self.run_step(**kwargs)
            self.assertNotEqual(p.returncode, 0)
            self.assertIsNone(key)
            self.assertNotIn("secretapp", p.stdout + p.stderr)
            self.assertIn("could not be read", p.stdout)

    def test_kept_build_and_build_use_the_fingerprint_and_the_file(self):
        script = step("Fingerprint the engine's upstream pin")["run"]
        self.assertIn('sticks-engine:kept-${STICKS_SERVER_REF:0:12}-$fp', script)
        kept = "${{ steps.engine_pin.outputs.kept }}"
        self.assertEqual(step("Fetch the kept engine build")["env"]["KEPT"], kept)
        self.assertEqual(step("Keep the engine build")["env"]["KEPT"], kept)
        self.assertEqual(step("Build Sticks engine (pinned)")["env"]["STICKS_SERVER_REF"],
                         "${{ steps.engine_pin.outputs.ref }}")
        build = step("Build Sticks engine (pinned)")["run"]
        self.assertIn('STICKS_APP_REPO=$(cat "$RUNNER_TEMP/sticks-app-repo")', build)
        self.assertNotIn("Occultation", build)
        text = WORKFLOW.read_text()
        self.assertNotRegex(text, r"STICKS_APP_REPO=.*GITHUB_ENV")
        self.assertIsNone(re.search(r"v0\.\d+\.\d+", text))


if __name__ == "__main__":
    unittest.main()
