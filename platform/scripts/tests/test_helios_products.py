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
"""South River's products in Helios Foundry (scripts/helios_products.sh, helios-products.yml; Ray 2027-01-01).

The script's own Python runs here on a made-up hub: stand-ins for the few parts of the hub that it calls. The same Python was
run on the hub's real code (core and pay) before it went in. Every name and price here is made up."""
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
SCRIPT = HERE.parent / "helios_products.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "helios-products.yml").read_text()
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'\n") + 6:TEXT.index("\nPY\n") + 1]
OWNER = "Owner@example.test"
WORDS = "words nobody may read"
LIST = [{"title": "Cup", "price": 4321, "note": "blue"}, {"title": "Cup, six", "price": 8765}]


class Products(unittest.TestCase):
    def setUp(self):
        self.items = [{"name": "Old", "item_name": "Old", "standard_rate": 7}]
        self.companies, self.his, self.role = [{"name": "h1", "company": "Helios Foundry"}, {"name": "x1", "company": "Other"}], ["home", "h1"], "Owner"
        self.opened, self.place, self.after, self.answer = [], ["platform"], lambda: None, {}
        self.job = {"__name__": "job"}
        exec(compile(SOURCE, "helios-products", "exec"), self.job)

    def hub(self):
        @contextlib.contextmanager
        def use(key):
            self.place.append(key)
            yield
            self.place.pop()

        def save(kind, values):
            print(WORDS)
            self.assertEqual((kind, self.place[-1]), ("products", "h1"))
            if not self.answer:
                self.items.append({"name": values["title"], "item_name": values["title"], "standard_rate": values["price"]})
                self.after()
            return self.answer
        rows = lambda kind, limit: {"rows": [{"title": r["item_name"], "amount": r["standard_rate"]} for r in self.items]}
        mods = {"pulsar": types.ModuleType("pulsar"), "pulsar_erp": types.ModuleType("pulsar_erp")}
        mods["pulsar_erp"].by_hand = types.SimpleNamespace(save_record=save, list_records=rows)
        for name, values in {
            "tenancy": dict(use=use, PLATFORM="platform"), "tenant_hosts": dict(BUSINESS_DOCTYPE="Business"), "stick_access": dict(OWNER_ROLE="Owner"),
            "platform_workspaces": dict(own_admin=lambda: OWNER.lower(), is_admin=lambda store, who: True, businesses_of=lambda store, who: self.his),
            "http_api": dict(USER_DOCTYPE="User", as_administrator=lambda reg: contextlib.nullcontext()),
        }.items():
            mods["pulsar." + name] = types.ModuleType(name)
            mods["pulsar." + name].__dict__.update(values)
            setattr(mods["pulsar"], name, mods["pulsar." + name])
        return mods

    def go(self, mode, products=LIST, opens=None):
        own = lambda kind: [{"name": OWNER, "enabled": 1, "roles": [self.role]}] if kind == "User" else [dict(r) for r in self.items]
        store = types.SimpleNamespace(own_rows_of=own, rows_of=lambda kind: self.companies)
        source = products if isinstance(products, str) else json.dumps(products)
        out = io.StringIO()
        with mock.patch.dict(sys.modules, self.hub()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = self.job["main"](mode, io.StringIO(source), opens or (lambda write: self.opened.append(write) or types.SimpleNamespace(store=store)))
        for word in (WORDS, OWNER, OWNER.lower(), "4321", "8765", "blue"):
            self.assertNotIn(word, out.getvalue())
        return rc, out.getvalue()

    def test_look_changes_nothing(self):
        rc, said = self.go("look")
        self.assertEqual((rc, self.opened, len(self.items)), (0, [False], 1), said)
        self.assertIn("2 would be new: Cup, Cup, six\nnothing changed, this only looked\n", said)

    def test_add_puts_each_in_once(self):
        rc, said = self.go("add")
        self.assertEqual((rc, self.opened, [r["name"] for r in self.items]), (0, [False, True], ["Old", "Cup", "Cup, six"]), said)
        self.assertIn("done: 2 added; each on his list with its price: yes; what was there is as before: yes\n", said)
        rc, said = self.go("add")
        self.assertEqual((rc, self.opened[2:], len(self.items)), (0, [False], 3), said)

    def test_what_is_there_keeps_his_price(self):
        self.items.append({"name": "cup", "item_name": "CUP", "standard_rate": 1})
        self.assertEqual(self.go("add")[0], 0)
        self.assertEqual([(r["name"], r["standard_rate"]) for r in self.items], [("Old", 7), ("cup", 1), ("Cup, six", 8765)])

    def test_a_list_that_is_not_right_stops_before_the_hub_is_opened(self):
        for bad in ("", "{}", "[]", [{"title": "Cup"}], [{"title": "Cup", "price": 0}], [{"title": "", "price": 1}], [LIST[0], dict(LIST[1], title="CUP")]):
            self.assertEqual(self.go("add", bad), (1, "stopped: the list did not come as expected; nothing changed\n"))
        self.assertEqual(self.opened, [])

    def test_only_one_helios_of_his_own_with_him_as_owner(self):
        self.role = "Clerk"
        self.assertEqual(self.go("add"), (1, "stopped: he is not an owner of Helios; nothing changed\n"))
        self.role, one = "Owner", "stopped: one Helios among his own businesses was expected; nothing changed\n"
        self.his = ["home"]
        self.assertEqual(self.go("add"), (1, one))
        self.his = ["home", "h1", "h2"]
        self.companies.append({"name": "h2", "company": "Helios Two"})
        self.assertEqual(self.go("add"), (1, one))
        self.assertNotIn(True, self.opened)

    def test_a_refusal_an_error_or_a_change_to_something_else_ends_red(self):
        self.answer = {"problem": WORDS}
        rc, said = self.go("add")
        self.assertTrue(rc == 1 and said.endswith("stopped: Helios' books did not take one; some may be in, run look\n"), said)
        self.answer, self.after = {}, lambda: self.items[0].update(standard_rate=8)
        rc, said = self.go("add")
        self.assertTrue(rc == 1 and "as before: no" in said, said)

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
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], HELIOS_ROOT=tmp, HELIOS_LOCK=tmp + "/lock", HELIOS_SWITCH_STATE=tmp + "/state")
            holder = subprocess.Popen(["flock", tmp + "/lock", "sh", "-c", "echo held; sleep 30"], stdout=subprocess.PIPE) if hold else None
            if holder:
                holder.stdout.readline()
            r = subprocess.run(["bash", str(SCRIPT), *args], input="the list", capture_output=True, text=True, env=env)
            if holder:
                holder.kill()
                holder.stdout.close()
                holder.wait()
            return r.returncode, r.stdout

    def test_it_runs_in_the_hub_with_one_action_and_the_list_over_stdin(self):
        self.assertEqual(self.run_it("add"), (0, "compose exec -T -u pulsar app python|add|the list\n"))
        self.assertEqual(self.run_it(), (0, "compose exec -T -u pulsar app python|look|the list\n"))

    def test_it_refuses_before_anything(self):
        for args, more in ((("remove",), {}), (("add", "x"), {}), (("add",), {"hold": True}), (("add",), {"switch": "phase=running\n"})):
            self.assertEqual(self.run_it(*args, **more), (2, ""))

    def test_the_workflow_is_by_hand_from_main_and_its_first_look_cannot_write(self):
        self.assertIn("default_transaction_read_only%3Don", SOURCE)
        self.assertIn("options: [look, add]", WORKFLOW)
        self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", WORKFLOW)
        self.assertNotIn("push:", WORKFLOW)
        self.assertNotIn("upload-artifact", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
