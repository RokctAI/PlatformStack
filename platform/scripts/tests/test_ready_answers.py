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
"""The ready answers of the platform owner's businesses (scripts/ready_answers.sh, ready-answers.yml; Ray 2026-12-28).

The script's own Python runs here on a made-up hub: stand-ins for the few parts of the hub that it calls. The same Python was
run on the hub's real code (core and agent) before it went in. Every answer here is made up."""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "ready_answers.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "ready-answers.yml").read_text()
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'\n") + 6:TEXT.index("\nPY\n") + 1]
WORDS = "Bread nobody may read about"
GIVEN = {"acme": {"answers": {"primary_products": WORDS, "industry": "Bakery"}, "look_again": {"industry": WORDS}},
         "globex": {"answers": {"primary_products": "Doors"}, "look_again": {}}}


class Hub:
    """What each business holds, and which one the hub is in."""

    def __init__(self):
        self.key, self.rows = None, {"acme": {}, "globex": {}, "initech": {}}

    def modules(self, agent=True):
        @contextlib.contextmanager
        def use(key):
            before, self.key = self.key, key
            try:
                yield
            finally:
                self.key = before

        def bring(answers, look_again=None, save=True):
            print(answers)  # whatever the hub prints stays out of the log
            if save:
                self.rows[self.key].update(answers)
            return {"brought": sorted(answers), "answered": [], "blank": ["vision_statement"], "kept_out": ["key_suppliers"], "unknown": []}

        def back():
            gone, self.rows[self.key] = sorted(self.rows[self.key]), {}
            return gone

        mods = {"pulsar": types.ModuleType("pulsar")}
        for name, values in {"tenancy": dict(use=use), "tenant_hosts": dict(businesses=lambda s: sorted(self.rows)),
                             "http_api": dict(as_administrator=lambda reg: contextlib.nullcontext())}.items():
            mods["pulsar." + name] = types.ModuleType(name)
            mods["pulsar." + name].__dict__.update(values)
            setattr(mods["pulsar"], name, mods["pulsar." + name])
        mods["pulsar_sdk_cmds_agent_agent_cmds_ported"] = types.SimpleNamespace(
            **(dict(bring_ready_answers=bring, take_ready_answers_back=back) if agent else {}))
        return mods


class ReadyAnswers(unittest.TestCase):
    def setUp(self):
        self.hub, self.opened = Hub(), []
        self.job = {"__name__": "job"}
        exec(compile(SOURCE, "ready-answers", "exec"), self.job)

    def go(self, mode, given=GIVEN, agent=True, opens=None):
        out, err = io.StringIO(), io.StringIO()
        opens = opens or (lambda write: self.opened.append(write) or types.SimpleNamespace(store=self.hub))
        with mock.patch.dict(sys.modules, self.hub.modules(agent)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.job["main"](mode, io.StringIO(given if isinstance(given, str) else json.dumps(given)), opens)
        self.assertNotIn(WORDS, out.getvalue())  # the log is public
        return rc, out.getvalue()

    def test_look_changes_nothing(self):
        rc, said = self.go("look")
        self.assertEqual((rc, self.opened, self.hub.rows), (0, [False], Hub().rows), said)
        self.assertIn("acme: 2 ready answers, 1 of them to look at again\n", said)
        self.assertIn("acme: KEPT OUT, look at these by hand: key_suppliers\n", said)
        self.assertTrue(said.endswith("nothing changed, this only looked\n"))

    def test_bring_gives_each_business_its_own_and_take_back_is_the_way_back(self):
        rc, said = self.go("bring")
        self.assertEqual((rc, self.opened), (0, [False, True]), said)
        self.assertEqual(self.hub.rows, {"acme": GIVEN["acme"]["answers"], "globex": GIVEN["globex"]["answers"], "initech": {}})
        self.assertIn("globex: 1 wait for the owner now\n", said)
        rc, said = self.go("take-back")
        self.assertEqual((rc, self.hub.rows), (0, Hub().rows), said)
        self.assertIn("acme: 2 taken back\n", said)

    def test_what_is_not_as_expected_changes_nothing(self):
        for given, words in (("not json", "did not come as expected"), ({}, "did not come as expected"), ({"acme": {"answers": {"a": 1}}}, "did not come"),
                             ({"acme": {"answers": {}, "more": {}}}, "did not come"), (dict(GIVEN, other=GIVEN["acme"]), "1 of the businesses are not on the site")):
            rc, said = self.go("bring", given)
            self.assertEqual((rc, self.hub.rows), (1, Hub().rows), said)
            self.assertIn(words, said)
        rc, said = self.go("bring", agent=False)
        self.assertEqual((rc, said), (1, "stopped: the hub has no place for ready answers yet, it needs an update first; nothing changed\n"))
        self.assertNotIn(True, self.opened)

    def test_an_error_gives_its_kind_only(self):
        def broken(write):
            raise RuntimeError(WORDS)
        self.assertEqual(self.go("look", opens=broken), (1, "stopped (RuntimeError); nothing changed\n"))


class Script(unittest.TestCase):
    def run_it(self, *args, hold=False, switch=""):
        with tempfile.TemporaryDirectory() as tmp:
            fake = pathlib.Path(tmp, "docker")
            fake.write_text("#!/usr/bin/env bash\necho \"${@:1:7}|${*: -1}|$(cat)\"\n")
            fake.chmod(0o755)
            pathlib.Path(tmp, "state").write_text(switch)
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], READY_ROOT=tmp, READY_LOCK=tmp + "/lock", READY_SWITCH_STATE=tmp + "/state")
            holder = subprocess.Popen(["flock", tmp + "/lock", "sh", "-c", "echo held; sleep 30"], stdout=subprocess.PIPE) if hold else None
            if holder:
                holder.stdout.readline()
            r = subprocess.run(["bash", str(SCRIPT), *args], input="the answers", capture_output=True, text=True, env=env)
            if holder:
                holder.kill()
                holder.stdout.close()
                holder.wait()
            return r.returncode, r.stdout

    def test_it_runs_in_the_hub_with_one_action_and_the_answers_over_stdin(self):
        self.assertEqual(self.run_it("bring"), (0, "compose exec -T -u pulsar app python|bring|the answers\n"))
        self.assertEqual(self.run_it(), (0, "compose exec -T -u pulsar app python|look|the answers\n"))

    def test_it_refuses_before_anything(self):
        self.assertEqual(self.run_it("remove"), (2, ""))
        self.assertEqual(self.run_it("bring", "acme"), (2, ""))
        self.assertEqual(self.run_it("bring", hold=True), (2, ""))
        self.assertEqual(self.run_it("bring", switch="phase=running\n"), (2, ""))

    def test_the_workflow_is_by_hand_from_main_and_prints_no_answer(self):
        self.assertIn("default_transaction_read_only%3Don", SOURCE)
        self.assertIn("options: [look, bring, take-back]", WORKFLOW)
        self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", WORKFLOW)
        self.assertNotIn("push:", WORKFLOW)
        self.assertNotIn("upload-artifact", WORKFLOW)
        self.assertEqual(WORKFLOW.count("tools/ready_answers.py"), 1)  # only into the file that goes over stdin
        self.assertIn('tools/ready_answers.py >"$RUNNER_TEMP/ready.json" 2>/dev/null', WORKFLOW)


if __name__ == "__main__":
    unittest.main()
