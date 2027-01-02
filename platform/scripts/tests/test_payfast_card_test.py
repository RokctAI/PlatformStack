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

"""Is taking cards ready, and what came of it (scripts/payfast_card_test.sh, own-businesses-owner.yml; Ray 2026-12-28). Its Python runs here with
stand-ins for the parts of the hub that it calls; it was run on the hub's real code, on a made-up hub, before it went in."""
import contextlib
import datetime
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
SCRIPT = HERE.parent / "payfast_card_test.sh"
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
SECRETS = ("merchant-key", "pass-phrase", "the-token", "Sunny", "ann@")


class Row(dict):
    __getattr__ = dict.get

    def as_dict(self):
        return self


class Hub:
    def __init__(self, sandbox=0, rows=()):
        self.parts, self.store, self.mods = {}, None, {}
        self.rows = {r["name"]: Row(r) for r in rows}
        self.pf = types.SimpleNamespace(
            DOCTYPE="PayFast Signup", enabled=lambda: True, notify_url=lambda: "https://hub", plan_price=lambda p: "178.00",
            _setting={"payfast_sandbox": sandbox, "payfast_return_url": "x", "payfast_merchant_key": "merchant-key"}.get,
            history=lambda a, b: [{"M Payment ID": "s1", "Type": "FUNDS_RECEIVED", "Gross": "5.00", "Fee": "-2.48", "Party": "Sunny"}],
            _standing=lambda token: ("ACTIVE", "2027-01-28"))

    def get_all(self, doctype, **kw):
        if doctype == "Plan Payment":
            return [{"kind": "Payment", "amount": "5.00", "currency": "ZAR", "paid_on": "2026-12-28", "test": 0, "subscription": "SUB"}]
        return list(self.rows.values())

    def run(self, mode):
        fx = types.ModuleType("pulsar.sdk_fx_v16")
        fx.conf, fx._reg = {"app_role": "control"}, lambda: types.SimpleNamespace(store=types.SimpleNamespace(get=lambda *a: None))
        fx.cint, fx.getdate, fx.get_all = int, lambda d=None: datetime.date.fromisoformat(d[:10]) if d else datetime.date(2026, 12, 28), self.get_all
        fx.get_doc = lambda doctype, name: self.rows.get(name) or Row(trial_period_days=7)
        fx.db = types.SimpleNamespace(has_column=lambda *a: True, get_value=lambda *a, **k: {"status": "Active", "plan": "Basic (Monthly)", "next_billing_date": "2027-01-28"})
        mods = {"pulsar.sdk_fx_v16": fx}
        for name, parts in {"http_api": {"as_administrator": lambda reg: contextlib.nullcontext(), "USER_DOCTYPE": "User", "is_stick_account": lambda row: False},
                            "platform_workspaces": {"home": lambda: "home"}, "tenancy": {"PLATFORM": "p", "use": lambda key: contextlib.nullcontext()},
                            **self.mods}.items():
            mods["pulsar." + name] = types.ModuleType(name)
            vars(mods["pulsar." + name]).update(parts)
        top = types.ModuleType("pulsar")
        for full, mod in mods.items():
            setattr(top, full.split(".")[1], mod)
        space, out = {"__name__": "script"}, io.StringIO()
        exec(SOURCE, space)

        def open_hub():
            return types.SimpleNamespace(store=self.store), dict(self.parts, payfast_billing=self.pf).get
        with mock.patch.dict(sys.modules, dict(mods, pulsar=top)), contextlib.redirect_stdout(out):
            code = space["main"](mode, open_hub)
        return code, out.getvalue()


class CardTest(unittest.TestCase):
    def no_secret(self, text):
        for word in SECRETS:
            self.assertNotIn(word, text)

    def test_look_says_which_setting(self):
        for sandbox, says in ((0, "PayFast's setting: the real one"), (1, "PayFast's setting: its TEST one")):
            hub = Hub(sandbox=sandbox)
            code, text = hub.run("look")
            self.assertEqual(code, 0)
            self.assertIn(says, text)
            self.assertIn("Basic costs R178.00 a month, after 7 free days", text)
            self.no_secret(text)

    def test_it_can_only_read(self):
        self.assertIn("default_transaction_read_only%3Don", SOURCE)
        for word in ("set_value", "insert(", "coupon_save", "end_subscription", "handle_itn"):
            self.assertNotIn(word, SOURCE)

    def test_after_tells_amounts_and_days_and_no_name(self):
        row = {"name": "s1", "held_at": "2026-12-28 10:00:00", "email": "ann@x", "state": "Provisioning", "first_amount": "5.00",
               "recurring_amount": "5.00", "claimed_at": "x", "made_at": "x", "payfast_token": "the-token", "subscription": "SUB", "tries": 1,
               "company_name": "Sunny"}
        other = {"name": "s2", "held_at": "2026-10-01 10:00:00", "company_name": "Acme"}
        hub = Hub(rows=[row, other])
        code, text = hub.run("after")
        self.assertEqual(code, 0)
        for words in ("first R5.00", "its business is made: yes", "as a test payment: no", "FUNDS_RECEIVED 5.00", "ACTIVE, next on 2027-01-28",
                      "went to PayFast in 45 days: 1"):
            self.assertIn(words, text)
        self.no_secret(text)

    def test_free_counts_what_stands_behind_each_paid_plan(self):
        def sub(name, **row):
            return dict({"name": name, "plan": "Basic (Monthly)", "status": "Active", "subscription_start_date": "2026-12-28"}, **row)
        tables = {
            "Subscription Plan": [{"name": "Basic (Monthly)", "cost": 10}, {"name": "Free", "cost": 0}],
            "PayFast Signup": [{"subscription": "card", "payfast_token": "the-token"}, {"subscription": "left", "payfast_token": None}],
            "Play Purchase": [{"subscription": "play"}],
            "Company Subscription": [
                sub("own", applied_voucher="OWN"), sub("gift", applied_voucher="GIFT"), sub("card"), sub("play"), sub("Sunny"),
                sub("left"), sub("old", applied_voucher="DISCOUNT"), sub("free", plan="Free"), sub("gone", status="Canceled")]}
        hub = Hub()
        hub.get_all = lambda doctype, **kw: tables[doctype]
        hub.parts = {"coupons": types.SimpleNamespace(LIVE_STATUSES=("Active", "Trialing"), find=lambda code: code, is_free_access=lambda c: c == "GIFT"),
                     "own_businesses": types.SimpleNamespace(OWN_COUPON="OWN"), "play_billing": types.SimpleNamespace(DOCTYPE="Play Purchase")}
        code, text = hub.run("free")
        self.assertEqual(code, 0)
        for words in ("open on a paid plan: 7", "own coupon behind it: 1", "free coupon behind it: 1", "PayFast behind it: 1", "Google Play behind it: 1",
                      "NOTHING behind it: 3", "began on: 2026-12-28, 2026-12-28, 2026-12-28"):
            self.assertIn(words, text)
        self.no_secret(text)

    def test_limits_says_which_of_his_businesses_would_have_one(self):
        subs = {"cortex": {"name": "C", "status": "Active", "applied_voucher": "OWN"}, "h1": {"name": "H", "status": "Active", "applied_voucher": "GIFT", "trial_ends_on": "2027-01-18"},
                "sunny": {"name": "N", "status": "Active", "applied_voucher": "GIFT"},
                "supacharge": {"name": "S", "status": "Canceled", "applied_voucher": "OWN", "lifecycle_state": "Lapsed", "next_transition_at": "2027-01-04 01:00:00"}}
        hub = Hub()
        hub.store = types.SimpleNamespace(get=lambda *a: {"settings_apply_mode": "log-only"}, rows_of=lambda d: [
            {"name": "cortex", "company": "Cortex"}, {"name": "supacharge", "company": "Supacharge"}, {"name": "polaris", "company": "Polaris"}, {"name": "h1", "company": "Helios Foundry"},
            {"name": "sunny", "company": "Sunny"}, {"name": "off", "company": "x", "disabled": 1}, {"name": "home", "company": "us"}])
        hub.mods = {"business_plan": {"covers": lambda k: k != "home", "_reader": lambda store, k: (subs[k], {"n": 1}) if k in subs else None},
                    "tenant_hosts": {"BUSINESS_DOCTYPE": "Business"}}
        hub.parts = {"coupons": types.SimpleNamespace(find=lambda c: c, is_until_ended=lambda c: c == "OWN"),
                     "settings": types.SimpleNamespace(site_state=lambda sub: (False, None, {}), credits_a_month=lambda store, sub, plan, h: None if sub["applied_voucher"] == "OWN" else 3000)}
        hub.get_all = lambda doctype, **kw: [{"creation": "2026-12-28 01:00:00", "owner": "ann@x", "data": '{"changed": [["status", "Active", "Canceled"], ["plan", "a", "b"]]}'}
                                             ] if doctype == "Version" else [{"at": "2026-12-28 01:00:00", "from_state": "Active", "to_state": "Canceled", "reason": "ann@x said so", "actor": "ann@x"},
                                             {"at": "2026-12-28 02:00:00", "from_state": "", "to_state": "Lapsed", "reason": "subscription Canceled", "actor": "scheduler"}]
        code, text = hub.run("limits")
        self.assertEqual(code, 0)
        for words in ("2026-12-28 01:00: Active to Canceled, by a person\n", "- to Lapsed, by the clock, subscription Canceled",
                      "2026-12-28 01:00, changed by a person: status Active to Canceled, plan", "knows the field for it: yes", "its email is confirmed: no, began on no day", "stage: Lapsed since no day, next step on 2027-01-04", "limits count now: no", "cortex: its plan is found: yes, Active, free until he ends it: yes, its last free day: none, would have a limit: no",
                      "polaris: its plan is found: no, no status", "helios: its plan is found: yes, Active, free until he ends it: no, its last free day: 2027-01-18, would have a limit: yes",
                      "other businesses: 1, with a limit: 1"):
            self.assertIn(words, text)
        self.no_secret(text)
        self.assertNotIn("3000", text)

    def test_an_error_s_text_stays_out(self):
        hub = Hub()
        hub.pf.enabled = mock.Mock(side_effect=ValueError("ann@x"))
        self.assertEqual(hub.run("look"), (1, "stopped (ValueError)\n"))

    def test_it_takes_one_known_action_and_waits_for_no_update(self):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, CARD_TEST_ROOT=folder, CARD_TEST_LOCK=folder + "/lock")
            for args in (["pay"], ["look", "after"]):
                self.assertEqual(subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True).returncode, 2)
            with subprocess.Popen(["flock", folder + "/lock", "sh", "-c", "echo held; read x"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as held:
                held.stdout.readline()
                got = subprocess.run(["bash", str(SCRIPT), "look"], env=env, capture_output=True, text=True)
                held.communicate("go\n")
            self.assertEqual((got.returncode, got.stderr), (2, "an update is running on the server; nothing changed\n"))

    def test_the_workflow_offers_it(self):
        self.assertIn("card-look, card-after, card-free, card-limits, ", WORKFLOW)
        self.assertIn("card-look | card-after | card-free | card-limits) file=payfast_card_test.sh ACTION=${ACTION#card-} ;;", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
