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

"""The one-site switch (scripts/one_site_switch.sh, queue item 377).

The real script runs behind a stand-in `docker` that keeps a small made-up server (the engine's name for the hub, which
database is moved, what runs) and records every call. The tests see that nothing starts without today's words, that a
refusal changes nothing, that the steps run in order, that a failure at any step puts everything back, that a switch cut
off halfway is finished by the way back, and that no secret reaches the (public) log."""
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "platform/scripts/one_site_switch.sh"
WRAPPER = ROOT / "platform/scripts/pulsar_deploy_run.sh"
WORKFLOWS = ROOT / ".github/workflows"
TODAY = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
SWITCH, BACK = "switch " + TODAY, "go back " + TODAY
NOT_FOR_LOGS = "admin-password-not-for-logs"
ENV = "DB_PASSWORD=db-password-not-for-logs\nADMIN_EMAIL=owner@example.org\nADMIN_PASSWORD=%s\n" % NOT_FOR_LOGS
ENGINE_ENV = "HUB_ADMIN_EMAIL=owner@example.org\nSTICKS_HUB_SITE=platform.usesticks.com\n"

FAKE_DOCKER = r"""#!/usr/bin/env -S python3 -SE
import json, os, pathlib, re, signal, subprocess, sys
fake = pathlib.Path(os.environ["FAKE"])
args = sys.argv[1:]
line = " ".join(args)
with open(fake / "calls", "a") as f:
    f.write(json.dumps(args) + "\n")
server = json.loads((fake / "server").read_text())
def save(**kw):
    server.update(kw); (fake / "server").write_text(json.dumps(server))
def out(x="", code=0):
    print(x); sys.exit(code)
word = os.environ.get("FAIL_AT")
broken = bool(word and re.search(word, line) and not (fake / "failed").exists())
if broken:
    (fake / "failed").touch()
    how = os.environ.get("FAIL_HOW", "before")
    if how == "before":
        sys.stderr.write("RuntimeError: broken on purpose for owner@example.org\n"); sys.exit(1)
    if how == "stop":  # somebody ends it: the script gets TERM and the step still finishes
        os.kill(os.getsid(0), signal.SIGTERM)  # the worker leads its own session
    if how == "cut":  # the whole run dies, as when the server restarts
        os.killpg(os.getpgid(os.getppid()), signal.SIGKILL)
import atexit
if broken:  # after: the work was done, the answer was lost
    sys.exit = lambda code=0: (sys.stdout.flush(), os._exit(1))
rest = args[1:]
if args[0] == "compose":
    what = rest[0]
    if what == "ps": out("live-app" if server["hub_up"] else "")
    if what == "config": out("      PULSAR_MULTI_TENANT: ''" if not server.get("old_compose") else "nothing")
    if what == "up":
        if "app" in rest:
            save(hub_up=True, hub_mode="PULSAR_MULTI_TENANT=1" in pathlib.Path(".env").read_text())
        out()
    if what == "exec": out()
    if what == "run":
        if "db_name" in line: out("p_hub_1")
        if "pulsar.business_mode_move" in args:
            if server["moved"]: out(json.dumps({"already": True}))
            save(moved=True); out(json.dumps({"documents": 4200}))
        if "platform-admin" in args: out(json.dumps({"platform_admins": 1, "created": 1}))
        if "hosts" in args: out("sp.usesticks.com")
        out("{}")
if args[0] == "inspect":
    if "RestartCount" in line: out("true 0")
    if ".Mounts" in line: out(fake / "vol" / ("engine" if "/data" in line else "hub"))
    if "Health" in line: out(server.get("health", "healthy"))
    if ".Config.Image" in line: out("hub:latest")
    out("sha256:one")
if args[0] == "image": out(server.get("newest", "sha256:one"))
if args[0] == "info": out(str(fake))
if args[0] == "stop": save(hub_up=False); out("live-app")
if args[0] in ("ps", "volume", "network", "run", "rm", "cp"): out()
if args[0] == "exec":
    p = rest[:]
    while p and p[0].startswith("-"):
        p = p[1:] if p[0] == "-i" else p[2:]
    box, prog = p[0], p[1:]
    if prog[0] == "pg_isready": out()
    if prog[0] == "pg_dump": out("PGDMP " + json.dumps({"moved": server["moved"], "db": args[-1]}))
    if prog[0] == "pg_restore":
        dump = sys.stdin.read()
        if "-C" in prog: save(moved=json.loads(dump[6:])["moved"], hub_db=True)
        out()
    if prog[0] == "sh" and "/internal/" in line:
        if "drain" in line:
            save(drained=True); out(json.dumps({"draining": True, "active_runs": server.get("runs", 0)}))
        save(drained=False); out(json.dumps({"draining": False}))
    if prog[0] == "node":
        old, new, site = prog[prog.index("rename-tenant") + 1:][:3]
        if "--check" in args:
            if server["name"].split()[0] != old:
                sys.stderr.write("Error: no such tenant\n"); sys.exit(1)
            out(json.dumps({"changes": {"chats": 12}}))
        if not server["drained"] or server["name"].split()[0] != old:
            sys.stderr.write("Error: drain the engine first\n"); sys.exit(1)
        save(name=new + " " + site); out(json.dumps({"tenant": new}))
    if prog[0] == "grep": sys.exit(1 if server.get("old_image") else 0)
    if prog[0] == "python":
        if "pulsar.one_site_ready" in prog:
            if server.get("not_in_it") is None: sys.exit(0)
            out(server["not_in_it"], 1)
        if "own_admin" in line: sys.exit(1 if server.get("no_own_admin") else 0)
        if "_at_home" in line: sys.exit(1 if server.get("no_home") else 0)
        if "two_factor_login" in line: sys.exit(1 if server.get("no_reset") else 0)
        if "register-all" in prog: out(json.dumps({"sticks-platforms": {"organization": "org-1"}}))
        out("HTTP 200")
    if prog[0] == "psql":
        sql = prog[prog.index("-c") + 1] if "-c" in prog else sys.stdin.read()
        if "ALTER DATABASE" in sql: save(hub_db=False, aside=server["aside"] + 1, moved=False)
        elif "query_to_xml" in sql: print("public.docs|42")
        elif "FROM pg_database WHERE datname" in sql and "count(*)" in sql: print(1 if server["hub_db"] or "p_hub_1" not in sql else 0)
        elif "pg_database_size" in sql: print(os.environ.get("DB_SIZE", "1000000"))
        elif "pg_get_userbyid" in sql: print("p_hub_1")
        elif "tenant || ' ' || site" in sql: print(server["name"])
        elif 'FROM "user" u' in sql: print(1)
        elif "org_id" in sql: print("org-1")
        elif "column_name = 'tenant'" in sql: print(1 if server["moved"] else 0)
        elif "Docker Instance" in sql: print(0)
        elif "PayFast Signup" in sql: print(server.get("paid", 0) if ">= '%s" % server.get("paid_since", "") in sql else "?")
        elif "doctype = 'Business'" in sql: print(server.get("businesses", 0))
        elif "pg_roles" in sql: print("p_hub_1")
        out()
sys.stderr.write("fake docker: not handled: %s\n" % args); sys.exit(1)
"""
FAKE_CURL = "#!/bin/sh\nprintf %s \"${CURL_CODE:-200}\"\n"


class Switch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.fake = self.tmp / "fake"
        self.platform = self.tmp / "platform"
        self.state, self.backups = self.tmp / "state", self.tmp / "backups"
        for d in ("fake", "bin", "platform/sites/routes", "certs/sp.usesticks.com", "work", "run"):
            (self.tmp / d).mkdir(parents=True)
        for name, body in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
            (self.tmp / "bin" / name).write_text(body)
            (self.tmp / "bin" / name).chmod(0o755)
        (self.platform / "docker-compose.yml").write_text("services: {}\n")
        (self.platform / ".env").write_text(ENV)
        (self.platform / "engine-hub.env").write_text(ENGINE_ENV)
        (self.tmp / "certs/sp.usesticks.com/fullchain.pem").write_text("x")
        (self.tmp / "meminfo").write_text("MemAvailable: 8000000 kB\n")
        (self.tmp / "backup.env").write_text("BACKUP_PASSPHRASE=x\n")
        for name, text in (("hub/sites/site_config.json", "{}"), ("engine/secrets/content_key", "the-content-key"),
                           ("engine/home/sticks/s1/report.txt", "x"), ("engine/home/sticks/s1/node_modules/a.js", "big")):
            path = self.fake / "vol" / name
            path.parent.mkdir(parents=True)
            path.write_text(text)
        self.server(name="hub platform.usesticks.com", moved=False, hub_db=True, hub_up=True, drained=False, aside=0)
        self.env = dict(os.environ, PATH="%s:%s" % (self.tmp / "bin", os.environ["PATH"]), FAKE=str(self.fake),
                        ONE_SITE_PLATFORM_DIR=str(self.platform), ONE_SITE_BACKUPS=str(self.backups),
                        ONE_SITE_STATE_DIR=str(self.state), ONE_SITE_LOCK_DIR=str(self.tmp / "run"),
                        ONE_SITE_MEMINFO=str(self.tmp / "meminfo"), ONE_SITE_CERTS=str(self.tmp / "certs"),
                        ONE_SITE_BACKUP_ENV=str(self.tmp / "backup.env"), ONE_SITE_WORK_BASE=str(self.tmp / "work"),
                        ONE_SITE_WATCH="0", ONE_SITE_DRAIN_MAX="60", BASH_ENV=str(self.tmp / "quick"))
        (self.tmp / "quick").write_text("sleep() { command sleep 0.02; }\n")
        self.fine = self.server()

    def fresh(self):
        """The made-up server as it was at the start, with nothing kept from an earlier run."""
        (self.fake / "server").write_text(json.dumps(self.fine))
        (self.platform / ".env").write_text(ENV)
        (self.platform / "engine-hub.env").write_text(ENGINE_ENV)
        for path in (self.fake / "failed", self.fake / "calls", self.state / "state"):
            path.unlink(missing_ok=True)

    def server(self, **kw):
        path = self.fake / "server"
        now = json.loads(path.read_text()) if path.exists() else {}
        if kw:
            path.write_text(json.dumps(dict(now, **kw)))
        return dict(now, **kw)

    def run_it(self, *args, **extra):
        r = subprocess.run(["bash", str(SCRIPT), *args], env=dict(self.env, **extra), capture_output=True, text=True, timeout=120)
        self.out = r.stdout + r.stderr
        for word in (NOT_FOR_LOGS, "db-password-not-for-logs", "owner@example.org", "p_hub_1"):
            self.assertNotIn(word, self.out)
        return r.returncode

    def calls(self):
        path = self.fake / "calls"
        return [" ".join(json.loads(x)) for x in path.read_text().splitlines()] if path.exists() else []

    def phase(self):
        path = self.state / "state"
        return re.search(r"^phase=(.*)$", path.read_text(), re.M).group(1) if path.exists() else None

    def env_now(self):
        return sorted((self.platform / ".env").read_text().splitlines())

    def as_before(self):
        s = self.server()
        self.assertEqual((s["name"], s["moved"], s["hub_db"], s["hub_up"], s["drained"]),
                         ("hub platform.usesticks.com", False, True, True, False), self.out)
        self.assertFalse(s.get("hub_mode"))
        self.assertEqual(self.env_now(), sorted(ENV.splitlines()))
        self.assertEqual((self.platform / ".env").stat().st_mode & 0o077, 0)
        self.assertEqual((self.platform / "engine-hub.env").read_text(), ENGINE_ENV)
        self.assertFalse((self.platform / "sites/routes/businesses.list").exists())
        self.assertEqual(list((self.tmp / "work").iterdir()), [])

    CHANGES = re.compile(r"^(stop|cp|run|rm) |^compose (up|exec)|pg_dump|pg_restore|ALTER|DROP|--backup|--apply|/internal/|migrate|platform-admin(?! --help)")

    def nothing_changed(self):
        self.assertEqual([c for c in self.calls() if self.CHANGES.search(c)], [])
        self.assertEqual((self.platform / ".env").read_text(), ENV)

    # ---- it never starts by itself, or by mistake
    def test_without_todays_words_nothing_happens(self):
        yesterday = (datetime.date.fromisoformat(TODAY) - datetime.timedelta(days=1)).isoformat()
        for args in (["switch"], ["switch", "yes"], ["switch", "switch " + yesterday], ["switch", BACK], ["back"], ["back", SWITCH],
                     ["back", "go back " + yesterday], ["now"]):
            self.assertEqual(self.run_it(*args), 1, args)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.state.exists() or self.backups.exists())

    def test_check_is_the_default_and_changes_nothing(self):
        self.assertEqual(self.run_it(), 0, self.out)
        self.assertIn("RESULT: ready. Nothing was changed", self.out)
        self.nothing_changed()
        self.assertIsNone(self.phase())

    def test_what_is_not_ready_stops_the_switch_before_it_changes_anything(self):
        cases = [("PayFast's notices would find nobody", dict(no_home=True)), ("already been moved", dict(moved=True)), ("the hub is unhealthy", dict(health="unhealthy")),
                 ("too old", dict(old_image=True)), ("a new person to their Sticks", dict(no_own_admin=True)),
                 ("lock the owner out", dict(no_reset=True)), ("does not pass", dict(old_compose=True)), ("newer hub image", dict(newest="sha256:two")),
                 ("not in it yet, by queue item: 462 615", dict(not_in_it="462\n615")), ("does not know its own list yet", dict(not_in_it="No module named x")),
                 ("not the hub", dict(name="hub other.example")), ("refuses the rename", dict(name="acme platform.usesticks.com"))]
        for said, change in cases:
            (self.fake / "server").write_text(json.dumps(dict(self.fine, **change)))
            self.assertEqual(self.run_it("switch", SWITCH), 1, said)
            self.assertRegex(self.out, "NOT READY: .*" + re.escape(said))
            self.nothing_changed()

    def test_short_disk_memory_or_no_admin_stop_it_too(self):
        self.assertEqual(self.run_it("switch", SWITCH, DB_SIZE=str(10 ** 15)), 1)
        self.assertIn("not enough disk", self.out)
        (self.tmp / "meminfo").write_text("MemAvailable: 900000 kB\n")
        self.assertEqual(self.run_it("check"), 1)
        self.assertIn("NOT READY: memory", self.out)
        (self.platform / ".env").write_text(ENV.replace("ADMIN_EMAIL=owner@example.org\n", ""))
        self.assertEqual(self.run_it("check"), 1)
        self.assertIn("nobody could sign in", self.out)

    def test_without_its_certificate_the_new_address_must_at_least_reach_this_server(self):
        (self.tmp / "certs/sp.usesticks.com/fullchain.pem").unlink()
        (self.tmp / "bin/getent").write_text('#!/bin/sh\necho "${2%%.*}.example STREAM"\n')  # two names, two addresses
        (self.tmp / "bin/getent").chmod(0o755)
        self.assertEqual(self.run_it("check"), 0, self.out)
        self.assertIn("reaches this server; the switch asks for its certificate first", self.out)
        self.assertEqual(self.run_it("check", CURL_CODE="404"), 1)
        self.assertIn("NOT READY: sp.usesticks.com does not reach the same server", self.out)
        (self.tmp / "bin/getent").write_text('#!/bin/sh\nprintf "9.9.9.$$ STREAM\\n1.1.1.1 STREAM\\n"\n')  # Cloudflare's, in any order
        self.assertEqual(self.run_it("check", CURL_CODE="404"), 0, self.out)

    def test_two_never_overlap_and_a_deploy_goes_first(self):
        import fcntl
        for name, said in (("rokct-one-site.lock", "already running"), ("rokct-deploy.lock", "a deploy is running")):
            with open(self.tmp / "run" / name, "w") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                self.assertEqual(self.run_it("switch", SWITCH), 1)
            self.assertIn(said, self.out)
        self.assertEqual(self.calls(), [])

    # ---- the copy on the server (Ray 2026-12-23: an empty password never stops anything)
    def test_no_password_is_only_a_note(self):
        for text in ("BACKUP_PASSPHRASE=\n", None):
            self.fresh()
            path = self.tmp / "backup.env"
            path.write_text(text) if text else path.unlink()
            self.assertEqual(self.run_it("switch", SWITCH), 0, self.out)
            self.assertIn("nothing leaves it", self.out)
            self.assertNotIn("NOT READY", self.out)

    def test_the_copy_holds_the_key_and_the_files_and_only_root_reads_it(self):
        self.assertEqual(self.run_it("switch", SWITCH), 0, self.out)
        kept, = [p for p in self.backups.iterdir() if p.is_dir()]

        def names(piece):
            with tarfile.open(kept / (piece + ".tar")) as tar:
                return {os.path.normpath(m.name) for m in tar if m.isfile()}
        self.assertEqual(names("engine-secrets"), {"secrets/content_key"})
        self.assertEqual(names("engine-files"), {"home/sticks/s1/report.txt"})
        self.assertEqual(names("hub-files"), {"sites/site_config.json"})
        for path in kept.glob("*.tar"):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path.name)
        self.assertLess(self.out.index("copied and opened again"), self.out.index("step 3 of 12"))

    def test_without_the_key_or_the_files_the_switch_does_not_start(self):
        key = self.fake / "vol/engine/secrets/content_key"
        key.write_text("")
        self.assertEqual(self.run_it("switch", SWITCH), 1)
        self.assertIn("NOT READY: the engine's content key was not found", self.out)
        self.nothing_changed()
        key.write_text("k")
        shutil.rmtree(self.fake / "vol/hub")
        self.assertEqual(self.run_it("switch", SWITCH), 1)
        self.assertIn("were not found", self.out)
        self.nothing_changed()

    def test_a_copy_that_cannot_be_opened_again_stops_it_with_nothing_changed(self):
        (self.tmp / "bin/tar").write_text('#!/bin/sh\ncase "$*" in *-tf*) exit 2;; esac\nexec /usr/bin/env -i /bin/tar "$@"\n')
        (self.tmp / "bin/tar").chmod(0o755)
        self.assertEqual(self.run_it("switch", SWITCH), 1)
        self.assertIn("could not be copied and opened again; nothing was changed", self.out)
        self.nothing_changed()
        self.assertIsNone(self.phase())
        self.assertEqual([p for p in self.backups.iterdir() if p.is_dir()], [])

    def test_only_the_newest_older_copy_stays(self):
        for day in ("01", "02", "03"):
            (self.backups / f"one-site-202612{day}T000000Z").mkdir(parents=True)
        (self.backups / "nightly").mkdir()
        self.assertEqual(self.run_it("switch", SWITCH), 0, self.out)
        left = sorted(p.name for p in self.backups.iterdir() if p.is_dir())
        self.assertEqual(len(left), 3, left)
        self.assertIn("one-site-20261203T000000Z", left)
        self.assertIn("nightly", left)

    # ---- the switch
    def test_the_switch(self):
        self.assertEqual(self.run_it("switch", SWITCH), 0, self.out)
        self.assertIn("RESULT: switched", self.out)
        self.assertEqual(re.findall(r"step (\d+) of 12", self.out), [str(n) for n in range(1, 13)])
        s = self.server()
        self.assertEqual((s["name"], s["moved"], s["hub_up"], s["hub_mode"], s["drained"], s["aside"]),
                         ("sticks-platforms sp.usesticks.com", True, True, True, False, 0))
        env = self.env_now()
        for want in ("PULSAR_MULTI_TENANT=1", "PULSAR_TENANT_BASE_DOMAIN=usesticks.com", "BUSINESS_BASE_DOMAIN=usesticks.com",
                     "ADMIN_PASSWORD=" + NOT_FOR_LOGS):
            self.assertIn(want, env)
        # Sign-up and PayFast keep the platform's address (queue item 259): no other one is set, and no website change follows.
        self.assertNotIn("HUB_PUBLIC_URL", str(env))
        self.assertNotIn("679", self.out)
        self.assertIn("STICKS_HUB_SITE=sp.usesticks.com\n", (self.platform / "engine-hub.env").read_text())
        self.assertEqual((self.platform / "sites/routes/businesses.list").read_text(), "sp.usesticks.com\n")
        self.assertEqual(self.phase(), "switched")
        kept = [p for p in self.backups.iterdir() if p.is_dir()]
        self.assertEqual(len(kept), 1)
        self.assertLessEqual({"env", "hub.rows", "engine.rows", "p_hub_1.pgdump", "sticks_shared.pgdump"}, {p.name for p in kept[0].iterdir()})
        self.assertEqual(kept[0].stat().st_mode & 0o077, 0)

    def test_the_order_backup_proved_before_anything_is_renamed_or_moved(self):
        self.run_it("switch", SWITCH)
        calls = self.calls()
        order = ["/internal/drain", "stop", "pg_dump", "pg_restore", "--backup", "--apply", " migrate", "engine_spaces platform ",
                 "platform-admin$", "up -d --no-deps app", "register-all", "/internal/resume"]
        at, last = [], -1
        for word in order:
            last = next(i for i, c in enumerate(calls) if i > last and re.search(word, c))
            at.append(last)
        self.assertEqual(at, sorted(at))
        self.assertFalse(any("api/method/login" in c and NOT_FOR_LOGS in c for c in calls))

    def test_it_does_not_run_twice(self):
        self.run_it("switch", SWITCH)
        n = len(self.calls())
        self.assertEqual(self.run_it("switch", SWITCH), 1)
        self.assertIn("the switch has already been made", self.out)
        self.assertEqual([c for c in self.calls()[n:] if self.CHANGES.search(c)], [])
        self.assertEqual(self.phase(), "switched")

    # ---- the way back
    STEPS = [(3, "up -d --no-deps ingress"), (4, "/internal/drain"), (5, "^stop"), (6, "pg_dump"), (6, "pg_restore -U postgres -d"),
             (7, "--backup"), (8, "--apply"), (9, " migrate"), (9, "engine_spaces platform "), (9, "platform-admin$"), (9, "engine_spaces hosts"),
             (10, "up -d --no-deps app"), (10, "register-all"), (12, "/internal/resume")]

    def test_a_failure_at_any_step_puts_everything_back(self):
        for how in ("before", "after"):  # after: the step was done, but its answer was lost
            for step, word in self.STEPS:
                if how == "after" and "/internal/" in word:
                    continue  # an answer that came is an answer
                with self.subTest(step=step, word=word, how=how):
                    self.fresh()
                    self.assertEqual(self.run_it("switch", SWITCH, FAIL_AT=word, FAIL_HOW=how), 1, self.out)
                    self.assertIn("STOPPED at step %d of 12" % step, self.out)
                    self.assertIn("RESULT: the switch did not go through; everything is as it was", self.out)
                    self.as_before()
                    self.assertEqual(self.phase(), "back")

    def test_a_public_address_that_does_not_answer_puts_everything_back(self):
        self.assertEqual(self.run_it("switch", SWITCH, CURL_CODE="502"), 1)
        self.assertIn("STOPPED at step 3 of 12", self.out)
        self.as_before()

    def test_sticks_that_keep_working_stop_the_switch(self):
        self.server(runs=3)
        self.assertEqual(self.run_it("switch", SWITCH, ONE_SITE_DRAIN_MAX="3"), 1)
        self.assertIn("Sticks are still working", self.out)
        self.assertNotIn("hub was down", self.out)
        self.as_before()

    def test_stopping_it_halfway_puts_everything_back_and_says_so(self):
        for word in ("--apply", " migrate", "/internal/resume"):
            with self.subTest(word=word):
                self.fresh()
                self.assertEqual(self.run_it("switch", SWITCH, FAIL_AT=word, FAIL_HOW="stop"), 143, self.out)
                self.assertIn("RESULT: the switch did not go through; everything is as it was", self.out)
                self.as_before()

    def test_a_switch_cut_off_halfway_refuses_a_new_one_and_the_way_back_finishes_it(self):
        for word in ("--backup", "--apply", "platform-admin$", "register-all"):
            with self.subTest(word=word):
                self.fresh()
                self.assertNotEqual(self.run_it("switch", SWITCH, FAIL_AT=word, FAIL_HOW="cut"), 0)
                self.assertEqual(self.phase(), "running")
                self.assertEqual(self.run_it("switch", SWITCH), 1)
                self.assertIn("run the way back first", self.out)
                self.assertEqual(self.run_it("back", BACK), 0, self.out)
                for left in (self.tmp / "work").iterdir():  # what the killed run could not remove itself
                    subprocess.run(["rm", "-r", str(left)], check=True)
                self.as_before()
                self.assertEqual(self.phase(), "back")

    def test_back_after_a_finished_switch_keeps_the_moved_database(self):
        self.run_it("switch", SWITCH)
        self.assertEqual(self.run_it("back", BACK), 0, self.out)
        self.as_before()
        self.assertEqual(self.server()["aside"], 1)
        self.assertFalse(any("DROP DATABASE" in c for c in self.calls()))
        self.assertEqual(self.run_it("back", BACK), 1)
        self.assertIn("no switch to go back from", self.out)

    def test_back_refuses_once_businesses_have_signed_up_unless_told(self):
        self.run_it("switch", SWITCH)
        self.server(businesses=2)
        self.assertEqual(self.run_it("back", BACK), 1)
        self.assertIn("2 businesses have signed up", self.out)
        self.assertEqual(self.server()["name"], "sticks-platforms sp.usesticks.com")
        self.assertEqual(self.phase(), "switched")
        self.assertEqual(self.run_it("back", BACK + " and lose new businesses"), 0, self.out)
        self.as_before()

    def test_back_refuses_while_somebody_who_paid_waits_for_their_business(self):
        self.run_it("switch", SWITCH)
        stamp = re.search(r"^stamp=(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z$", (self.state / "state").read_text(), re.M).groups()
        self.server(paid=1, paid_since="%s-%s-%s %s:%s:%s'" % stamp)  # counted from this switch's own start
        self.assertEqual(self.run_it("back", BACK), 1)
        self.assertIn("paid and wait for their business: 1. Going back loses them", self.out)
        self.assertEqual((self.server()["name"], self.phase()), ("sticks-platforms sp.usesticks.com", "switched"))
        self.assertEqual(self.run_it("back", BACK + " and lose new businesses"), 0, self.out)
        self.as_before()

    def test_a_way_back_that_fails_says_so_and_can_run_again(self):
        self.run_it("switch", SWITCH)
        self.assertEqual(self.run_it("back", BACK, FAIL_AT="pg_restore -U postgres --exit-on-error -C"), 1)
        self.assertIn("could not be put back", self.out)
        self.assertEqual(self.phase(), "stuck")
        self.assertEqual(self.run_it("back", BACK), 0, self.out)
        self.as_before()

    def test_status_says_where_it_stands(self):
        self.run_it("status")
        self.assertIn("never run", self.out)
        self.run_it("switch", SWITCH)
        self.run_it("status")
        self.assertIn("phase: switched", self.out)


class HubProbe(unittest.TestCase):
    """The questions asked of the hub in business mode (one_site_lib.sh), against a stand-in hub."""

    def ask(self, **change):
        import http.server
        import threading
        answers = {("sp", "ping"): (200, {}), ("platform", "ping"): (200, {}),
                   ("platform", "api.platform.hub"): (200, {"message": {"site": "https://sp.usesticks.com"}}),
                   ("platform", "login"): (401, {}), ("platform", "control:payfast_itn"): (200, {}),
                   ("platform", "rokct.platform.api"): (200, {"message": [{"name": "Pro"}, {"name": "Team"}]})}
        answers.update({("platform", k): v for k, v in change.items()})

        class Hub(http.server.BaseHTTPRequestHandler):
            def answer(self):
                size = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(size)
                cmd = self.path.rsplit("/", 1)[-1]
                status, body = answers.get((self.headers["Host"].split(".")[0], cmd), (404, {}))
                if cmd == "control:payfast_itn" and self.command != "POST":
                    status = 405
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())
            do_GET = do_POST = answer

            def log_message(self, *args):
                pass
        hub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hub)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        self.addCleanup(hub.server_close)
        self.addCleanup(hub.shutdown)
        lib = ROOT / "platform/scripts/one_site_lib.sh"
        probe = subprocess.run(["bash", "-c", '. "$1"; printf %s "$HUB_PROBE"', "_", str(lib)], capture_output=True, text=True, check=True).stdout
        r = subprocess.run(["python3", "-c", probe.replace("127.0.0.1:8000", "127.0.0.1:%d" % hub.server_port)], capture_output=True,
                           text=True, env={"PATH": os.environ["PATH"], "BASE": "usesticks.com", "WAIT": "1", "no_proxy": "*"})
        return r.returncode, r.stdout + r.stderr

    def test_a_good_hub_passes(self):
        code, out = self.ask()
        self.assertEqual(code, 0, out)
        self.assertIn("plans listed at the platform address: 2", out)

    def test_the_public_calls_at_the_platform_address_must_answer(self):
        for change in ({"rokct.platform.api": (404, {})}, {"rokct.platform.api": (200, {"message": []})},
                       {"control:payfast_itn": (404, {})}, {"api.platform.hub": (404, {})}, {"login": (200, {})}):
            code, out = self.ask(**change)
            self.assertEqual(code, 1, (change, out))


class Wrapper(unittest.TestCase):
    """The root entry point: its paths and root check are pointed at a made-up server."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        for d in ("root/scripts", "run", "etc"):
            (self.tmp / d).mkdir(parents=True)
        (self.tmp / "root/scripts/one_site_switch.sh").write_text('printf "<%s>" "$@"\n')
        (self.tmp / "control.sh").write_text("echo deployed\n")
        text = WRAPPER.read_text().replace('[ "$(id -u)" -eq 0 ]', "true").replace("/run/rokct", str(self.tmp / "run/rokct"))
        text = text.replace("/home/frappe/PlatformStack/platform", str(self.tmp / "root")).replace("/etc/rokct", str(self.tmp / "etc"))
        text = text.replace("/usr/local/lib/pulsar-deploy/control-plane.sh", str(self.tmp / "control.sh"))
        self.wrapper = self.tmp / "wrapper"
        self.wrapper.write_text(text)
        self.wrapper.chmod(0o755)  # it runs itself again for a step that has its turn
        (self.tmp / "etc/one-site").mkdir()

    def run_it(self, *args, stdin=""):
        r = subprocess.run(["bash", str(self.wrapper), *args], input=stdin, capture_output=True, text=True, timeout=60)
        self.out = r.stdout + r.stderr
        return r.returncode

    def test_only_the_right_words_reach_the_script(self):
        self.run_it("one-site-check")
        self.assertEqual(self.out, "<check>")
        self.run_it("one-site-switch", "switch 2027-01-31")
        self.assertEqual(self.out, "<switch><switch 2027-01-31>")
        self.run_it("one-site-back", "go back 2027-01-31 and lose new businesses")
        self.assertEqual(self.out, "<back><go back 2027-01-31 and lose new businesses>")
        for bad in (["one-site-switch"], ["one-site-switch", "yes"], ["one-site-switch", "switch 2027-01-31; id"], ["one-site-switch", ""],
                    ["one-site-back", "switch", "2027-01-31"], ["one-site-check", "x"]):
            self.assertEqual(self.run_it(*bad), 2, bad)
            self.assertNotIn("<", self.out)

    def test_a_deploy_never_touches_a_server_whose_switch_stopped_halfway(self):
        state = self.tmp / "etc/one-site/state"
        for phase, ok in (("running", False), ("stuck", False), ("switched", True), ("back", True)):
            state.write_text("phase=%s\n" % phase)
            for args in (["control-plane", "someone"], ["write-env", "gateway.env"]):
                self.assertEqual(self.run_it(*args, stdin="x\n"), 0 if ok else 2, (phase, args, self.out))
                if not ok:
                    self.assertIn("run its way back first", self.out)

    def test_the_engine_keeps_sticks_platforms_address_after_the_switch(self):
        sent = "HUB_ADMIN_EMAIL=a@example.org\nSTICKS_HUB_SITE=platform.usesticks.com\nSTICKS_ENGINE_URL=https://platform.usesticks.com/sticks-engine\n"
        written = self.tmp / "root/engine-hub.env"
        self.assertEqual(self.run_it("write-env", "engine-hub.env", stdin=sent), 0, self.out)
        self.assertEqual(written.read_text(), sent)
        (self.tmp / "root/.env").write_text("PULSAR_MULTI_TENANT=1\nPULSAR_TENANT_BASE_DOMAIN=usesticks.com\n")
        self.assertEqual(self.run_it("write-env", "engine-hub.env", stdin=sent), 0, self.out)
        self.assertEqual(written.read_text(), sent.replace("SITE=platform.", "SITE=sp."))


class Wiring(unittest.TestCase):
    def test_nothing_but_the_manual_workflow_starts_it(self):
        flow = (WORKFLOWS / "one-site-switch.yml").read_text()
        triggers = flow[flow.index("\non:"):flow.index("\nconcurrency:")]
        self.assertIn("workflow_dispatch:", triggers)
        for other in ("push:", "pull_request", "schedule:", "workflow_run", "workflow_call", "repository_dispatch"):
            self.assertNotIn(other, triggers)
        self.assertIn("default: check", triggers)
        for path in list(WORKFLOWS.glob("*.y*ml")) + list((ROOT / "platform/scripts").glob("*.sh")):
            if path.name in ("one-site-switch.yml", "pulsar_deploy_run.sh", "one_site_switch.sh"):
                continue
            text = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
            self.assertNotRegex(text, r"one-site-(switch|back)|one_site_switch\.sh", path.name)

    def test_the_words_never_become_shell(self):
        flow = (WORKFLOWS / "one-site-switch.yml").read_text()
        run = flow[flow.index("        run: |"):]
        self.assertNotIn("${{", run)
        self.assertIn('RUN "one-site-$ACTION" "$WORDS"', run)

    def test_the_hub_gets_the_business_mode_settings_and_they_are_off_by_default(self):
        compose = (ROOT / "platform/docker-compose.yml").read_text()
        for key in ("PULSAR_MULTI_TENANT", "PULSAR_TENANT_BASE_DOMAIN"):
            self.assertIn("%s: ${%s:-}" % (key, key), compose)

    def test_the_hub_is_asked_by_its_own_name(self):
        # On one site for every business, 127.0.0.1 is nobody's address: the hub would never be healthy or start its worker.
        for name in ("Dockerfile", "entrypoint.sh"):
            text = (ROOT / "platform/pulsar" / name).read_text()
            asks = [line for line in text.splitlines() if "/api/method/ping" in line]
            self.assertTrue(asks and all("os.environ.get('PULSAR_SITE')" in line for line in asks), name)

    def test_the_entrypoint_serves_the_one_site_only_in_business_mode(self):
        text = (ROOT / "platform/pulsar/entrypoint.sh").read_text()
        part = text[text.index('case "$(printf %s "${PULSAR_MULTI_TENANT:-}"'):]
        part = part[:part.index("esac") + 4]
        for mode, want in (("", ""), ("0", ""), ("1", "p.example"), ("True", "p.example")):
            r = subprocess.run(["sh", "-c", part + '\nprintf %s "${IGNITION_SITE:-}"'], capture_output=True, text=True,
                               env={"PATH": os.environ["PATH"], "PULSAR_SITE": "p.example", "PULSAR_MULTI_TENANT": mode})
            self.assertEqual(r.stdout, want, mode)


if __name__ == "__main__":
    unittest.main()
