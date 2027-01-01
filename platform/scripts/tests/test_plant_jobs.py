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
"""The plant's maintenance jobs on the platform owner's own list (scripts/plant_jobs.sh, plant-jobs.yml; Ray 2026-12-28).

The script's own Python runs here on a made-up hub: stand-ins for the few parts of the hub that it calls. The same Python was
run on the hub's real code (core, productivity and commerce) before it went in. Every name here is made up."""
import contextlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "plant_jobs.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "plant-jobs.yml").read_text()
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'\n") + 6:TEXT.index("\nPY\n") + 1]
OWNER = "Owner@example.test"
WORDS = "words nobody may read"
JOBS = '''
import hub
import datetime, types
fx = types.SimpleNamespace(get_datetime=datetime.datetime.fromisoformat, get_doc=lambda kind, name: next(t for t in hub.tasks if t["name"] == name),
    get_all=lambda kind, filters, fields: [t for t in hub.tasks if t["owner"] == filters["owner"]])
_name, _begun = str.casefold, lambda doc: any(row.get("is_done") for row in doc.get("subtasks") or [])
_due = lambda days, replaced_on: datetime.datetime(2027, 1, 2, 8)
JOBS = {"softener": ("Softener", (), "Weekly", None, None), "megachar": ("Megachar", (), "Weekly", None, None)}
def bring_plant_jobs(user, replaced_on=None, save=True):
    print("%s")
    have = [t["subject"] for t in hub.tasks if t["owner"] == user]
    new = [k for k, j in JOBS.items() if j[0] not in have]
    if save:
        hub.tasks += [{"name": user + k, "owner": user, "subject": JOBS[k][0], "status": "Open"} for k in new]
        hub.after()
    return {"added": new, "filled": [], "there": [k for k in JOBS if k not in new]}
def take_plant_jobs_back(user):
    gone = [t for t in hub.tasks if t["owner"] == user]
    hub.tasks[:] = [t for t in hub.tasks if t["owner"] != user]
    return [t["subject"] for t in gone]
''' % WORDS


class Made(unittest.TestCase):
    def setUp(self):
        self.tasks = [{"name": "T1", "owner": "somebody@example.test", "subject": "Softener", "status": "Open"}]
        self.users = [{"name": OWNER, "enabled": 1}]
        self.opened, self.after = [], lambda: None
        self.job = {"__name__": "job"}
        exec(compile(SOURCE, "plant-jobs", "exec"), self.job)

    def hub(self):
        mods = {"pulsar": types.ModuleType("pulsar"), "hub": types.SimpleNamespace(tasks=self.tasks, after=self.after)}
        ctx = types.SimpleNamespace(user=None)
        mine = lambda limit: {"tasks": [dict(t, subtasks=[{"duration_seconds": 60}, {}]) for t in self.tasks if t["owner"] == ctx.user]}
        for name, values in {
            "tenancy": dict(use=lambda key: contextlib.nullcontext()),
            "platform_workspaces": dict(own_admin=lambda: OWNER.lower(), is_admin=lambda store, who: True, home=lambda: "home"),
            "http_api": dict(USER_DOCTYPE="User", _ctx=ctx, WHITELIST={self.job["LIST"]: {"fn": mine}}, as_administrator=lambda reg: contextlib.nullcontext()),
        }.items():
            mods["pulsar." + name] = types.ModuleType(name)
            mods["pulsar." + name].__dict__.update(values)
            setattr(mods["pulsar"], name, mods["pulsar." + name])
        return mods

    def go(self, mode, jobs=JOBS, opens=None):
        out, err = io.StringIO(), io.StringIO()
        store = types.SimpleNamespace(own_rows_of=lambda kind: [dict(r) for r in (self.users if kind == "User" else self.tasks)])
        opens = opens or (lambda write: self.opened.append(write) or types.SimpleNamespace(store=store))
        with mock.patch.dict(sys.modules, self.hub()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.job["main"](mode, io.StringIO(jobs), opens)
        for word in (WORDS, "@", OWNER):  # the log is public
            self.assertNotIn(word, out.getvalue())
        return rc, out.getvalue()


class PlantJobs(Made):
    def test_look_changes_nothing(self):
        rc, said = self.go("look")
        self.assertEqual((rc, self.opened, len(self.tasks)), (0, [False], 1), said)
        self.assertIn("2 would be new on his list: softener, megachar\n", said)
        self.assertTrue(said.endswith("nothing changed, this only looked\n"))

    def test_look_says_how_each_weekly_job_stands(self):
        mine = {"owner": OWNER.lower(), "subject": "Softener"}
        self.tasks += [dict(mine, name="T2", status="Completed"),
                       dict(mine, name="T3", status="Open", recurrence="Weekly", exp_end_date="2027-01-09 08:00:00", subtasks=[{"kind": "plain", "is_done": 1}]),
                       dict(mine, name="T4", subject="Megachar", status="Open", recurrence="Weekly", exp_end_date="2027-01-02 08:00:00", subtasks=[{"kind": "reading"}])]
        rc, said = self.go("look")
        self.assertEqual(rc, 0, said)
        self.assertIn("softener: this Saturday at 8: no, has a day: yes, comes back: yes, reading boxes: no, begun: yes, rounds done: 1\n", said)
        self.assertIn("megachar: this Saturday at 8: yes, has a day: yes, comes back: yes, reading boxes: yes, begun: no, rounds done: 0\n", said)

    def test_bring_twice_makes_no_second_and_take_back_is_the_way_back(self):
        rc, said = self.go("bring")
        self.assertEqual((rc, self.opened, len(self.tasks)), (0, [False, True], 3), said)
        self.assertIn("the app shows him 2 of them, 2 steps with a timer; everybody else's tasks are as before: yes\n", said)
        self.assertEqual({t["owner"] for t in self.tasks[1:]}, {OWNER.lower()})
        self.assertIn("done: 0 new, 0 completed, 2 as they were\n", self.go("bring")[1])
        self.assertIn("done: 2 taken back\n", self.go("take-back")[1])
        self.assertEqual([t["name"] for t in self.tasks], ["T1"])

    def test_somebody_elses_task_changed_ends_red(self):
        self.after = lambda: self.tasks[0].update(status="Completed")
        rc, said = self.go("bring")
        self.assertEqual(rc, 1)
        self.assertIn("as before: no\n", said)

    def test_what_is_not_as_expected_changes_nothing(self):
        self.assertEqual(self.go("bring", jobs="JOBS = {}"), (1, "stopped: the jobs did not come as expected; nothing changed\n"))
        self.users = []
        self.assertEqual(self.go("bring"), (1, "stopped: his account in Sticks Platforms was not found; nothing changed\n"))
        self.assertNotIn(True, self.opened)

    def test_an_error_gives_its_kind_only(self):
        def broken(write):
            raise RuntimeError(WORDS)
        self.assertEqual(self.go("look", opens=broken), (1, "stopped (RuntimeError); nothing changed\n"))


MOVES = JOBS + '''
def _mine(user):
    return [t for t in hub.tasks if t["owner"] == user and t.get("place", "home") == hub.place[-1]]
def open_plant_jobs(user):
    return [{"key": k, "doc": dict(t)} for k, j in JOBS.items() for t in _mine(user) if t["subject"] == j[0]]
def take_in(user, jobs):
    have = [j["key"] for j in open_plant_jobs(user)]
    hub.tasks += [dict(j["doc"], name=j["doc"]["name"] + "+", owner=user, place=hub.place[-1]) for j in jobs if j["key"] not in have]
    hub.after()
    return jobs
def let_go(user, jobs):
    gone = [t for t in _mine(user) if t["subject"] in [JOBS[j["key"]][0] for j in jobs]]
    hub.tasks[:] = [t for t in hub.tasks if t not in gone]
    return gone
def bring_recipes(user, save=True):
    new = [] if any(t["subject"] == "Batch" for t in _mine(user)) else ["batch"]
    if save:
        hub.tasks += [{"name": "B", "owner": user, "subject": "Batch", "status": "Open", "place": hub.place[-1]} for _ in new]
    return {"added": new, "there": [] if new else ["batch"]}
'''


class Moves(Made):
    """To Helios and back. The made-up hub knows two businesses here, each with its own tasks."""
    def setUp(self):
        super().setUp()
        self.place, self.companies = ["home"], [{"name": "h1", "company": "Helios Foundry"}, {"name": "x1", "company": "Other"}]
        self.his, self.role = ["home", "h1"], "Owner"
        self.tasks += [{"name": "S", "owner": OWNER.lower(), "subject": "Softener", "status": "Open", "place": "home", "subtasks": [{"is_done": 1}]},
                       {"name": "M", "owner": OWNER.lower(), "subject": "Megachar", "status": "Open", "place": "home"}]

    def hub(self):
        @contextlib.contextmanager
        def use(key):
            self.place.append(key)
            yield
            self.place.pop()
        mods = super().hub()
        mods["hub"].place = self.place
        for name, values in {"tenancy": dict(use=use, PLATFORM="platform"), "tenant_hosts": dict(BUSINESS_DOCTYPE="Business"),
                             "stick_access": dict(OWNER_ROLE="Owner"), "platform_workspaces": dict(businesses_of=lambda store, who: self.his)}.items():
            mod = mods.setdefault("pulsar." + name, types.ModuleType(name))
            mod.__dict__.update(values)
            setattr(mods["pulsar"], name, mod)
        return mods

    def go(self, mode, jobs=MOVES, opens=None):
        def rows(kind):
            return [dict(u, roles=[self.role]) for u in self.users] if kind == "User" else [dict(t) for t in self.tasks if t.get("place", "home") == self.place[-1]]
        store = types.SimpleNamespace(own_rows_of=rows, rows_of=lambda kind: self.companies)
        return super().go(mode, jobs, opens or (lambda write: self.opened.append(write) or types.SimpleNamespace(store=store)))

    def at(self, place):
        return sorted(t["subject"] for t in self.tasks if t["owner"] == OWNER.lower() and t.get("place", "home") == place)

    def test_the_look_only_looks(self):
        rc, said = self.go("helios-look")
        self.assertEqual((rc, self.opened, said), (0, [False], "2 stand open in Sticks Platforms: softener, megachar\n0 stand open in Helios\n"))

    def test_to_helios_whole_once_and_back(self):
        rc, said = self.go("to-helios")
        self.assertEqual((rc, self.at("home"), self.at("h1")), (0, [], ["Megachar", "Softener"]), said)
        self.assertIn("done: 2 moved; 2 stand open in Helios now: softener, megachar\n0 left in Sticks Platforms; everybody else's tasks are as before: yes\n", said)
        self.assertIn([{"is_done": 1}], [t.get("subtasks") for t in self.tasks if t.get("place") == "h1"])
        self.assertIn("done: 0 moved; 2 stand open in Helios now", self.go("to-helios")[1])
        self.assertEqual(self.go("from-helios")[0], 0)
        self.assertEqual((self.at("home"), self.at("h1"), self.tasks[0]["name"]), (["Megachar", "Softener"], [], "T1"))

    def test_the_recipes_once(self):
        self.assertEqual(self.go("recipes-look"), (0, "1 would be new on his list in Helios, 0 there already\n"))
        self.assertEqual(self.opened, [False])
        self.assertIn("done: 1 new; everybody else's tasks are as before: yes\n", self.go("recipes")[1])
        self.assertIn("done: 0 new", self.go("recipes")[1])
        self.assertEqual(self.at("h1"), ["Batch"])

    def test_somebody_elses_task_changed_on_the_move_ends_red(self):
        self.after = lambda: self.tasks[0].update(status="Completed")
        rc, said = self.go("to-helios")
        self.assertEqual(rc, 1)
        self.assertIn("as before: no\n", said)

    def test_only_one_helios_of_his_own_with_him_as_owner(self):
        self.role = "Clerk"
        self.assertEqual(self.go("to-helios"), (1, "stopped: he is not an owner of Helios; nothing changed\n"))
        self.role, one = "Owner", "stopped: one Helios among his own businesses was expected; nothing changed\n"
        self.his = ["home"]
        self.assertEqual(self.go("to-helios"), (1, one))
        self.his = ["home", "h1", "h2"]
        self.companies.append({"name": "h2", "company": "Helios Two"})
        self.assertEqual(self.go("to-helios"), (1, one))
        self.assertEqual(self.go("to-helios", jobs=JOBS)[0], 1)  # jobs from before the move was written
        self.assertNotIn(True, self.opened)


class Script(unittest.TestCase):
    def run_it(self, *args, hold=False, switch=""):
        with tempfile.TemporaryDirectory() as tmp:
            fake = pathlib.Path(tmp, "docker")
            fake.write_text("#!/usr/bin/env bash\necho \"${@:1:7}|${*: -1}|$(cat)\"\n")
            fake.chmod(0o755)
            pathlib.Path(tmp, "state").write_text(switch)
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], PLANT_ROOT=tmp, PLANT_LOCK=tmp + "/lock", PLANT_SWITCH_STATE=tmp + "/state")
            holder = subprocess.Popen(["flock", tmp + "/lock", "sh", "-c", "echo held; sleep 30"], stdout=subprocess.PIPE) if hold else None
            if holder:
                holder.stdout.readline()
            r = subprocess.run(["bash", str(SCRIPT), *args], input="the jobs", capture_output=True, text=True, env=env)
            if holder:
                holder.kill()
                holder.stdout.close()
                holder.wait()
            return r.returncode, r.stdout

    def test_it_runs_in_the_hub_with_one_action_and_the_jobs_over_stdin(self):
        self.assertEqual(self.run_it("bring"), (0, "compose exec -T -u pulsar app python|bring|the jobs\n"))
        self.assertEqual(self.run_it(), (0, "compose exec -T -u pulsar app python|look|the jobs\n"))

    def test_it_refuses_before_anything(self):
        for args, more in ((("remove",), {}), (("bring", "x"), {}), (("bring",), {"hold": True}), (("bring",), {"switch": "phase=running\n"})):
            self.assertEqual(self.run_it(*args, **more), (2, ""))

    def test_the_workflow_is_by_hand_from_main_and_its_first_look_cannot_write(self):
        self.assertIn("default_transaction_read_only%3Don", SOURCE)
        self.assertIn("options: [look, bring, take-back, helios-look, to-helios, from-helios, recipes-look, recipes]", WORKFLOW)
        self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", WORKFLOW)
        self.assertNotIn("push:", WORKFLOW)
        self.assertNotIn("upload-artifact", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
