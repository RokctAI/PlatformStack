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

"""The look inside the hub (pulsar_deploy_run.sh hub-check, agent queue item 543).

The logs it writes to are public, so what matters most is what it does not say: yes/no and counts only, never a name, an
address, a record or an error's text; and that it changes nothing. RealHub runs the check on a real hub site on a real
Postgres (the workflow's `code` job gives it the hub's own code in PULSAR_SRC and a Postgres in HUB_CHECK_PG_PORT)."""
import contextlib
import datetime
import importlib.machinery
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
WRAPPER = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text()
WORKFLOW = (ROOT / ".github/workflows/hub-check.yml").read_text()
BUILD = (ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8-sig")
BLOCK = WRAPPER[WRAPPER.index("\nhub-check)\n") + 1:]
BLOCK = BLOCK[:BLOCK.index("\n  ;;\n") + 5]
SOURCE = BLOCK[BLOCK.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]


def check():
    """The check's own functions."""
    ns = {"__name__": "hub_check"}
    exec(compile(SOURCE, "hub-check", "exec"), ns)
    return ns


class Action(unittest.TestCase):
    def run_block(self, *args, code=0):
        with tempfile.TemporaryDirectory() as tmp:
            script = ("die() { echo \"$*\" >&2; exit 2; }\nROOT_DIR=%s\n"
                      "docker() { cat >/dev/null; echo \"docker $*\"; echo 'person@example.com' >&2; return %d; }\n"
                      "case hub-check in\n%s\nesac\n" % (tmp, code, BLOCK))
            return subprocess.run(["bash", "-c", script, "x", *args], capture_output=True, text=True)

    def test_runs_as_the_hub_s_own_user_and_passes_wait_on(self):
        self.assertEqual(self.run_block().stdout, "docker compose exec -T -u pulsar app python -\n")
        self.assertEqual(self.run_block("wait").stdout, "docker compose exec -T -u pulsar app python - wait\n")

    def test_takes_nothing_else(self):
        for args in (("now",), ("wait", "more"), ("$(id)",)):
            r = self.run_block(*args)
            self.assertEqual((r.returncode, r.stdout), (2, ""), args)

    def test_error_output_never_reaches_the_log_and_the_answer_is_the_exit_code(self):
        for code, extra in ((0, ""), (1, ""), (137, "hub check: could not run\n")):
            r = self.run_block(code=code)
            self.assertEqual((r.returncode, r.stderr), (code, ""))
            self.assertTrue(r.stdout.endswith(extra))
            self.assertEqual("could not run" in r.stdout, bool(extra))


class Workflows(unittest.TestCase):
    def test_the_live_look_never_runs_for_a_pull_request(self):
        live = WORKFLOW[WORKFLOW.index("\n  live:"):]
        self.assertIn("if: github.repository == 'RokctAI/PlatformStack' && github.event_name == 'workflow_dispatch'", live)
        self.assertNotIn("MASTER_VPS", WORKFLOW[:WORKFLOW.index("\n  live:")])

    def test_each_deploy_ends_with_it_and_it_never_fails_the_deploy(self):
        after = BUILD[BUILD.index("- name: Sign-in smoke check"):]
        step = after[after.index("- name: Look inside the hub"):after.index("- name: Save Master VPS host key")]
        self.assertIn("RUN hub-check wait || echo \"::warning title=Hub check::", step)


class Parts(unittest.TestCase):
    def test_finds_only_the_hub_s_own_processes(self):
        running = check()["running"]
        with tempfile.TemporaryDirectory() as tmp:
            proc = pathlib.Path(tmp)
            (proc / "stat").write_text("cpu 1 2\nbtime 1000\n")
            tick = os.sysconf("SC_CLK_TCK")
            for pid, argv in ((1, ["/bin/sh", "/usr/local/bin/pulsar-entrypoint", "all"]),
                              (7, ["flock", "/srv/pulsar/run/scheduler.lock", "pulsar-entrypoint", "scheduler"]),
                              (8, ["python", "-m", "pulsar.ignition", "--root", "/srv/pulsar", "worker", "--engine", "pulsar"])):
                (proc / str(pid)).mkdir()
                (proc / str(pid) / "cmdline").write_text("\0".join(argv) + "\0")
                (proc / str(pid) / "stat").write_text("%d (a (b) c) S %s %d 0\n" % (pid, "0 " * 18, 50 * tick))
            self.assertEqual(running("worker", str(proc)), datetime.datetime(1970, 1, 1, 0, 17, 30))
            self.assertIsNone(running("scheduler", str(proc)))  # still waiting for the old hub to let go

    def test_waits_for_the_first_timed_job_only_when_asked(self):
        ns, asked = check(), []

        class Database:
            def one(self, sql, params):
                asked.append(params[0])
                return {"x": 1} if len(asked) == 3 else None
        clock = [0.0]
        ns["time"] = types.SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        since = datetime.datetime(2026, 12, 23, 1, 0)
        self.assertFalse(ns["first_job_done"](Database(), since, 0))
        self.assertEqual((asked, clock), (["2026-12-23 01:00:00"], [0.0]))
        self.assertTrue(ns["first_job_done"](Database(), since, 200))
        self.assertEqual(clock, [15.0])
        asked[:] = [None] * 9
        self.assertFalse(ns["first_job_done"](Database(), since, 200))
        self.assertEqual(clock, [215.0])

    def test_how_often(self):
        how = check()["how_often"]
        self.assertEqual([how(s) for s in ("*/4 * * * *", "0/5 * * * *", "* * * * *", "0 * * * *", "25 0 * * *", "0 0 * * 0", "0 0 1 * *")],
                         ["every few minutes"] * 3 + ["hourly", "daily", "weekly", "monthly or yearly"])

    def test_a_part_that_fails_says_the_kind_of_error_only(self):
        ns = check()

        def fail():
            raise ValueError("no mail for person@example.com")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ns["part"]("mail", fail)
        self.assertEqual(out.getvalue(), "mail: could not read (ValueError)\n")
        self.assertEqual(ns["bad"], ["mail could not be read"])

    def hub_with(self, rows, accounts=0):
        """What the check says of a hub whose own code gives these answers (None: a version without that code)."""
        ns, out, hub = check(), io.StringIO(), types.ModuleType("pulsar")
        hub.__path__ = []
        mods = {"pulsar": hub}
        if rows is not None:
            own = hub.own_records = mods["pulsar.own_records"] = types.ModuleType("pulsar.own_records")
            own.__spec__ = importlib.machinery.ModuleSpec("pulsar.own_records", None)
            own.look, own.own_card_accounts = lambda store: rows, lambda store: accounts
        with mock.patch.dict(sys.modules, mods), contextlib.redirect_stdout(out):
            if rows is None:
                sys.modules.pop("pulsar.own_records", None)
            ns["part"]("records for the hub admin", ns["for_the_admin"], None)
        return out.getvalue(), ns["bad"]

    def test_records_for_the_hub_admin_are_a_number_here(self):
        self.assertEqual(self.hub_with([], 1), ("records for the hub admin: 0; businesses with a card account of their own: 1\n", []))
        rows = [("acme", "Thing", {"name": "person@example.com", "owner": "Thandi"})] * 2
        self.assertEqual(self.hub_with(rows), ("records for the hub admin: 2; businesses with a card account of their own: 0\n",
                                               ["the hub admin has records to look at, told by email"]))
        self.assertEqual(self.hub_with(None), ("records for the hub admin: not in this version of the hub yet\n", []))

    def websites(self, answers):
        """What the check says of our websites when they answer so; `answers` gets the address and the name it came under."""
        ns, out, asked = check(), io.StringIO(), []

        def get(url, timeout, headers=None):
            asked.append(url)
            said = answers(url, (headers or {}).get("User-Agent"))
            if isinstance(said, Exception):
                raise said
            return types.SimpleNamespace(status_code=said)
        layers = json.dumps([["AI", "Model gateway", "http://model-gateway:8080/health"], ["Websites", "shop.example", "https://shop.example/"],
                             ["Websites", "shop.example/funding", "https://shop.example/funding"], ["Payments", "Cards", "https://pay.example/"]])
        with mock.patch.dict(os.environ, {"STATUS_LAYERS": layers}), contextlib.redirect_stdout(out):
            ns["own_websites"](get)
        self.assertEqual(asked, ["https://shop.example/"] * 2 + ["https://shop.example/website-chat.json"] * 2)  # our own websites only, each page under both names
        return out.getvalue(), ns["bad"]

    def test_a_website_of_ours_that_turns_the_hub_away_shows(self):
        out, bad = self.websites(lambda url, name: 200 if name else 403)
        self.assertEqual(out, "our website shop.example/, asked for by the hub: 403, under another name: 200\n"
                              "our website shop.example/website-chat.json, asked for by the hub: 403, under another name: 200\n")
        self.assertEqual(bad, ["one of our own websites turns the hub away"])

    def test_websites_that_open_or_are_away_are_no_fault_of_the_hub(self):
        self.assertEqual(self.websites(lambda url, name: 404 if url.endswith("json") else 200)[1], [])
        out, bad = self.websites(lambda url, name: ValueError("no answer for person@example.com"))
        self.assertIn("asked for by the hub: ValueError, under another name: ValueError\n", out)
        self.assertEqual((bad, "person@" in out), ([], False))


SECRETS = ("person@example.com", "Dear Thandi", "sip.secret.example", "Thandi", "hub-check.example.test")


@unittest.skipUnless(os.environ.get("PULSAR_SRC") and os.environ.get("HUB_CHECK_PG_PORT"), "needs the hub's code and a Postgres")
class RealHub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        src, root = os.environ["PULSAR_SRC"], pathlib.Path(cls.tmp.name)
        cls.pg = "postgresql://%%s@127.0.0.1:%s/%%s" % os.environ["HUB_CHECK_PG_PORT"]
        cls.pw = os.environ.get("HUB_CHECK_PG_PASSWORD", "x")
        cls.env = {**os.environ, "PULSAR_SDK_ROOT": src, "PYTHONPATH": src + "/core/pulsar", "IGNITION_ROOT": str(root),
                   "IGNITION_DB_HOST": "127.0.0.1", "IGNITION_DB_PORT": os.environ["HUB_CHECK_PG_PORT"],
                   "IGNITION_DB_ROOT_USER": "postgres", "IGNITION_DB_ROOT_PASSWORD": cls.pw, "IGNITION_ADMIN_PASSWORD": "not-a-secret",
                   "PULSAR_ROLE": "hub", "PULSAR_SITE": "hub-check.example.test", "HUB_COMPANY_NAME": "Sticks Platforms",
                   "HUB_COMPANY_ABBR": "SP", "HUB_COMPANY_CURRENCY": "ZAR", "HUB_COMPANY_COUNTRY": "South Africa"}
        (root / "sites").mkdir()
        (root / "sites/common_site_config.json").write_text('{"db_type": "postgres"}')
        (root / "sites/apps.txt").touch()
        r = subprocess.run([sys.executable, "-m", "pulsar.ignition", "--root", str(root), "new-site", "hub-check.example.test",
                            "--persona", "control", "--engine", "pulsar"], env=cls.env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        cls.conf = json.loads((root / "sites/hub-check.example.test/site_config.json").read_text())
        cls.role = cls.conf["db_name"]
        sys.path.insert(0, src + "/core/pulsar")
        cls.addClassCleanup(cls.drop, cls.role, True)
        cls.py("from pulsar.ignition import pulsar_api as a\nfrom pulsar import db, queue\nimport os\n"
               "q = queue.Queue(db.connect(a.db_url(os.environ['IGNITION_ROOT'], os.environ)))\n"
               "q.tick(a.scheduler_entries(os.environ))")
        for role in ("worker", "scheduler"):  # processes that look like the hub's own
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "pulsar.ignition", role])
            cls.addClassCleanup(p.wait)
            cls.addClassCleanup(p.kill)

    @classmethod
    def py(cls, code, **env):
        r = subprocess.run([sys.executable, "-c", code], env={**cls.env, **env}, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        return r.stdout

    @classmethod
    def admin(cls, dbname="postgres"):
        import psycopg
        return psycopg.connect(cls.pg % ("postgres:" + cls.pw, dbname), autocommit=True)

    @classmethod
    def drop(cls, name, role=False):
        with cls.admin() as c:
            c.execute('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name)
            if role:
                c.execute('DROP ROLE IF EXISTS "%s"' % name)

    def setUp(self):
        self.name = "hubcheck_%d_%s" % (os.getpid(), self._testMethodName[5:30])
        with self.admin() as c:
            c.execute('CREATE DATABASE "%s" TEMPLATE "%s" OWNER "%s"' % (self.name, self.role, self.role))
        self.addCleanup(self.drop, self.name)
        self.url = self.pg % (self.role + ":" + self.conf["db_password"], self.name)
        self.sql = self.admin(self.name)
        self.addCleanup(self.sql.close)
        self.now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
        self.job(method="pulsar.frappe_jobs_v16.flush_email_queue", status="done", locked_at=self.at(seconds=30))
        self.doc("Telephony Settings", "Telephony Settings", sip_domain="sip.secret.example")

    def at(self, **ago):
        return (self.now - datetime.timedelta(**ago)).strftime("%Y-%m-%d %H:%M:%S")

    def job(self, **over):
        row = {"id": os.urandom(8).hex(), "method": "a.b", "kwargs": "{}", "queue": "default", "status": "queued",
               "run_at": self.at(), "attempts": 1, "max_attempts": 4, "created": self.at(), **over}
        self.sql.execute("INSERT INTO pulsar_queue (%s) VALUES (%s)" % (", ".join(row), ", ".join(["%s"] * len(row))), list(row.values()))

    def doc(self, doctype, name, tenant=None, **data):
        row = {"doctype": doctype, "name": name, "data": json.dumps({"doctype": doctype, "name": name, **data})}
        if tenant:
            row["tenant"] = tenant
        self.sql.execute('INSERT INTO "tabPulsar Document" (%s) VALUES (%s)' % (", ".join(row), ", ".join(["%s"] * len(row))),
                         list(row.values()))

    def mail(self, name, tenant=None, **over):
        old = datetime.datetime.now() - over.pop("age", datetime.timedelta())
        self.doc("Email Queue", name, tenant, **{"status": "Not Sent", "creation": old.isoformat(sep=" "), "modified": old.isoformat(sep=" "),
                                                 "priority": 1, "sender": "person@example.com", "subject": "Dear Thandi", "message": "Thandi", **over})

    def fingerprint(self):
        out = []
        for (t,) in self.sql.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY 1").fetchall():
            out.append((t, self.sql.execute('SELECT md5(COALESCE(string_agg(x::text, \'\' ORDER BY x::text), \'\')) FROM "%s" x' % t).fetchone()))
        return out + self.sql.execute("SELECT indexname FROM pg_indexes ORDER BY 1").fetchall()

    def look(self, *args, **env):
        """(exit code, what it printed). Every look also checks that nothing changed and nothing private is said."""
        before = self.fingerprint()
        r = subprocess.run([sys.executable, "-", *args], input=SOURCE, env={**self.env, "IGNITION_DB_URL": self.url, **env},
                           capture_output=True, text=True, cwd=self.tmp.name)
        self.assertEqual(self.fingerprint(), before)
        for word in SECRETS:
            self.assertNotIn(word, r.stdout)
        self.assertIn(r.returncode, (0, 1), r.stderr[-1500:])
        return r.returncode, r.stdout

    def test_a_healthy_hub(self):
        code, out = self.look()
        self.assertEqual(code, 0, out)
        for line in ("job worker running: yes, scheduler running: yes", "never seen by the scheduler: 0, late: 0\n",
                     "tables missing: 0 of 5", "steps of the last update not done: 0 of", "every ready-made automation off: yes (on: 0)",
                     "our phone host filled in: yes", "one site for every business: no\n", "mail waiting in the hub: 0,", "needs a look: nothing"):
            self.assertIn(line, out)
        self.assertRegex(out, r"\nrecords for the hub admin: (0; businesses with a card account of their own: 0|not in this version of the hub yet)\n")

    def test_the_database_refuses_a_write(self):
        code = SOURCE.replace("if __name__ ==", "if 0 and __name__ ==") + (
            "\nfrom pulsar.sql_store import SqlStore\nstore = SqlStore(connect())\n"
            "try:\n    store.insert('ToDo', {'name': 'x'})\nexcept Exception as e:\n    print('refused', 'read-only' in str(e))\n")
        self.assertEqual(self.py(code, IGNITION_DB_URL=self.url).strip(), "refused True")

    def test_timed_jobs_that_stopped(self):
        self.sql.execute("DELETE FROM pulsar_queue")
        self.sql.execute("UPDATE pulsar_cron SET last_slot = %s WHERE spec = '0 * * * *'", [self.at(hours=5)])
        self.sql.execute("DELETE FROM pulsar_cron WHERE method = 'pulsar.frappe_jobs_v16.flush_email_queue'")
        self.job(run_at=self.at(minutes=40), last_error="KeyError (error Thandi)")
        self.job(status="running", locked_at=self.at(minutes=25))
        self.job(status="failed", locked_at=self.at(hours=2), last_error="Thandi")
        code, out = self.look()
        self.assertEqual(code, 1)
        self.assertIn("a timed job finished since the hub started: no", out)
        self.assertRegex(out, r"never seen by the scheduler: 1, late: (\d+), hourly \1\n")
        self.assertIn("jobs in the last 24 hours: 0 finished, 1 given up after every try", out)
        self.assertIn("jobs now: 1 waiting more than 10 minutes, 1 to be tried again, 1 running more than 10 minutes", out)
        self.assertIn("some timed jobs are late", out)
        self.assertIn("jobs wait longer than they should", out)

    def test_an_update_that_did_not_finish(self):
        self.sql.execute("DELETE FROM pulsar_migrations WHERE name = (SELECT MIN(name) FROM pulsar_migrations)")
        self.sql.execute("DROP TABLE pulsar_cache")
        code, out = self.look()
        self.assertEqual(code, 1)
        self.assertIn("tables missing: 1 of 5", out)
        self.assertIn("steps of the last update not done: 1 of", out)
        self.assertIn("needs a look: the last update did not finish\n", out)

    def test_mail(self):
        hours, days = (lambda n: datetime.timedelta(hours=n)), (lambda n: datetime.timedelta(days=n))
        self.mail("new")
        self.mail("later", age=hours(2), send_after=(datetime.datetime.now() + hours(1)).isoformat(sep=" "))
        self.assertEqual(self.look()[0], 0)  # neither of these is late
        self.mail("due", age=hours(2))
        self.mail("old", age=days(4))
        self.mail("bad-date", creation="someday")
        self.mail("bad-priority", priority="soon")
        self.mail("stuck", age=hours(1), status="Sending")
        self.mail("gave-up", status="Error")
        self.mail("sent", status="Sent")
        self.mail("sent-long-ago", age=days(3), status="Sent")
        code, out = self.look()
        self.assertEqual(code, 1)
        self.assertIn("mail waiting in the hub: 6, should have gone by now: 2, older than three days: 1, oldest 96 hours", out)
        self.assertIn("which holds up the rest: 2, stuck while sending: 1", out)
        self.assertIn("queued mail in the last 24 hours: 1 sent, 1 given up", out)
        self.assertIn("needs a look: mail waits in the hub\n", out)

    def test_automations(self):
        self.doc("Ready Automation", "one", on=1)
        self.doc("Ready Automation", "two", on=0)
        self.doc("Automation Flow", "READY-one-1", enabled=1, ready_automation="one")
        self.doc("Automation Flow", "READY-two-1", enabled=0, ready_automation="two")
        self.doc("Automation Flow", "Thandi", enabled=1)
        self.doc("Automation Message", "m1", status="Waiting", to="person@example.com")
        self.doc("Automation Message", "m2", status="Sent", to="person@example.com")
        code, out = self.look()
        self.assertEqual(code, 0, out)  # told, and no fault
        self.assertIn("every ready-made automation off: no (on: 1)", out)
        self.assertIn("messages to customers: 1 waiting, 1 sent; other automations on: 1", out)

    def left(self, *args, **env):
        code, out = self.look(*args, **env)
        self.assertEqual(code, 0, out)  # told, and no fault
        found = re.search(r"whose owner deleted their account: (\w+), one that staff should check for that: (\w+)\n"
                          r"a business still here that was removed for not paying: (\w+)\n", out)
        return found.groups()

    def plan(self, name, status, *events, tenant=None, **over):
        self.doc("Company Subscription", name, tenant, status=status, customer="Thandi", **over)
        for n, (day, old, new, reason) in enumerate(events):
            self.doc("Lifecycle Event", "%s-%d" % (name, n), tenant, subscription=name, at="2026-12-%02d 08:00:00" % day,
                     from_state=old, to_state=new, reason=reason)

    def test_a_business_whose_owner_left(self):
        deleted = "Account deleted by its owner"
        self.assertEqual(self.left(), ("no", "no", "no"))
        self.plan("paid", "Active")
        self.plan("erased", "Dropped", (1, "Active", "Canceled", deleted), lifecycle_state="Removed")
        self.plan("came-back", "Canceled", (1, "Active", "Canceled", deleted), (9, "Active", "Canceled", "Canceled by Thandi"))
        self.assertEqual(self.left(), ("no", "no", "no"))
        self.plan("left", "Canceled", (9, "Active", "Canceled", deleted), (10, "Canceled", "Canceled", "Thandi looked"))
        self.assertEqual(self.left(), ("yes", "no", "no"))

    def test_a_business_left_for_staff_or_removed(self):
        self.plan("asked", "Active", (3, "Active", "Active", "An account under the owner's email was deleted, but that email was never "
                                                           "confirmed; staff to check"))
        self.assertEqual(self.left(), ("no", "yes", "no"))
        self.plan("removed", "Past Due", lifecycle_state="Removed")
        self.assertEqual(self.left(), ("no", "yes", "yes"))

    def test_a_test_customer_that_a_check_left(self):
        self.doc("Customer", "Thandi", customer_name="Thandi", customer_primary_email="thandi@shop.co.za")
        self.assertIn("a test customer is there: no\n", self.look()[1])
        for n, over in enumerate(({"customer_name": "Signup Check 0a1b2c"}, {"customer_name": "Probe Zz Check"},
                                  {"customer_name": "Thandi", "customer_primary_email": "Person@Example.com"},
                                  {"customer_name": "Thandi", "customer_primary_email": "a@made.example"})):
            self.doc("Customer", "left-%d" % n, **over)
            code, out = self.look()
            self.assertEqual(code, 1, over)
            self.assertIn("a test customer is there: yes\n", out)
            self.assertIn("needs a look: a check left a test customer behind\n", out)
            self.sql.execute("DELETE FROM \"tabPulsar Document\" WHERE name = 'left-%d'" % n)

    def test_no_phone_host(self):
        self.sql.execute("DELETE FROM \"tabPulsar Document\" WHERE doctype = 'Telephony Settings'")
        code, out = self.look()
        self.assertEqual(code, 1)
        self.assertIn("our phone host filled in: no", out)

    def test_no_database(self):
        code, out = self.look(IGNITION_DB_URL=self.url.replace(self.name, "gone"))
        self.assertEqual((code, out), (1, "the hub's records: could not open (OperationalError)\n"))

    def one_site(self):
        """Moves this hub to the one site, with one business beside Sticks Platforms; returns what its programs run with."""
        one = {"PULSAR_MULTI_TENANT": "1", "IGNITION_DB_URL": self.url}
        self.py("from pulsar import business_mode_move as m, db\nimport os\nd = db.connect(os.environ['IGNITION_DB_URL'])\n"
                "m.move(d, 'sticks-platforms')", IGNITION_DB_URL=self.url)
        self.py("from pulsar.ignition import pulsar_api as a, pulsar_site as s\nfrom pulsar import db, queue, tenant_hosts, tenancy\nimport os\n"
                "d = db.connect(os.environ['IGNITION_DB_URL'])\nreg = a.make_registry(d)\n"
                "h = tenant_hosts.hosts_for_store(reg.store)\n[h.add(k) for k in ('sticks-platforms', 'acme')]\n"
                "s.migrate_businesses(reg, d, os.environ)\ntenant_hosts.tick_all(queue.Queue(d), a.scheduler_entries(os.environ), reg.store)", **one)
        return one

    def test_a_backup_that_failed_reaches_the_hub_s_admin(self):
        """What the server itself sends every morning (platform/backup/look.sh tell, agent queue item 900), into a real hub,
        and from there the email that the hub's own five minute job makes of it."""
        here = pathlib.Path(tempfile.mkdtemp(dir=self.tmp.name))
        for name, text in (("docker", '[ "$1" = ps ] && { echo platform-app-1; exit; }\n[ "$1 $2 $3 $4 $5 $6 $7" = "exec -i -u pulsar platform-app-1 python -" ]'
                                      ' || exit 9\nshift 7\nexec "$HUB_PYTHON" - "$@"\n'), ("systemctl", "echo active\n")):
            (here / name).write_text("#!/usr/bin/env bash\n" + text)
            (here / name).chmod(0o755)
        for make in (dict, self.one_site):  # a hub of its own, then the same one moved to the one site
            site = make()
            state = here / ("state-one" if site else "state")
            env = {**self.env, "IGNITION_DB_URL": self.url, **site, "HUB_PYTHON": sys.executable, "PATH": "%s:%s" % (here, os.environ["PATH"]),
                   "ROKCT_BACKUP_STATE": str(state), "ROKCT_BACKUP_TELL_WAIT": "0", "ROKCT_BACKUP_ENV": str(here / "none")}
            state.mkdir()
            r = subprocess.run(["bash", str(ROOT / "platform/backup/look.sh"), "tell"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            mails = json.loads(self.py(
                "from pulsar import db, error_watch, tenancy\nfrom pulsar.ignition import pulsar_api\nimport contextlib, json, os\n"
                "reg = pulsar_api.make_registry(db.connect(os.environ['IGNITION_DB_URL']))\nreg.conf = {'app_role': 'control'}\n"
                "mails = []\nreg.sendmail = lambda **kw: mails.append(kw)\n"
                "with tenancy.use(tenancy.PLATFORM) if tenancy.enabled() else contextlib.nullcontext():\n    error_watch.run(reg)\n"
                "print(json.dumps(mails))", **{**site, "IGNITION_DB_URL": self.url, "IGNITION_ADMIN_EMAIL": "admin@example.com"}))
            self.assertEqual([m["recipients"] for m in mails], [["admin@example.com"]])
            self.assertIn("The nightly backup needs a look", mails[0]["subject"])
            self.assertIn("there is no whole copy; no copy was ever opened again to test it. Everything goes on working", mails[0]["message"])

    def test_a_full_disk_reaches_the_hub_s_admin(self):
        """The server's watch over its own disk (platform/room/make_room.sh), as above, on a disk that says it is 80 percent full."""
        here = pathlib.Path(tempfile.mkdtemp(dir=self.tmp.name))
        for name, text in (("docker", 'case "$1" in ps) echo platform-app-1; exit ;; exec) ;; *) exit 1 ;; esac\n'
                                      '[ "$2 $3 $4 $5 $6 $7" = "-i -u pulsar platform-app-1 python -" ] || exit 1\nshift 7\nexec "$HUB_PYTHON" - "$@"\n'),
                           ("df", 'printf "used avail use iuse\\n60000000000 15000000000 80%% 10%%\\n"\n')):
            (here / name).write_text("#!/usr/bin/env bash\n" + text)
            (here / name).chmod(0o755)
        for make in (dict, self.one_site):
            site = make()
            env = {**self.env, "IGNITION_DB_URL": self.url, **site, "HUB_PYTHON": sys.executable, "PATH": "%s:%s" % (here, os.environ["PATH"]),
                   "ROKCT_ROOM_STATE": str(here / ("one" if site else "own")), "ROKCT_ROOM_ENV": str(here / "none")}
            r = subprocess.run(["bash", str(ROOT / "platform/room/make_room.sh")], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("told the hub's admin: warn", r.stdout)
            mails = json.loads(self.py(
                "from pulsar import db, error_watch, tenancy\nfrom pulsar.ignition import pulsar_api\nimport contextlib, json, os\n"
                "reg = pulsar_api.make_registry(db.connect(os.environ['IGNITION_DB_URL']))\nreg.conf = {'app_role': 'control'}\n"
                "mails = []\nreg.sendmail = lambda **kw: mails.append(kw)\n"
                "with tenancy.use(tenancy.PLATFORM) if tenancy.enabled() else contextlib.nullcontext():\n    error_watch.run(reg)\n"
                "print(json.dumps(mails))", **{**site, "IGNITION_DB_URL": self.url, "IGNITION_ADMIN_EMAIL": "admin@example.com"}))
            self.assertEqual([m["recipients"] for m in mails], [["admin@example.com"]])
            self.assertIn("The server's disk is 80 percent full", mails[0]["subject"])
            self.assertIn("15.0 GB is free. Nothing needs doing now", mails[0]["message"])

    def test_the_one_site(self):
        """After the switch every business has its own rows; the check reads them one business at a time."""
        one = self.one_site()
        code, out = self.look(**one)
        self.assertEqual(code, 0, out)
        self.assertIn("businesses: 2", out)
        self.assertIn("one site for every business: yes\n", out)
        self.assertIn("businesses that the Sticks engine has not taken yet: 0, for more than 10 minutes: 0\n", out)
        self.plan("left", "Canceled", (9, "Active", "Canceled", "Account deleted by its owner"), tenant="sticks-platforms")
        self.assertEqual(self.left(**one), ("yes", "no", "no"))
        self.assertIn("never seen by the scheduler: 0, late: 0\n", out)
        for minutes, late in ((1, 0), (40, 1)):
            self.py("from pulsar.ignition import pulsar_api as a\nfrom pulsar import db, tenancy\nimport datetime, os\n"
                    "s = a.make_registry(db.connect(os.environ['IGNITION_DB_URL'])).store\n"
                    "at = datetime.datetime.now() - datetime.timedelta(minutes=%d)\n"
                    "with tenancy.use(tenancy.PLATFORM):\n"
                    "    s.update('Business', 'acme', dict(s.get('Business', 'acme'), engine_waiting=at.isoformat(sep=' ', timespec='seconds')))"
                    % minutes, **one)
            code, out = self.look(**one)
            self.assertIn("not taken yet: 1, for more than 10 minutes: %d\n" % late, out)
            self.assertEqual((code, "a business has no Sticks yet" in out), (late, bool(late)))
        self.mail("a", "acme", age=datetime.timedelta(hours=3))
        self.doc("Ready Automation", "one", "acme", on=1)
        code, out = self.look(**one)
        self.assertEqual(code, 1)
        self.assertIn("mail waiting in the hub: 1, should have gone by now: 1", out)
        self.assertIn("every ready-made automation off: no (on: 1)", out)
        self.assertNotIn("acme", out)


if __name__ == "__main__":
    unittest.main()
