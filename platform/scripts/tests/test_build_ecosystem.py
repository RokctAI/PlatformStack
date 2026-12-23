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

# Tests for build_ecosystem.sh, the one build (Ray 2026-12-23), on a made-up set of repos. No network, no docker.
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
WORKFLOWS = SCRIPTS.parents[1] / ".github" / "workflows"
REPOS = "core control pay corporate zones agent hardware productivity commerce designer Users plugins".split()


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.tmp / "src"
        for repo in REPOS + ["control_private", "rcore_private"]:
            (self.src / repo).mkdir(parents=True)
        self.put("core/pulsar/pulsar/app.py", "x = 1\n")
        self.put("core/pulsar/tests/test_app.py", "x = 1\n")
        self.put("core/base/pulsar/cmds.py", "base = 1\n")
        self.put("control/hub/pulsar/cmds.py", "hub = 1\n")
        self.put("pay/wallet/pulsar/cmds.py", "wallet = 1\n")
        self.put("pay/wallet/pulsar/cmds_tests/test_x.py", "x = 1\n")
        self.put("pay/wallet/frappe/old.py", "import frappe\n")
        self.put("plugins/plugins/mail/pulsar/cmds.py", "mail = 1\n")
        self.put("plugins/plugins/_template/pulsar/cmds.py", "no = 1\n")
        self.template("control", ["core/base", "control/hub"])
        self.template("rokctapp", ["core/base", "pay/wallet"])

    def put(self, path, text):
        f = self.src / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def template(self, name, sdks, leave_out=()):
        self.put(f"The-Rokct-Protocol/core/utils/pulsar/composer/{name}.json", json.dumps({"sdks": sdks, "leave_out": list(leave_out)}))

    def build(self, script="build_ecosystem.sh", **env):
        stage = Path(tempfile.mkdtemp(dir=self.tmp))
        base = {k: v for k, v in os.environ.items() if k not in ("FETCH", "GIT_TOKEN", "PRIVATE", "GITHUB_ACTIONS")}
        run = subprocess.run(["bash", str(SCRIPTS / script)], capture_output=True, text=True, cwd=self.tmp,
                             env={**base, "PULSAR_SRC": str(self.src), "PULSAR_STAGE_ONLY": str(stage), **env})
        self.log = run.stdout + run.stderr
        self.files = {str(f.relative_to(stage)): f.read_bytes() for f in stage.rglob("*") if f.is_file()}
        return run.returncode

    def test_apps_come_from_their_templates(self):
        self.assertEqual(self.build(), 0, self.log)
        self.assertIn("control (control.json): 2 SDKs: core/base control/hub", self.log)
        self.assertIn("rcore (rokctapp.json): 2 SDKs: core/base pay/wallet", self.log)
        self.assertNotIn("warning", self.log)
        self.assertEqual({f for f in self.files if f.endswith(".py")}, {
            "framework/pulsar/app.py", "sdk/core/base/pulsar/cmds.py", "sdk/control/hub/pulsar/cmds.py",
            "sdk/pay/wallet/pulsar/cmds.py", "plugins/plugins/mail/pulsar/cmds.py"})

    def test_a_named_sdk_that_is_missing_stops_the_build(self):
        self.template("control", ["core/base", "control/hub", "corporate/gone"])
        self.assertNotEqual(self.build(), 0)
        self.assertIn("asks for corporate/gone", self.log)

    def test_a_forgotten_sdk_goes_in_with_a_warning(self):
        self.put("zones/map/pulsar/cmds.py", "map = 1\n")
        self.assertEqual(self.build(), 0, self.log)
        self.assertIn("sdk/zones/map/pulsar/cmds.py", self.files)
        self.assertRegex(self.log, r"warning: in no template, built in all the same: zones/map\.")

    def test_leave_out_keeps_an_sdk_out(self):
        self.template("rokctapp", ["core/base", "pay/wallet"], leave_out=["pay/wallet"])
        self.assertEqual(self.build(), 0, self.log)
        self.assertIn("left out on purpose: pay/wallet", self.log)
        self.assertNotIn("sdk/pay/wallet/pulsar/cmds.py", self.files)

    def test_private_code_is_laid_over_and_never_named(self):
        self.put("control_private/control/hub/pulsar/cmds.py", "hub = 'secret-text'\n")
        self.put("rcore_private/pay/wallet/pulsar/hidden_rules.py", "y = 1\n")
        self.put("rcore_private/pay/wallet/pulsar/tests/test_hidden.py", "y = 1\n")
        self.assertEqual(self.build(), 0, self.log)
        self.assertEqual(self.files["sdk/control/hub/pulsar/cmds.py"], b"hub = 'secret-text'\n")
        self.assertIn("sdk/pay/wallet/pulsar/hidden_rules.py", self.files)
        self.assertIn("sdk/pay/wallet/pulsar/cmds.py", self.files)
        self.assertIn("control: 1 files", self.log)
        self.assertIn("rcore: 1 files", self.log)
        for word in ("secret-text", "hidden"):
            self.assertNotIn(word, self.log)

    def test_private_code_outside_a_pulsar_folder_stays_out(self):
        self.put("rcore_private/rcore/old_name.py", "import frappe\n")
        self.assertEqual(self.build(), 0, self.log)
        self.assertIn("rcore: 0 files", self.log)
        self.assertFalse([f for f in self.files if "old_name" in f])

    def test_private_code_on_frappe_stops_the_build_without_naming_it(self):
        self.put("rcore_private/pay/wallet/pulsar/hidden_rules.py", "from frappe import _\n")
        self.assertNotEqual(self.build(), 0)
        self.assertIn("the private code of rcore imports Frappe", self.log)
        self.assertNotIn("hidden_rules", self.log)

    def test_a_missing_private_repo_stops_the_build_unless_asked(self):
        (self.src / "rcore_private").rmdir()
        self.assertNotEqual(self.build(), 0)
        self.assertEqual(self.build(PRIVATE="0"), 0, self.log)
        self.assertIn("without the private code", self.log)

    def test_frappe_stops_the_build(self):
        self.put("pay/wallet/pulsar/late.py", "def f():\n    import frappe\n")
        self.assertNotEqual(self.build(), 0)
        self.assertIn("frappe import", self.log)

    def test_packages_that_the_sdks_ask_for_go_into_the_image(self):
        self.put("pay/wallet/pulsar/requirements.txt", "# why\nalpha==1.0\r\n\nbeta")
        self.put("control/hub/pulsar/requirements.txt", "alpha==1.0\ngamma>=2\n")
        self.put("plugins/plugins/mail/pulsar/requirements.txt", "delta\n")
        self.put("rcore_private/pay/wallet/pulsar/hidden.py", "y = 1\n")
        self.assertEqual(self.build(), 0, self.log)
        self.assertEqual(self.files["sdk-requirements.txt"], b"alpha==1.0\nbeta\ndelta\ngamma>=2\n")
        self.assertNotIn("alpha", self.log)
        text = (SCRIPTS.parent / "pulsar" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("-r /tmp/req/sdk-requirements.txt", text)

    def test_no_packages_asked_for_is_fine(self):
        self.assertEqual(self.build(), 0, self.log)
        self.assertEqual(self.files["sdk-requirements.txt"], b"")

    def test_an_old_stage_is_not_built_on(self):
        old = self.tmp / "old"
        old.mkdir()
        (old / "left.py").write_text("x = 1\n", encoding="utf-8")
        self.assertNotEqual(self.build(PULSAR_STAGE_ONLY=str(old)), 0)
        self.assertIn("is not empty", self.log)

    def origins(self, without=()):
        for repo in REPOS + ["The-Rokct-Protocol", "control_private", "rcore_private"]:
            if repo in without:
                continue
            git = ["git", "-C", str(self.src / repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run([*git, "commit", "-qm", "x", "--allow-empty"], check=True)
        return {"FETCH": "1", "GIT_TOKEN": "tok-12345", "ORG_URL": f"file://{self.src}", "PULSAR_SRC": str(self.tmp / "fetched")}

    def test_fetch_takes_every_repo_and_keeps_the_token_out_of_the_log(self):
        self.assertEqual(self.build(**self.origins()), 0, self.log)
        self.assertIn("sdk/pay/wallet/pulsar/cmds.py", self.files)
        self.assertNotIn("tok-12345", self.log)
        kept = [f for f in (self.tmp / "fetched").glob("*/.git/config") if "Authorization" in f.read_text(encoding="utf-8")]
        self.assertEqual(kept, [])

    def test_a_repo_that_can_not_be_fetched_stops_the_build(self):
        self.assertNotEqual(self.build(**self.origins(without=["pay"])), 0)
        self.assertIn("could not fetch pay", self.log)

    def test_a_private_repo_that_can_not_be_fetched_stops_the_build(self):
        self.assertNotEqual(self.build(**self.origins(without=["control_private"])), 0)
        self.assertIn("could not fetch the private code of control", self.log)

    def test_ci_builds_with_it(self):
        for name, times in (("build.yml", 2), ("pulsar-images-check.yml", 1)):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertEqual(text.count("docker-context/platform/scripts/build_ecosystem.sh"), times, name)
            self.assertNotIn("build_pulsar_images.sh", text, name)
            self.assertNotIn("pulsar-src/$r", text, name)


if __name__ == "__main__":
    unittest.main()
