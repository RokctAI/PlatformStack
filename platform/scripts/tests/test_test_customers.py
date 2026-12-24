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

"""The removal of the made-up customers that our own checks left (pulsar_deploy_run.sh test-customers-count and -delete).

On a made-up hub with the hub's own code, one site for every business and a real Postgres (the hub check workflow's `code`
job). What matters most: exactly those go, together with what the check made for them, every other record stays as it was,
anything unexpected stops it, and the public log says counts only."""
import os
import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_hub_check as hub_check

WRAPPER = hub_check.WRAPPER
BLOCK = WRAPPER[WRAPPER.index("\ntest-customers-count | test-customers-delete)\n") + 1:]
BLOCK = BLOCK[:BLOCK.index("\n  ;;\n") + 5]
SOURCE = BLOCK[BLOCK.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]


class Action(unittest.TestCase):
    def run_block(self, action, *args, backup=0):
        script = ("die() { echo \"$*\" >&2; exit 2; }\nROOT_DIR=/\naction=$1; shift\n"
                  "docker() { cat >/dev/null; echo \"docker $*\"; }\nbash() { echo \"$HUB_DB_BACKUPS $*\" >&3; return %d; }\n"
                  "case $action in\n%s\nesac\n" % (backup, BLOCK))
        r = subprocess.run(["bash", "-c", "exec 3>&1; " + script, "x", action, *args], capture_output=True, text=True)
        return r.returncode, r.stdout

    def test_the_count_takes_nothing_and_makes_no_backup(self):
        self.assertEqual(self.run_block("test-customers-count"), (0, "docker compose exec -T -u pulsar app python -\n"))
        self.assertEqual(self.run_block("test-customers-count", "9"), (2, ""))

    def test_the_delete_needs_both_numbers_and_a_backup(self):
        for args in ((), ("9",), ("9", "9", "9"), ("9", "$(id)"), ("all", "9"), ("999", "9")):
            self.assertEqual(self.run_block("test-customers-delete", *args), (2, ""), args)
        backup = "/var/backups/rokct/test-customers scripts/hub_db_backup.sh\n"
        self.assertEqual(self.run_block("test-customers-delete", "9", "8", backup=1), (2, backup))
        self.assertEqual(self.run_block("test-customers-delete", "9", "8"),
                         (0, backup + "backup made and read back: yes\ndocker compose exec -T -u pulsar app python - 9 8\n"))


class OneSite(hub_check.RealHub):
    """hub_check's made-up hub, moved to one site for every business, with two businesses."""

    def setUp(self):
        super().setUp()
        self.one = {"PULSAR_MULTI_TENANT": "1", "IGNITION_DB_URL": self.url}
        self.py("from pulsar import business_mode_move as m, db\nimport os\nd = db.connect(os.environ['IGNITION_DB_URL'])\n"
                "m.move(d, 'sticks-platforms')", IGNITION_DB_URL=self.url)
        self.py("from pulsar.ignition import pulsar_api as a, pulsar_site as s\nfrom pulsar import db, tenant_hosts\nimport os\n"
                "d = db.connect(os.environ['IGNITION_DB_URL'])\nreg = a.make_registry(d)\nh = tenant_hosts.hosts_for_store(reg.store)\n"
                "[h.add(k) for k in ('sticks-platforms', 'acme')]\ns.migrate_businesses(reg, d, os.environ)", **self.one)
        # made by the hub's own sign-up, as the check's were
        self.py(MAKE, **self.one)

    def books(self):
        rows = self.sql.execute('SELECT tenant, doctype, name, md5(data) FROM "tabPulsar Document"').fetchall()
        return {r[:3]: r[3] for r in rows}

    def ask(self, *args):
        r = subprocess.run([sys.executable, "-", *map(str, args)], input=SOURCE, env={**self.env, **self.one}, capture_output=True, text=True, cwd=self.tmp.name)
        for word in ("Thandi", "signup-check-", "person@", "acme", "0a1b2c", "Corner"):
            self.assertNotIn(word, r.stdout)
        return r.returncode, r.stdout


for name in [n for n in dir(hub_check.RealHub) if n.startswith("test_")]:  # its own tests ran in test_hub_check.py
    setattr(OneSite, name, None)

MAKE = """
import os
from pulsar import db, http_api, sdk_fx_v16 as fx, tenancy
from pulsar.ignition import pulsar_api as a
reg = a.make_registry(db.connect(os.environ['IGNITION_DB_URL']))
with tenancy.use('sticks-platforms'), http_api.as_administrator(reg):
    def customer(name, email, **sub):
        fx.get_doc({'doctype': 'Customer', 'customer_name': name, 'customer_primary_email': email}).insert(ignore_permissions=True)
        if sub:
            doc = fx.get_doc({'doctype': 'Company Subscription', 'customer': name, 'site_name': name.lower().replace(' ', '-'), **sub})
            doc.insert(ignore_permissions=True, ignore_links=True)
            reg.conf = {'encryption_key': 'made-up'}; fx.set_password('Company Subscription', doc.name, 'api_secret', 'made-up')
    reg.validate_links = False
    for n, code in enumerate(('0a1b2c', '390431', 'cc6464')):
        customer('Signup Check ' + code, 'signup-check-%08x@example.com' % n, status='Provisioning', plan='Basic (Monthly)')
    customer('Probe Zy Check', 'zy@probe.example')
    customer('Probe Zz Check', 'zz@probe.example', status='Provisioning', plan='Basic (Monthly)')
    # real people with names that come close
    customer('Thandi', 'person@thandi.co.za', status='Active', plan='Basic (Monthly)')
    customer('Signup Check', 'a@thandi.co.za')
    customer('Signup Check 0a1b2c Bakery', 'b@thandi.co.za', status='Active', plan='Basic (Monthly)')
    customer('Signup Check 12345', 'c@thandi.co.za')
    customer('Signup Check ABCDEF', 'd@thandi.co.za')
    customer('Probe Zx Check', 'e@thandi.co.za')
with tenancy.use('acme'):
    reg.store.insert('Customer', {'name': 'Corner Deli', 'customer_name': 'Corner Deli'})
"""


@unittest.skipUnless(os.environ.get("PULSAR_SRC") and os.environ.get("HUB_CHECK_PG_PORT"), "needs the hub's code and a Postgres")
class Real(OneSite):
    def stops(self, why, *args):
        before = self.books()
        code, out = self.ask(*(args or ()))
        self.assertEqual(code, 1, out)
        self.assertIn(why, out)
        self.assertNotIn("removed: %d" % 5, out)
        self.assertEqual(self.books(), before)

    def test_only_ours_go(self):
        # a name that comes close, with ours inside it, is another record that names one: it stops
        self.stops("other records name one")
        self.sql.execute("DELETE FROM \"tabPulsar Document\" WHERE name = 'Signup Check 0a1b2c Bakery' OR data LIKE '%Signup Check 0a1b2c Bakery%'")
        before = self.books()
        code, out = self.ask()
        self.assertEqual((code, self.books() == before), (0, True), out)
        for line in ('customers "Signup Check <code>": 3, of these with the check\'s own made-up email: 3\n', 'customer "Probe Zy Check": yes\n',
                     'customer "Probe Zz Check": yes\n', "their subscriptions: 4, Provisioning 4\n",
                     "made by the hub with them: wallets 5, keys 4, history lines 9\n", "other records that name one: none\n",
                     "every one is ours to delete: yes\n"):
            self.assertIn(line, out)
        self.stops("not as many as the count said", 5, 3)
        self.stops("not as many as the count said", 4, 4)
        code, out = self.ask(5, 4)
        self.assertEqual(code, 0, out)
        self.assertIn("removed: 5 customers, 4 subscriptions\nstill there: 0 of them; every other customer and subscription is there and unchanged: yes\n", out)
        after = self.books()
        gone = {k for k in before if k not in after}
        self.assertEqual({k: v for k, v in before.items() if k not in gone}, after)  # nothing new, nothing changed
        self.assertEqual(sorted(d for _, d, _ in gone), ["Company Subscription"] * 4 + ["Customer"] * 5 + ["Customer Wallet"] * 5 + ["Engram"] * 9
                         + ["Pulsar Secret"] * 4)
        self.assertEqual({n for _, d, n in gone if d == "Customer"},
                         {"Signup Check 0a1b2c", "Signup Check 390431", "Signup Check cc6464", "Probe Zy Check", "Probe Zz Check"})
        code, out = self.ask()  # a second time there is nothing left
        self.assertEqual(code, 0, out)
        self.assertIn("every one is ours to delete: there is none\n", out)

    def tidy(self):
        self.sql.execute("DELETE FROM \"tabPulsar Document\" WHERE name = 'Signup Check 0a1b2c Bakery' OR data LIKE '%Signup Check 0a1b2c Bakery%'")

    def test_anything_unexpected_stops_it(self):
        self.tidy()
        sub = self.sql.execute("SELECT name FROM \"tabPulsar Document\" WHERE doctype = 'Company Subscription' AND data LIKE '%Signup Check 390431%'").fetchone()[0]
        wallet = self.sql.execute("SELECT name FROM \"tabPulsar Document\" WHERE doctype = 'Customer Wallet' AND data LIKE '%Probe Zy Check%'").fetchone()[0]
        for n, (tenant, doctype, data) in enumerate((
                ("sticks-platforms", "PayFast Signup", {"email": "SIGNUP-CHECK-00000001@example.com", "claimed_at": "2026-12-14"}),
                ("sticks-platforms", "Play Purchase", {"subscription": sub}), ("sticks-platforms", "Sales Invoice", {"customer": "Signup Check 390431"}),
                ("sticks-platforms", "Lifecycle Event", {"subscription": sub}), ("sticks-platforms", "Wallet Ledger", {"wallet": wallet}), ("acme", "Note", {"text": "about Probe Zz Check"}),
                ("_platform", "Business", {"owner_email": "zz@probe.example"}))):
            self.doc(doctype, "odd-%d" % n, tenant, **data)
            with self.subTest(doctype):
                self.stops("other records that name one: %s%s 1\n" % (doctype, "" if tenant == "sticks-platforms" else " (elsewhere)"))
                self.stops("other records name one", 5, 4)
            self.sql.execute("DELETE FROM \"tabPulsar Document\" WHERE name = 'odd-%d'" % n)
        self.sql.execute("UPDATE \"tabPulsar Document\" SET data = (data::jsonb || '{\"balance\": 5}')::text WHERE doctype = 'Customer Wallet' AND data LIKE '%Probe Zy Check%'")
        self.stops("a wallet has money in it", 5, 4)
        self.sql.execute("UPDATE \"tabPulsar Document\" SET data = (data::jsonb || '{\"balance\": 0}')::text WHERE doctype = 'Customer Wallet' AND data LIKE '%Probe Zy Check%'")
        self.sql.execute("UPDATE \"tabPulsar Document\" SET data = (data::jsonb || '{\"business\": \"x\"}')::text WHERE name = %s", [sub])
        self.stops("a subscription has a business", 5, 4)

    def test_a_real_person_with_the_check_s_name_stops_it(self):
        self.tidy()
        self.doc("Customer", "Signup Check aaaaaa", "sticks-platforms", customer_name="Signup Check aaaaaa", customer_primary_email="person@thandi.co.za")
        self.stops("one has an email that the check never made up")
        self.stops("one has an email that the check never made up", 6, 4)


if __name__ == "__main__":
    del OneSite  # only what Real adds to it
    unittest.main()
