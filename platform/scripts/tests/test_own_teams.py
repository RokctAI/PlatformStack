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

"""The look at the Sticks of Ray's own businesses (pulsar_deploy_run.sh own-teams-look): it takes nothing, writes nothing,
counts right on a real Postgres and prints no Stick's name. The second part needs HUB_CHECK_PG_PORT, as test_hub_check.py."""
import os
import pathlib
import subprocess
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WRAPPER = (HERE.parent / "pulsar_deploy_run.sh").read_text()
BLOCK = WRAPPER[WRAPPER.index("\nown-teams-look)\n") + 1:]
BLOCK = BLOCK[:BLOCK.index("\nSQL\n  ;;\n") + 9]
SQL = BLOCK[BLOCK.index("\n", BLOCK.index("<<'SQL'")) + 1:BLOCK.index("\nSQL\n") + 1]
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "signup-ops.yml").read_text()
READ_ONLY = "-c default_transaction_read_only=on"
TABLES = """
CREATE TABLE bots (id text PRIMARY KEY, name text, "spaceId" text, "spawnKey" text, "computerId" text, "archivedAt" timestamptz, "modelId" text);
CREATE TABLE sticks_chief_models (bot_id text PRIMARY KEY);
CREATE TABLE threads ("botId" text);
"""


def look(docker, *args):
    script = 'die() { echo "$*" >&2; exit 2; }\n%s\naction=$1; shift\ncase $action in\n%s\nesac\n' % (docker, BLOCK)
    return subprocess.run(["bash", "-c", script, "x", "own-teams-look", *args], capture_output=True, text=True)


class Action(unittest.TestCase):
    def test_it_takes_nothing_and_can_only_read(self):
        r = look('docker() { cat >/dev/null; echo "$*"; }')
        self.assertEqual(r.returncode, 0)
        self.assertIn(READ_ONLY, r.stdout)
        self.assertIn("platform-db-1 psql", r.stdout)
        self.assertEqual(look("docker() { :; }", "x").returncode, 2)

    def test_a_look_that_fails_says_so_and_shows_no_reason(self):
        r = look("docker() { cat >/dev/null; echo secret >&2; return 1; }")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the Sticks could not be counted\n"))

    def test_the_workflow_offers_it(self):
        self.assertIn("own-teams-look]", WORKFLOW)
        self.assertIn("own-teams-look) RUN own-teams-look ;;", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class Counts(unittest.TestCase):
    def psql(self, sql, db="own_teams", **env):
        e = dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"], **env)
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"],
                               "-U", "postgres", "-d", db], input=sql, capture_output=True, text=True, env=e)

    def setUp(self):
        self.psql("DROP DATABASE IF EXISTS own_teams;", "postgres")
        self.psql("CREATE DATABASE own_teams;", "postgres")
        r = self.psql(TABLES)
        self.assertEqual(r.returncode, 0, r.stderr)

    def tearDown(self):
        self.psql("DROP DATABASE IF EXISTS own_teams;", "postgres")

    def stick(self, key, space, chat=True, computer=True, gone=False, model=None):
        sid = "%s-%s" % (space, key)
        sql = "INSERT INTO bots VALUES ('%s', 'Thandi', '%s', '%s', %s, %s, %s);" % (
            sid, space, key, "'c'" if computer else "NULL", "now()" if gone else "NULL", "'%s'" % model if model else "NULL")
        self.assertEqual(self.psql(sql + ("INSERT INTO threads VALUES ('%s');" % sid if chat else "")).returncode, 0)

    def lines(self):
        r = self.psql(SQL, PGOPTIONS=READ_ONLY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Thandi", r.stdout)
        return r.stdout.splitlines()

    def test_before_the_owner_opened_the_app_there_is_nobody(self):
        self.assertEqual(self.lines(), ["%s: chief of staff no, other Sticks of its team 0 of 0 made" % b for b in ("supacharge", "cortex", "polaris")]
                         + ["every business and the hub: chiefs of staff 0, on Everyday 0"])

    def test_whole_teams_and_what_is_missing(self):
        self.stick("chief-of-staff:a", "s1", model="claude-sonnet-5-6")
        for k in "abc":
            self.stick("preset-team:supacharge:%s:s1" % k, "s1")
        self.stick("chief-of-staff:b", "s2", chat=False, model="claude-sonnet-5-5")
        self.stick("preset-team:cortex:dev:s2", "s2")
        self.stick("preset-team:cortex:lead:s2", "s2", computer=False)
        self.stick("preset-team:cortex:web:s2", "s2", gone=True)
        self.stick("chief-of-staff:c", "s4")  # somebody else's business
        self.stick("preset-team:polaris:rules:s3", "s3")
        self.assertEqual(self.lines(), ["supacharge: chief of staff yes, other Sticks of its team 3 of 3 made",
                                        "cortex: chief of staff no, other Sticks of its team 1 of 3 made",
                                        "polaris: chief of staff no, other Sticks of its team 1 of 1 made",
                                        "every business and the hub: chiefs of staff 3, on Everyday 2"])

    def test_a_chief_that_is_not_on_everyday_is_named_by_its_business_alone(self):
        self.stick("chief-of-staff:a", "s1", model="claude-haiku-5-5")
        self.stick("preset-team:supacharge:a:s1", "s1")
        self.stick("chief-of-staff:b", "s2", model="claude-sonnet-5-5")
        self.stick("preset-team:cortex:a:s2", "s2")
        self.stick("sticks-hub-senior-chief-of-staff", "s0", model="claude-sonnet-5-5")
        self.stick("hired", "s0")
        self.stick("chief-of-staff:old", "s9", gone=True)
        self.assertEqual(self.psql("INSERT INTO sticks_chief_models VALUES ('s0-hired');").returncode, 0)
        self.assertEqual(self.lines(), ["supacharge: chief of staff yes, not on Everyday, other Sticks of its team 1 of 1 made",
                                        "cortex: chief of staff yes, other Sticks of its team 1 of 1 made",
                                        "polaris: chief of staff no, other Sticks of its team 0 of 0 made",
                                        "every business and the hub: chiefs of staff 4, on Everyday 2"])


if __name__ == "__main__":
    unittest.main()
