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
"""Helios Foundry among Ray's own businesses (scripts/own_business_helios.sh, own-businesses-owner.yml; Ray 2027-01-01).

The script's own Python runs here on a made-up hub: stand-ins for the few parts of the hub that it calls. The same Python
was run on the hub's real code (core) before it went in."""
import contextlib
import copy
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
SCRIPT = HERE.parent / "own_business_helios.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]
RAY, HIS = "ray@platform.example", "hello@helios.example"
OWNER, ADMIN = "Sticks Owner", "Business Admin"


class Store:
    def __init__(self):
        self.key, self.log, self.listed = None, [], ["home"]
        self.business = [{"name": "hf", "company": "Helios Foundry"}, {"name": "acme", "company": "Acme"}]
        self.subs = [{"name": "S1", "business": "hf", "plan": "Ultra (Monthly)", "status": "Active", "applied_voucher": "GIFT", "trial_ends_on": "2027-01-18"}]
        self.coupons = [{"name": "GIFT", "voucher_type": "Free Access", "until_ended": 0, "is_active": 1, "plans": "Ultra"},
                        {"name": "SP-OWN-BUSINESSES", "voucher_type": "Free Access", "until_ended": 1, "is_active": 1, "plans": "LMS\nUltra"}]
        self.events, self.paid = [], []
        self.single, self.shops = {"hf": {"disable_signup": 1}, "acme": {"disable_signup": 1}}, {}
        self.people = {k: {e: {"name": e, "enabled": 1, "roles": [ADMIN, OWNER]}} for k, e in (("hf", HIS), ("acme", "hello@acme.example"))}

    def rows_of(self, doctype):
        return [dict(r) for r in {"Business": self.business, "Company Subscription": self.subs, "Subscription Voucher": self.coupons,
                                       "Lifecycle Event": self.events, "PayFast Signup": self.paid, "Play Purchase": []}[doctype]]

    def change(self, _doctype, name, values):
        next(r for r in self.subs if r["name"] == name).update(values)

    def insert(self, _doctype, row):
        self.events.append(row)

    def get(self, _doctype, _name):
        return self.single.get(self.key)

    def rows_where(self, _doctype, _want):
        return self.shops.get(self.key, [])

    def own_rows_of(self, _doctype):
        return list(self.people[self.key].values())

    def kept(self):
        return copy.deepcopy((self.log, self.listed, self.people))


def hub(s):
    @contextlib.contextmanager
    def use(key):
        before, s.key = s.key, key
        try:
            yield
        finally:
            s.key = before

    def add(store, admin, key, by=None):
        store.listed.append(key)
        store.people[key].setdefault(admin, {"name": admin, "enabled": 1, "roles": [ADMIN], "platform_admin": 1})

    def remove(store, admin, key, by=None):
        store.listed.remove(key)
        store.people[key].pop(admin)

    def make_owner(store, key, admin):
        store.people[key][admin]["roles"] = [ADMIN, OWNER]

    parts = {
        "tenancy": dict(use=use, PLATFORM="_platform"),
        "tenant_hosts": dict(BUSINESS_DOCTYPE="Business", hosts_for_store=lambda store: types.SimpleNamespace(
            business_for=lambda site: {"hf.sticks.example": "hf"}.get(site))),
        "platform_workspaces": dict(own_admin=lambda: RAY, is_admin=lambda _s, a: a == RAY, home=lambda: "home", add=add, remove=remove,
                                    businesses_of=lambda store, a: list(store.listed), _log=lambda store, *a: store.log.append(a)),
        "stick_access": dict(OWNER_ROLE=OWNER),
        "engine_spaces": dict(make_owner=make_owner, engine_waits=lambda store, key: False),
        "http_api": dict(USER_DOCTYPE="User", is_stick_account=lambda r: bool(r.get("is_stick"))),
    }
    mods = {"pulsar": types.ModuleType("pulsar")}
    for name, values in parts.items():
        mods["pulsar." + name] = types.ModuleType("pulsar." + name)
        mods["pulsar." + name].__dict__.update(values)
        setattr(mods["pulsar"], name, mods["pulsar." + name])
    return mods


class Helios(unittest.TestCase):
    def setUp(self):
        self.s, self.opened = Store(), []
        p = mock.patch.dict(sys.modules, hub(self.s))
        p.start()
        self.addCleanup(p.stop)
        self.job = {"__name__": "job"}
        exec(compile(SOURCE, "own-business-helios", "exec"), self.job)

    def go(self, mode):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.job["main"](mode, lambda write: self.opened.append(write) or self.s)
        self.assertNotIn("@", out.getvalue())  # the log is public
        return rc, out.getvalue()

    def test_look_changes_nothing_and_cannot_write(self):
        before = self.s.kept()
        rc, said = self.go("look")
        self.assertEqual((rc, self.s.kept(), self.opened), (0, before, [False]), said)
        self.assertIn("businesses called Helios: 1\nits plan: Ultra (Monthly), Active; owners beside him: 1; people in it: 1", said)
        self.assertIn("his account is there: no, on his list: no, he is an owner: no", said)

    def test_look_finds_a_sign_up_that_names_its_business_by_address(self):
        self.s.subs = [{"site_name": "hf.sticks.example", "plan": "Ultra (Monthly)", "status": "Active", "email_verified_on": "2026-12-31"},
                       {"site_name": "other.sticks.example", "plan": "Basic", "status": "Active"}]
        said = self.go("look")[1]
        self.assertIn("its plan: Ultra (Monthly), Active;", said)
        self.assertIn("email confirmed: yes, the Sticks engine still has to take it in: no", said)
        self.s.subs = []
        self.assertIn("its plan: 0 subscriptions;", self.go("look")[1])

    def test_look_counts_who_lets_strangers_in_without_a_shop(self):
        shut = self.go("look")[1]
        self.assertIn("strangers can sign up there: no, approved shops: 0", shut)
        self.assertIn("platform's own: 2, open to strangers: 0, of those without an approved shop: 0", shut)
        self.s.single, self.s.shops = {"hf": {"disable_signup": 0}}, {"hf": [{"name": "south river"}]}  # acme: nothing written, so open
        said = self.go("look")[1]
        self.assertIn("strangers can sign up there: yes, approved shops: 1", said)
        self.assertIn("platform's own: 2, open to strangers: 2, of those without an approved shop: 1", said)

    def test_add_puts_it_on_his_list_with_him_as_an_owner_beside_the_first(self):
        rc, said = self.go("add")
        self.assertEqual(rc, 0, said)
        self.assertIn("hf", self.s.listed)
        self.assertEqual({n: r["roles"] for n, r in self.s.people["hf"].items()}, {HIS: [ADMIN, OWNER], RAY: [ADMIN, OWNER]})
        self.assertEqual(self.s.people["acme"], Store().people["acme"])
        kept = self.s.kept()
        rc, said = self.go("add")
        self.assertEqual((rc, self.s.kept()), (0, kept))
        self.assertIn("already so, nothing changed", said)

    def test_take_back_is_the_way_back(self):
        self.go("add")
        rc, said = self.go("take-back")
        self.assertEqual((rc, self.s.listed, self.s.people), (0, ["home"], Store().people), said)
        self.assertIn("already so", self.go("take-back")[1])

    def test_free_until_he_ends_it_and_the_way_back(self):
        self.go("add")
        before = copy.deepcopy(self.s.subs)
        rc, said = self.go("free")
        self.assertEqual((rc, self.s.subs), (0, [dict(before[0], applied_voucher="SP-OWN-BUSINESSES", trial_ends_on=None)]), said)
        self.assertIn("free until he ends it: no, its last free day: 2027-01-18\nafter:\nfree until he ends it: yes, its last free day: none", said)
        self.assertNotIn("SP-OWN", said)
        self.assertEqual((self.go("free")[0], len(self.s.events)), (0, 1))
        rc, said = self.go("free-back")
        self.assertEqual((rc, self.s.subs), (0, before), said)
        self.assertIn("already so", self.go("free-back")[1])

    def test_free_stops_before_a_change_when_something_is_not_as_expected(self):
        def not_his(s): s.listed.remove("hf")
        def canceled(s): s.subs[0]["status"] = "Canceled"
        def somebody_pays(s): s.paid.append({"name": "p", "subscription": "S1", "payfast_token": "t"})
        def billed(s): s.subs[0]["next_billing_date"] = "2027-02-01"
        def no_coupon(s): s.coupons.pop()
        def coupon_off(s): s.coupons[1]["is_active"] = 0
        def other_plan(s): s.coupons[1]["plans"] = "LMS"
        def two_plans(s): s.subs.append(dict(s.subs[0], name="S2"))
        for case in (not_his, canceled, somebody_pays, billed, no_coupon, coupon_off, other_plan, two_plans):
            with self.subTest(case.__name__):
                self.setUp()
                self.go("add")
                case(self.s)
                before, self.opened[:] = copy.deepcopy((self.s.subs, self.s.events)), []
                rc, said = self.go("free")
                self.assertEqual((rc, (self.s.subs, self.s.events), self.opened), (1, before, [False]), said)

    def test_anything_unexpected_stops_it_before_a_change(self):
        def none_is_called_so(s): s.business[0]["company"] = "My Helios"
        def two_are_called_so(s): s.business[1]["company"] = "helios two"
        def it_is_switched_off(s): s.business[0]["disabled"] = 1
        def nobody_owns_it(s): s.people["hf"][HIS]["roles"] = [ADMIN]
        def another_owner(s): s.people["hf"]["x@y.example"] = {"name": "x@y.example", "enabled": 1, "roles": [OWNER]}
        for case in (none_is_called_so, two_are_called_so, it_is_switched_off, nobody_owns_it, another_owner):
            with self.subTest(case.__name__):
                self.setUp()
                case(self.s)
                before = self.s.kept()
                rc, said = self.go("add")
                self.assertEqual((rc, self.s.kept(), self.opened), (1, before, [False]))
                self.assertTrue(said.endswith("; nothing changed\n"), said)

    def test_an_error_gives_its_kind_only(self):
        def broken(write):
            raise RuntimeError("a record with secret@words.example")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.job["main"]("add", broken), 1)
        self.assertEqual(out.getvalue(), "stopped (RuntimeError); nothing changed\n")


class Script(unittest.TestCase):
    def run_it(self, *args, hold=False, switch=""):
        with tempfile.TemporaryDirectory() as tmp:
            fake = pathlib.Path(tmp, "docker")
            fake.write_text("#!/usr/bin/env bash\ncat >/dev/null\necho \"docker $*\"\nexit 0\n")
            fake.chmod(0o755)
            pathlib.Path(tmp, "state").write_text(switch)
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], HELIOS_ROOT=tmp, HELIOS_LOCK=tmp + "/lock", HELIOS_SWITCH_STATE=tmp + "/state")
            holder = subprocess.Popen(["flock", tmp + "/lock", "sh", "-c", "echo held; sleep 30"], stdout=subprocess.PIPE) if hold else None
            if holder:
                holder.stdout.readline()
            r = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env)
            if holder:
                holder.kill()
                holder.stdout.close()
                holder.wait()
            return r.returncode, r.stdout

    def test_one_action_in_the_hub_and_never_beside_an_update(self):
        looked = self.run_it()[1].splitlines()
        self.assertTrue(looked[0].endswith(" app python - look"))
        self.assertIn("default_transaction_read_only=on", TEXT[TEXT.index("# What the engine holds"):])
        self.assertTrue(looked[1].startswith("docker exec -i ") and looked[1].endswith(" -d sticks_shared"), looked)
        self.assertTrue(self.run_it("add")[1].endswith(" app python - add\n"))
        for args, more in ((("give",), {}), (("add", "acme"), {}), (("add",), {"hold": True}), (("add",), {"switch": "phase=running\n"})):
            self.assertEqual(self.run_it(*args, **more), (2, ""))
        self.assertIn("default_transaction_read_only%3Don", SOURCE)
        self.assertIn("helios-look | helios-add | helios-take-back | helios-free | helios-free-back) file=own_business_helios.sh ACTION=${ACTION#helios-} ;;", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
