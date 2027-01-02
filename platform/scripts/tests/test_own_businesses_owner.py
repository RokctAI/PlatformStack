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
"""Ray as an owner of his own three businesses (scripts/own_businesses_owner.sh, own-businesses-owner.yml; Ray 2026-12-26).

The script's own Python runs here on a made-up hub: stand-ins for the few parts of the hub that it calls. The same Python
was run on the hub's real code (core) before it went in."""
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
SCRIPT = HERE.parent / "own_businesses_owner.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]
KEYS = ("supacharge", "cortex", "polaris")
RAY = "ray@platform.example"
OWNER, ADMIN = "Sticks Owner", "Business Admin"


class Store:
    """The people of each business, and which business the hub is in."""

    def __init__(self):
        self.key, self.log, self.ended = None, [], []
        self.people = {k: {"hello@%s.example" % k: {"name": "hello@%s.example" % k, "enabled": 1, "roles": [ADMIN, OWNER]},
                           "clerk@%s.example" % k: {"name": "clerk@%s.example" % k, "enabled": 1, "roles": ["Sticks Member"]}}
                       for k in KEYS + ("acme",)}
        for k in KEYS:
            self.people[k][RAY] = {"name": RAY, "enabled": 1, "platform_admin": 1, "roles": [ADMIN], "password_hash": "x"}

    def own_rows_of(self, _doctype):
        return list(self.people[self.key].values())


def hub(store):
    """The parts of the hub's code that the script calls, by their real names."""
    @contextlib.contextmanager
    def use(key):
        before, store.key = store.key, key
        try:
            yield
        finally:
            store.key = before

    class StoreUsers:
        def __init__(self, s):
            self.s = s

        def roles(self, name):
            return set(self.s.people[self.s.key][name]["roles"])

        def set_user(self, name, roles):
            self.s.people[self.s.key][name] = dict(self.s.people[self.s.key][name], roles=sorted(roles), modified="now")

    def make_owner(s, key, name):
        with use(key):
            StoreUsers(s).set_user(name, StoreUsers(s).roles(name) | {ADMIN, OWNER})

    def place_role(row):
        return OWNER if OWNER in row["roles"] else "Sticks Admin"

    parts = {
        "tenancy": dict(use=use),
        "tenant_hosts": dict(businesses=lambda s: sorted(s.people)),
        "platform_workspaces": dict(own_admin=lambda: RAY, is_admin=lambda s, a: a == RAY, MEMBER_FLAG="platform_admin",
                                    businesses_of=lambda s, a: list(KEYS), _log=lambda s, *a: s.log.append(a)),
        "stick_access": dict(OWNER_ROLE=OWNER),
        "business_admin": dict(ROLE=ADMIN),
        "engine_registration": dict(place_role=place_role),
        "engine_spaces": dict(make_owner=make_owner),
        "http_api": dict(USER_DOCTYPE="User", StoreUsers=StoreUsers, is_stick_account=lambda r: bool(r.get("is_stick"))),
    }
    mods = {"pulsar": types.ModuleType("pulsar")}
    for name, values in parts.items():
        mods["pulsar." + name] = types.ModuleType("pulsar." + name)
        mods["pulsar." + name].__dict__.update(values)
        setattr(mods["pulsar"], name, mods["pulsar." + name])
    return mods


class Owner(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        p = mock.patch.dict(sys.modules, hub(self.s))
        p.start()
        self.addCleanup(p.stop)
        self.job = {"__name__": "job"}
        exec(compile(SOURCE, "own-businesses-owner", "exec"), self.job)

    def go(self, mode):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.job["main"](mode, lambda write: (self.s, {k: "hello@%s.example" % k for k in KEYS}))
        self.assertNotIn("@", out.getvalue())  # the log is public
        return rc, out.getvalue()

    def owners(self, key):
        return sorted(n for n, r in self.s.people[key].items() if OWNER in r["roles"])

    def test_look_changes_nothing(self):
        rc, said = self.go("look")
        self.assertEqual(rc, 0, said)
        self.assertEqual(said.count("he is an owner: no"), 3)
        self.assertEqual((self.s.people, self.s.log), (Store().people, []))

    def test_give_adds_the_one_role_beside_the_first_owner(self):
        rc, said = self.go("give")
        self.assertEqual(rc, 0, said)
        for key in KEYS:
            self.assertEqual(self.owners(key), ["hello@%s.example" % key, RAY])
            self.assertEqual(self.s.people[key][RAY]["password_hash"], "x")
            self.assertEqual(self.s.people[key]["clerk@%s.example" % key]["roles"], ["Sticks Member"])
        self.assertEqual(self.s.people["acme"], Store().people["acme"])
        self.assertEqual(len(self.s.log), 3)
        rc, said = self.go("give")
        self.assertEqual((rc, said.count("already so, nothing changed"), len(self.s.log)), (0, 3, 3))

    def test_take_back_is_the_way_back(self):
        self.go("give")
        rc, said = self.go("take-back")
        self.assertEqual(rc, 0, said)
        for key in KEYS:
            self.assertEqual(self.owners(key), ["hello@%s.example" % key])
            self.assertEqual(self.s.people[key][RAY]["roles"], [ADMIN])

    def test_anything_unexpected_in_one_stops_all_three(self):
        def first_owner_gone(p): p["polaris"]["hello@polaris.example"]["roles"] = [ADMIN]
        def owner_nobody_expects(p): p["cortex"]["clerk@cortex.example"]["roles"] = [OWNER]
        def he_is_not_there(p): del p["supacharge"][RAY]
        def he_is_switched_off(p): p["supacharge"][RAY]["enabled"] = 0
        def the_business_is_gone(p): del p["cortex"]
        for case in (first_owner_gone, owner_nobody_expects, he_is_not_there, he_is_switched_off, the_business_is_gone):
            with self.subTest(case.__name__):
                self.setUp()
                case(self.s.people)
                rc, said = self.go("give")
                self.assertEqual(rc, 1)
                self.assertIn("stopped: not as expected in", said)
                self.assertEqual(self.s.log, [])
                self.assertFalse([k for k in KEYS if RAY in self.s.people.get(k, {}) and RAY in self.owners(k)])

    def test_an_error_gives_its_kind_only(self):
        def broken(write):
            raise RuntimeError("a record with secret@words.example")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.job["main"]("look", broken), 1)
        self.assertEqual(out.getvalue(), "stopped (RuntimeError); nothing changed\n")
        with mock.patch.object(self.s, "log", None), contextlib.redirect_stdout(out):  # breaks off after the first
            self.assertEqual(self.job["main"]("give", lambda write: (self.s, {k: "hello@%s.example" % k for k in KEYS})), 1)
        self.assertTrue(out.getvalue().endswith("stopped (AttributeError); some may be changed, run look\n"), out.getvalue())


class Script(unittest.TestCase):
    def run_it(self, *args, hold=False, switch=""):
        with tempfile.TemporaryDirectory() as tmp:
            fake = pathlib.Path(tmp, "docker")
            fake.write_text("#!/usr/bin/env bash\ncat >/dev/null\necho \"docker $*\"\nexit 0\n")
            fake.chmod(0o755)
            pathlib.Path(tmp, "state").write_text(switch)
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], OWNER_ROOT=tmp, OWNER_LOCK=tmp + "/lock",
                       OWNER_SWITCH_STATE=tmp + "/state")
            holder = subprocess.Popen(["flock", tmp + "/lock", "sh", "-c", "echo held; sleep 30"], stdout=subprocess.PIPE) if hold else None
            if holder:
                holder.stdout.readline()
            r = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env)
            if holder:
                holder.kill()
                holder.stdout.close()
                holder.wait()
            return r.returncode, r.stdout

    def test_it_runs_in_the_hub_with_one_action(self):
        rc, said = self.run_it("give")
        self.assertEqual(rc, 0)
        self.assertTrue(said.startswith("docker compose exec -T -u pulsar ") and said.endswith(" app python - give\n"), said)
        self.assertIn(" app python - look\n", self.run_it()[1])

    def test_it_refuses_before_anything(self):
        self.assertEqual(self.run_it("remove"), (2, ""))
        self.assertEqual(self.run_it("give", "acme"), (2, ""))
        self.assertEqual(self.run_it("give", hold=True), (2, ""))
        self.assertEqual(self.run_it("give", switch="phase=running\n"), (2, ""))

    def test_the_look_cannot_write_and_the_workflow_is_by_hand_from_main(self):
        opened = []
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(sys.modules, hub(Store())):
            job = {"__name__": "job"}
            exec(compile(SOURCE, "own-businesses-owner", "exec"), job)
            s = Store()
            for mode in ("look", "give"):
                with mock.patch.dict(sys.modules, hub(s)):
                    job["main"](mode, lambda write: opened.append((mode, write)) or (s, {k: "hello@%s.example" % k for k in KEYS}))
        self.assertEqual(opened, [("look", False), ("give", False), ("give", True)])
        self.assertIn("default_transaction_read_only%3Don", SOURCE)
        self.assertIn("options: [look, give, take-back, count-sticks, settings-look, card-look, card-after, card-free, card-limits, run-seconds, failed-tools, github-look, lessons-look, accounts-look, coupon-look, coupon-make, helios-look, helios-add, helios-take-back, helios-free, helios-free-back]", WORKFLOW)
        self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", WORKFLOW)
        self.assertNotIn("push:", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
