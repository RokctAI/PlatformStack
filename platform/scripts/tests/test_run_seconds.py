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

"""Where a Stick's seconds go (scripts/run_seconds.sh): it can only read, adds up right on a real Postgres and prints no name,
word or connected app. The part on a database needs HUB_CHECK_PG_PORT."""
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "run_seconds.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
LOG = """{"timestamp":"t","message":"agent.tool.completed","tool":"pulsar_find","tool.outcome":"succeeded","tool.duration_ms":120}
{"timestamp":"t","message":"agent.tool.completed","tool":"pulsar_get","tool.outcome":"succeeded","tool.duration_ms":80}
{"timestamp":"t","message":"agent.tool.completed","tool":"SECRETAPP_READ","tool.outcome":"error","tool.duration_ms":900,"tool.error":"Thandi"}
{"timestamp":"t","message":"agent.tool.completed","tool":"read_file","tool.outcome":"succeeded","tool.duration_ms":40}
{"timestamp":"t","message":"agent.tool.completed","tool":"shell","tool.outcome":"succeeded","tool.duration_ms":2400}
{"timestamp":"t","message":"api.event_loop_stalled","event_loop.stall_ms":6100}
{"timestamp":"t","message":"something.else","text":"Thandi"}
"""
TABLES = """
CREATE TABLE runs (id text, trigger text, status text, "sourceMessageId" text, "createdAt" timestamp(3), "startedAt" timestamp(3), "firstResponseAt" timestamp(3), "completedAt" timestamp(3));
CREATE TABLE messages (id text, "createdAt" timestamp(3));
CREATE TABLE attempts ("runId" text);
CREATE TABLE events ("runId" text, type text, "createdAt" timestamp(3));
CREATE TABLE usage_records ("runId" text, model text, "createdAt" timestamp(3), "outputTokens" int, "inputTokens" int, "cacheReadTokens" int, "cacheWriteTokens" int);
CREATE TABLE sticks_harness_events (run text, kind text, reason text);
"""
DAY = "date_trunc('day', now() at time zone 'utc') - interval '1 day'"


def at(seconds):
    return f"{DAY} + interval '{seconds} seconds'"


def chat(run, tools, trigger="user"):
    """Sent at 0, made at 0.5, begun at 0.6, known at 0.7. Getting ready takes 1.4 s. An AI call takes 2 s and 1 s for each
    100 word pieces, a tool takes 3 s, finishing 0.2 s."""
    words, t = 100, 0.6 + 1.4 + 3
    sql = [f"INSERT INTO messages VALUES ('m{run}', {at(0)})", f"INSERT INTO attempts VALUES ('{run}')",
           f"INSERT INTO events VALUES ('{run}', 'run.started', {at(0.7)})",
           f"INSERT INTO usage_records VALUES ('{run}', 'claude-sonnet-5-5', {at(t)}, {words}, 10, 9000, 500)"]
    for n in range(tools):
        t += 3
        sql.append(f"INSERT INTO events VALUES ('{run}', 'agent.tool.completed', {at(t)})")
        words = 100 * (n + 1)
        t += 2 + words / 100
        sql.append(f"INSERT INTO usage_records VALUES ('{run}', 'claude-sonnet-5-5', {at(t)}, {words}, 10, 9500, 0)")
    sql.append(f"INSERT INTO runs VALUES ('{run}', '{trigger}', 'completed', 'm{run}', {at(0.5)}, {at(0.6)}, {at(4.5)}, {at(t + 0.2)})")
    return sql


def run(docker, *args, log=LOG):
    with tempfile.NamedTemporaryFile("w", suffix=".log") as f:
        f.write(log)
        f.flush()
        return subprocess.run(["bash", "-c", '%s\nexport -f docker; bash "$@"' % docker, "x", str(SCRIPT), *args],
                              capture_output=True, text=True, env=dict(os.environ, ENGINE_LOG=f.name))


class Script(unittest.TestCase):
    def test_it_can_only_read(self):
        r = run('docker() { cat >/dev/null; echo "$*"; }')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-c default_transaction_read_only=on", r.stdout)
        for wrong in (["x"], ["7", "7"], ["7;"]):
            self.assertEqual(run("docker() { :; }", *wrong).returncode, 2)

    def test_a_look_that_fails_shows_no_reason(self):
        r = run("docker() { cat >/dev/null; echo secret >&2; return 1; }")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the seconds could not be read\n"))

    def test_the_tools_by_kind_without_a_name(self):
        out = run("docker() { cat >/dev/null; }").stdout
        self.assertIn("the business records (Pulsar) | n 2 | usual 0.08s | slow 1 in 10 0.12s", out)
        self.assertIn("apps somebody connected, and the rest | n 1 | usual 0.90s", out)
        self.assertIn("one file read, written or listed | n 1 | usual 0.04s", out)
        self.assertIn("a command on a Stick's computer | n 1 | usual 2.40s", out)
        self.assertIn("engine stood still | n 1 | usual 6.10s", out)
        for word in ("SECRETAPP", "Thandi", "pulsar_find"):
            self.assertNotIn(word, out)

    def test_the_workflow_offers_it(self):
        self.assertIn("run-seconds) file=run_seconds.sh ACTION= ;;", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class Seconds(unittest.TestCase):
    def psql(self, sql, db="sticks_shared"):
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"],
                               "-U", "postgres", "-d", db], input=sql, text=True, capture_output=True, check=True,
                              env=dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"])).stdout

    def setUp(self):
        self.psql('DROP DATABASE IF EXISTS sticks_shared; CREATE DATABASE sticks_shared;', "postgres")
        self.addCleanup(lambda: self.psql("DROP DATABASE sticks_shared;", "postgres"))
        self.psql(TABLES)

    def look(self):
        docker = """docker() { while [ "$1" != psql ]; do case "$1" in PGOPTIONS=*) export "${1?}";; esac; shift; done; shift
          psql -h 127.0.0.1 -p "$HUB_CHECK_PG_PORT" "$@"; }"""
        os.environ["PGPASSWORD"] = os.environ["HUB_CHECK_PG_PASSWORD"]
        r = run(docker, log="")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_the_parts_add_up(self):
        sql = [s for n in range(8) for s in chat(f"a{n}", 3)] + chat("b", 0) + chat("c", 1, "routine") + chat("d", 1)
        sql += ["INSERT INTO sticks_harness_events VALUES ('d', 'route', 'predicted harder task'), ('b', 'route', 'simple ask, no chooser call')"]
        sql += ["INSERT INTO attempts VALUES ('b2'), ('b2')", f"INSERT INTO runs VALUES ('b2', 'user', 'completed', NULL, {at(0)}, {at(0)}, NULL, {at(9000)})"]
        self.psql(";\n".join(sql) + ";")
        out = self.look()
        self.assertIn("runs: 11 done in one go", out)
        self.assertIn("1 chat, no tools | whole answer | n 1 | usual 5.20s", out)
        self.assertIn("1 chat, no tools | first word | n 1 | usual 4.50s", out)
        self.assertIn("2 chat, with tools | waits behind an earlier message | n 9 | usual 0.50s", out)
        self.assertIn("2 chat, with tools | - of it AI, by the later calls | n 9 | usual 3.00s", out)
        self.assertIn("2 chat, with tools | - of it ours, the rest | n 8 | usual 1.40s", out)
        self.assertIn("2 chat, with tools | - the rest, where the AI chose the model first | n 1 | usual 1.40s", out)
        self.assertIn("2 chat, with tools | later AI calls | n 9 | usual 12.00s", out)
        self.assertIn("2 chat, with tools | tools | n 9 | usual 9.00s", out)
        self.assertIn("3 scheduled | finishing | n 1 | usual 0.20s", out)
        self.assertIn("(claude-sonnet-5-5) | calls 26 | before it writes 2.00s | each 100 word pieces 1.00s", out)

    def test_an_empty_database(self):
        self.assertEqual(self.look(), "runs: 0 done in one go, from - to -\n")


if __name__ == "__main__":
    unittest.main()
