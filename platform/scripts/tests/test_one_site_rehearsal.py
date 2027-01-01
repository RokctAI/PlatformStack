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

"""The one-site practice run on copies (scripts/one_site_rehearsal.sh, Ray 2026-12-22).

The real script runs behind a stand-in `docker` that answers like the server and records every call, so the tests
can see that the live hub, engine and Postgres are only read, that the steps run in switch-day order, that nothing
secret reaches the (public) log, and that every throwaway container, volume, network and folder is gone at the end,
also when a step fails or the run is stopped."""
import json
import os
import pathlib
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "platform/scripts/one_site_rehearsal.sh"
WRAPPER = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text()
WORKFLOW = (ROOT / ".github/workflows/one-site-rehearsal.yml").read_text()
LIVE_SECRET = "live-db-password-not-for-logs"  # compliance-ignore: py-hardcoded-secret (canary: tests assert it never reaches logs)

# Answers like the Master VPS. State (what exists, what was moved) lives in $FAKE.
FAKE_DOCKER = r"""#!/usr/bin/env -S python3 -SE
import json, os, pathlib, sys, time
fake = pathlib.Path(os.environ["FAKE"])
args = sys.argv[1:]
with open(fake / "calls", "a") as f:
    f.write(json.dumps(args) + "\n")
state = fake / "made"
made = set(state.read_text().split()) if state.exists() else set()
def save():
    state.write_text("\n".join(sorted(made)))
def fail_if(word):
    if os.environ.get("FAIL_AT") and os.environ["FAIL_AT"] in " ".join(args):
        sys.stderr.write(os.environ.get("FAIL_MSG", "fake docker: failing on purpose") + "\n"); sys.exit(1)
fail_if("")
cmd = args[0]
if cmd == "compose":
    print("live-app"); sys.exit(0)
if cmd == "inspect":
    if "Health" in " ".join(args):
        print("healthy"); sys.exit(0)
    print("sha256:image-of-" + args[-1]); sys.exit(0)
if cmd == "info":
    print(os.environ["FAKE"]); sys.exit(0)
if cmd in ("ps", "volume", "network") and ("-q" in args or "-aq" in args) and ("ls" in args or cmd == "ps"):
    kind = {"ps": "c", "volume": "v", "network": "n"}[cmd]
    for m in sorted(made):
        if m.startswith(kind + ":"):
            print(m[2:])
    sys.exit(0)
if cmd == "network" and args[1] == "create":
    made.add("n:" + args[-1]); save(); print("netid"); sys.exit(0)
if cmd == "volume" and args[1] == "create":
    made.add("v:" + args[-1]); save(); print(args[-1]); sys.exit(0)
if (cmd == "rm") or (cmd in ("volume", "network") and args[1] == "rm"):
    names = [a for a in args[1:] if not a.startswith("-") and a != "rm"]
    for n in names:
        made.discard(("c:" if cmd == "rm" else "v:" if cmd == "volume" else "n:") + n)
    save(); sys.exit(0)
if cmd == "run":
    if "--name" in args:
        made.add("c:" + args[args.index("--name") + 1]); save()
    if "-d" in args:
        print("containerid"); sys.exit(0)
    if "rename-tenant" in args:
        sql = "".join(f.read_text() for f in fake.glob("sql-*-pg"))
        if "--check" not in args and sql.rfind("VALUES (1, true)") <= sql.rfind("VALUES (1, false)"):
            sys.stderr.write("Error: drain the engine first (POST /internal/drain), so no Stick is mid-step during the rename\n")
            sys.exit(1)
        print(json.dumps({"check": "--check" in args, "tenant": args[args.index("rename-tenant") + 1],
                          "rows": {"sticks_tenants": 1, "chats": 12}})); sys.exit(0)
    if "pulsar.business_mode_move" in args:
        moved = fake / "moved"
        if "--apply" in args:
            if moved.exists() and not os.environ.get("NEVER_ALREADY"):
                print(json.dumps({"home": "sticks-platforms", "moved": False, "already": True}))
            else:
                moved.touch()
                print(json.dumps({"home": "sticks-platforms", "moved": True, "tables": {"tabSingles": 3, "docs": 4200}}))
        else:
            print(json.dumps({"home": "sticks-platforms", "tables": {"docs": {"home": 4100, "shared": 100}}}))
        sys.exit(0)
    if "hosts" in args:
        print("sp.usesticks.com"); sys.exit(0)
    if "platform-admin" in args:
        print(json.dumps({"platform_admins": 1, "password_set": True})); sys.exit(0)
    if "platform" in args:
        print(json.dumps({"business": "sticks-platforms", "created": True})); sys.exit(0)
    sys.exit(0)
if cmd == "exec":
    rest = [a for a in args[1:] if a != "-i"]
    while rest and rest[0] == "-e":
        rest = rest[2:]
    container, prog = rest[0], rest[1:]
    if prog[:1] == ["printenv"]:
        print("platform.usesticks.com"); sys.exit(0)
    if prog[:1] == ["cat"]:
        print(json.dumps({"db_name": "p_platform_usesticks_com_1234abcd", "db_password": os.environ["LIVE_SECRET"],
                          "db_host": "db", "db_port": 5432, "pulsar_engine": "pulsar", "encryption_key": "live-key"}))
        sys.exit(0)
    if prog[:1] == ["pg_isready"]:
        sys.exit(0)
    if prog[:1] == ["pg_dump"]:
        sys.stdout.write("PGDMP-fake-dump"); sys.exit(0)
    if prog[:1] == ["pg_restore"]:
        sys.stdin.read(); sys.exit(0)
    if prog[:1] == ["python"] and "tmp_id" in " ".join(prog):
        print("in the engine they stay the owner they are today: OK"); sys.exit(0)
    if prog[:1] == ["python"]:
        print("sp.usesticks.com ping: HTTP 200"); print("unknown address ping: HTTP 404"); sys.exit(0)
    if prog[:1] == ["psql"]:
        sql = prog[prog.index("-c") + 1] if "-c" in prog else sys.stdin.read()
        with open(fake / ("sql-" + container), "a") as f:
            f.write(sql + "\n")
        if "count(*) FROM pg_database" in sql: print(1)
        elif "pg_database_size" in sql: print(os.environ.get("DB_SIZE", "1000000"))
        elif 'FROM "user" u' in sql: print(1)
        elif "pg_roles" in sql: print("p_platform_usesticks_com_1234abcd\nsticks_engine")
        elif "datdba" in sql: print("p_platform_usesticks_com_1234abcd")
        elif "information_schema.tables" in sql: print(42)
        sys.exit(0)
sys.stderr.write("fake docker: not handled: %s\n" % args); sys.exit(1)
"""

FAKE_CHOWN = "#!/bin/sh\nexit 0\n"


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        bindir = self.tmp / "bin"
        bindir.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("chown", FAKE_CHOWN)):
            (bindir / name).write_text(body)
            (bindir / name).chmod(0o755)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.logs = self.tmp / "logs"
        self.meminfo = self.tmp / "meminfo"
        self.meminfo.write_text("MemTotal: 16000000 kB\nMemAvailable: 8000000 kB\n")
        self.env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", FAKE=str(self.fake), LIVE_SECRET=LIVE_SECRET,
                        REHEARSAL_WORK_BASE=str(self.work), REHEARSAL_LOG_DIR=str(self.logs),
                        REHEARSAL_MEMINFO=str(self.meminfo), REHEARSAL_LOCK=str(self.tmp / "lock"))

    def run_it(self, *args, **extra):
        env = dict(self.env, **extra)
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=120)

    def calls(self):
        path = self.fake / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def left_behind(self):
        made = (self.fake / "made").read_text().split() if (self.fake / "made").exists() else []
        return made + [p.name for p in self.work.iterdir()]

    def test_a_good_run_passes_and_leaves_nothing(self):
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("RESULT: every step passed", r.stdout)
        self.assertEqual(self.left_behind(), [])
        self.assertFalse(self.logs.exists(), "a good run keeps no log")

    def test_the_steps_run_in_switch_day_order(self):
        self.run_it()
        flat = [" ".join(c) for c in self.calls()]
        order = ["pg_dump", "pg_restore", "--check", "rename-tenant sticks-platforms hub", "pulsar.business_mode_move",
                 "--apply", "migrate", "engine_spaces platform", "engine_spaces platform-admin", " all"]
        at = [next(i for i, c in enumerate(flat) if word in c) for word in order]
        self.assertEqual(at, sorted(at), list(zip(order, at)))

    def test_the_live_side_is_only_read(self):
        self.run_it()
        for c in self.calls():
            if c[0] == "exec" and "platform-db-1" in c:
                prog = c[c.index("platform-db-1") + 1:]
                self.assertIn(prog[0], ("psql", "pg_dump"), c)
            if c[0] == "exec" and "live-app" in c:
                self.assertIn(c[c.index("live-app") + 1], ("printenv", "cat"), c)
            if c[0] == "compose":
                self.assertEqual(c[1:], ["ps", "-q", "app"], c)
            if c[0] in ("rm", "stop", "restart", "kill", "start", "update"):
                self.assertTrue(all("rokct-rehearsal-" in a or a.startswith("-") for a in c[1:]), c)
        for sql in (self.fake / "sql-platform-db-1").read_text().split("\n"):
            if sql.strip():
                self.assertTrue(sql.lstrip().upper().startswith("SELECT"), sql)

    def test_every_throwaway_container_is_shut_off_from_the_outside(self):
        self.run_it()
        runs = [c for c in self.calls() if c[0] == "run"]
        self.assertGreater(len(runs), 5)
        nets = [c for c in self.calls() if c[:2] == ["network", "create"]]
        self.assertEqual(len(nets), 1)
        self.assertIn("--internal", nets[0])
        for c in runs:
            net = c[c.index("--network") + 1]
            self.assertTrue(net.startswith("rokct-rehearsal-") and net.endswith("-net"), c)
            self.assertIn("--memory", c)
            self.assertIn("--label", c)
            self.assertFalse(any(a.startswith("/var/lib/docker/volumes") or ":/sticks-engine" in a for a in c), c)

    def test_no_secret_reaches_the_log(self):
        r = self.run_it()
        out = r.stdout + r.stderr
        self.assertNotIn(LIVE_SECRET, out)
        self.assertNotIn("live-key", out)
        self.assertNotIn("PASSWORD", out.upper().replace("PASSWORD_", ""))
        for c in self.calls():
            self.assertNotIn(LIVE_SECRET, " ".join(c), "a live secret on a command line")

    def test_the_engine_copy_is_drained_for_the_rename_and_resumed_after(self):
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sql = "".join(f.read_text() for f in self.fake.glob("sql-*-pg"))
        self.assertLess(sql.index("VALUES (1, true)"), sql.index("VALUES (1, false)"))
        flat = [" ".join(c) for c in self.calls()]
        check = next(i for i, c in enumerate(flat) if "--check" in c)
        rename = next(i for i, c in enumerate(flat) if "rename-tenant" in c and "--backup" in c)
        drain = next(i for i, c in enumerate(flat) if "psql" in c and "-pg" in c and i > check)
        self.assertLess(check, drain)
        self.assertLess(drain, rename)

    def test_an_engine_refusal_is_named_in_the_log(self):
        slow = self.tmp / "bin" / "docker"
        slow.write_text(FAKE_DOCKER.replace('"VALUES (1, true)") <=', '"VALUES (1, never)") <='))
        r = self.run_it()
        self.assertEqual(r.returncode, 1)
        self.assertIn("engine said: Error: drain the engine first", r.stdout + r.stderr)
        self.assertEqual(self.left_behind(), [])

    def test_short_disk_stops_before_anything_is_made(self):
        r = self.run_it(DB_SIZE=str(10 ** 15))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not enough free disk", r.stderr)
        self.assertFalse(any(c[0] in ("run", "network", "volume") and "create" in c or c[0] == "run" for c in self.calls()))
        self.assertFalse(any("pg_dump" in c for c in self.calls()))
        self.assertEqual(self.left_behind(), [])

    def test_short_memory_stops_before_anything_is_made(self):
        self.meminfo.write_text("MemAvailable: 1000000 kB\n")
        r = self.run_it()
        self.assertEqual(r.returncode, 1)
        self.assertIn("not enough free memory", r.stderr)
        self.assertFalse(any(c[0] == "run" or "pg_dump" in c for c in self.calls()))

    def test_a_failed_step_still_cleans_up_and_keeps_its_log_on_the_server(self):
        r = self.run_it(FAIL_AT="--apply")
        self.assertEqual(r.returncode, 1)
        self.assertIn("RESULT: stopped at step 'hub: move the copy into business mode'", r.stdout)
        self.assertEqual(self.left_behind(), [])
        kept = list(self.logs.glob("rokct-rehearsal-*.log"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].stat().st_mode & 0o077, 0, "the kept log is root only")

    def test_a_hub_failure_says_why_without_addresses_or_values(self):
        r = self.run_it(FAIL_AT="--apply", FAIL_MSG='psycopg.errors.UniqueViolation: duplicate key DETAIL: Key (email)=(ray@example.com) '
                                                   'for owner@example.com')
        out = r.stdout + r.stderr
        self.assertIn("hub said: psycopg.errors.UniqueViolation: duplicate key", out)
        self.assertNotIn("example.com", out)
        self.assertEqual(self.left_behind(), [])

    def test_a_second_move_that_changes_something_fails(self):
        r = self.run_it(NEVER_ALREADY="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a second move changed something", r.stderr)
        self.assertEqual(self.left_behind(), [])

    def test_stopping_it_midway_cleans_up(self):
        slow = self.tmp / "bin" / "docker"
        slow.write_text(FAKE_DOCKER.replace('if cmd == "exec":', 'if cmd == "exec" and "pg_restore" in args:\n'
                                                                   '    time.sleep(30)\nif cmd == "exec":', 1))
        p = subprocess.Popen(["bash", str(SCRIPT)], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True)
        for _ in range(100):
            if any("pg_restore" in c for c in self.calls()):
                break
            time.sleep(0.1)
        os.killpg(p.pid, signal.SIGTERM)
        out, _ = p.communicate(timeout=60)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("cleaned up (leftovers: 0)", out)
        self.assertEqual(self.left_behind(), [])

    def test_leftovers_of_a_killed_run_are_swept_first_and_by_clean_only(self):
        (self.fake / "made").write_text("c:rokct-rehearsal-old-pg\nv:rokct-rehearsal-old-pg\nn:rokct-rehearsal-old-net")
        (self.work / "rokct-rehearsal-old").mkdir()
        r = self.run_it("--clean-only")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("leftovers now: 0", r.stdout)
        self.assertEqual(self.left_behind(), [])
        self.assertFalse(any(c[0] == "run" or "pg_dump" in c for c in self.calls()))

    def test_two_runs_never_overlap(self):
        import fcntl
        with open(self.tmp / "lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            r = self.run_it()
        self.assertEqual(r.returncode, 1)
        self.assertIn("another practice run is running", r.stderr)
        self.assertEqual(self.calls(), [])


class Wiring(unittest.TestCase):
    def test_wrapper_runs_it_with_a_time_limit_that_lets_it_clean_up(self):
        self.assertIn("one-site-rehearsal)\n  cd \"$ROOT_DIR\" && timeout --signal=TERM", WRAPPER)
        self.assertIn("one-site-rehearsal-clean)\n  cd \"$ROOT_DIR\" && bash scripts/one_site_rehearsal.sh --clean-only",
                      WRAPPER)

    def test_workflow_is_manual_only_and_defaults_to_clean(self):
        self.assertIn("workflow_dispatch:", WORKFLOW)
        self.assertNotIn("pull_request", WORKFLOW)
        self.assertNotIn("schedule:", WORKFLOW)
        self.assertIn("default: clean", WORKFLOW)
        self.assertIn("RUN one-site-rehearsal;", WORKFLOW)

    def test_the_script_ships_with_the_platform_tree(self):
        build = (ROOT / ".github/workflows/build.yml").read_text()
        self.assertRegex(build, r"scripts backup[\w ]* \| RUN extract-platform")


if __name__ == "__main__":
    unittest.main()
