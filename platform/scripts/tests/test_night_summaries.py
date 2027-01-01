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

"""The look at last night's summaries (pulsar_deploy_run.sh night-summaries-look): it takes nothing, writes nothing, counts
right on a real Postgres and shows counts only. The second part needs HUB_CHECK_PG_PORT, as test_hub_check.py."""
import os
import pathlib
import subprocess
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WRAPPER = (HERE.parent / "pulsar_deploy_run.sh").read_text()
BLOCK = WRAPPER[WRAPPER.index("\nnight-summaries-look)\n") + 1:]
BLOCK = BLOCK[:BLOCK.index("\n  ;;\n") + 6]
SQL = BLOCK[BLOCK.index("\n", BLOCK.index("<<'SQL'")) + 1:BLOCK.index("\nSQL\n") + 1]
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "signup-ops.yml").read_text()
READ_ONLY = "-c default_transaction_read_only=on"
TABLES = """
CREATE TABLE bots (id text PRIMARY KEY, "archivedAt" timestamp(3));
CREATE TABLE threads (id text PRIMARY KEY, "botId" text, "memberBotId" text, "historyCompactedUpToSeq" int);
CREATE TABLE messages ("threadId" text, seq int, "createdAt" timestamp(3));
CREATE TABLE sticks_lesson_runs (stick_id text);
"""
# The first moment of today in Johannesburg, as the engine writes a time.
TODAY = "(date_trunc('day', now() AT TIME ZONE 'Africa/Johannesburg') - interval '2 hours')"
LOG = """{"level":"info","msg":"the night's chat summaries","summarised":3,"held":1}
{"level":"warn","msg":"the night's chat summaries: some failed","failed":[{"chatId":"secret"}]}
{"level":"error","msg":"the night's chat summaries failed","err":"secret"}
{"level":"info","msg":"something else"}"""


def look(docker, *args, log=""):
    script = 'exec 3>&2\ndie() { echo "$*" >&2; exit 2; }\n%s\njournalctl() { echo "$*" >&3; printf "%%s\\n" "$LOG"; }\naction=$1; shift\ncase $action in\n%s\nesac\n' % (docker, BLOCK)
    return subprocess.run(["bash", "-c", script, "x", "night-summaries-look", *args], capture_output=True, text=True, env=dict(os.environ, LOG=log))


class Action(unittest.TestCase):
    def test_it_takes_nothing_and_can_only_read(self):
        r = look('docker() { cat >/dev/null; echo "$*"; }')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(READ_ONLY, r.stdout)
        self.assertEqual(look("docker() { :; }", "x").returncode, 2)

    def test_a_look_that_fails_says_so_and_shows_no_reason(self):
        r = look("docker() { cat >/dev/null; echo secret >&2; return 1; }")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the summaries could not be counted\n"))

    def test_the_log_is_counted_from_midnight_and_never_shown(self):
        r = look("docker() { cat >/dev/null; }", log=LOG)
        self.assertEqual(r.stdout, "Looks since midnight that made a summary or left one for later: 1, looks with a fault: 2\n")
        self.assertRegex(r.stderr, r"--since 20\d\d-\d\d-\d\d 22:00:00 UTC ")

    def test_the_workflow_offers_it(self):
        self.assertIn("night-summaries-look, ", WORKFLOW)
        self.assertIn("night-summaries-look) RUN night-summaries-look ;;", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class Counts(unittest.TestCase):
    def psql(self, sql, db="night_look", **env):
        e = dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"], **env)
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"],
                               "-U", "postgres", "-d", db], input=sql, capture_output=True, text=True, env=e)

    def setUp(self):
        self.psql("DROP DATABASE IF EXISTS night_look;", "postgres")
        self.psql("CREATE DATABASE night_look;", "postgres")
        r = self.psql(TABLES)
        self.assertEqual(r.returncode, 0, r.stderr)

    def tearDown(self):
        self.psql("DROP DATABASE IF EXISTS night_look;", "postgres")

    def chat(self, name, summed, *ages, stick="botId", gone=False, lesson=False):
        """One chat; ages: minutes from the start of today, below zero is before it."""
        sql = "INSERT INTO bots VALUES ('%s', %s);" % (name, "now()" if gone else "NULL")
        sql += "INSERT INTO threads (id%s, \"historyCompactedUpToSeq\") VALUES ('%s'%s, %s);" % (
            ', "%s"' % stick if stick else "", name, ", '%s'" % name if stick else "", "NULL" if summed is None else summed)
        for seq, minutes in enumerate(ages):
            sql += "INSERT INTO messages VALUES ('%s', %d, %s + interval '%d minutes');" % (name, seq, TODAY, minutes)
        if lesson:
            sql += "INSERT INTO sticks_lesson_runs VALUES ('%s');" % name
        r = self.psql(sql)
        self.assertEqual(r.returncode, 0, r.stderr)

    def line(self):
        r = self.psql(SQL, PGOPTIONS=READ_ONLY)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_nobody_wrote(self):
        self.assertEqual(self.line(), "Chats with something from before today: 0, in their summary: 0\n")

    def test_what_counts_and_what_does_not(self):
        self.chat("whole", 1, -60, -1, 0)
        self.chat("private", 0, -1, stick="memberBotId")
        self.chat("half", 0, -60, -1)
        self.chat("never", None, -1)
        self.chat("only today", None, 0, 1)
        self.chat("long ago", None, -9 * 24 * 60)
        self.chat("a group", None, -1, stick=None)
        self.chat("archived", None, -1, gone=True)
        self.chat("a lesson", None, -1, lesson=True)
        self.assertEqual(self.line(), "Chats with something from before today: 4, in their summary: 2\n")


if __name__ == "__main__":
    unittest.main()
