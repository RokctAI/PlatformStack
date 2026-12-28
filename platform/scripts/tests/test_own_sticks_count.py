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

"""The count of the Sticks in Ray's own businesses and the hub (scripts/own_sticks_count.sh): it takes nothing, writes nothing,
counts right on a real Postgres and prints no Stick's or other business's name. The second part needs HUB_CHECK_PG_PORT."""
import os
import pathlib
import subprocess
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "own_sticks_count.sh"
TEXT = SCRIPT.read_text()
SQL = TEXT[TEXT.index("\n", TEXT.index("<<'SQL'")) + 1:TEXT.index("\nSQL\n") + 1]
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
READ_ONLY = "-c default_transaction_read_only=on"
TABLES = """
CREATE TABLE bots (id serial, name text DEFAULT 'Thandi', "spaceId" text, "spawnKey" text, "archivedAt" timestamp(3));
CREATE TABLE sticks_tenants (tenant text, org_id text, space_id text);
CREATE TABLE sticks_hub_team_space (org_id text, space_id text);
INSERT INTO sticks_tenants VALUES ('supacharge', 'o1', 's1'), ('cortex', 'o2', 's2'), ('polaris', 'o3', 's3'), ('platform', 'o0', 's0'), ('acme', 'o4', 's4');
INSERT INTO sticks_hub_team_space VALUES ('o0', 's9');
"""


def run(docker, *args):
    return subprocess.run(["bash", "-c", '%s\nexport -f docker; bash "$@"' % docker, "x", str(SCRIPT), *args], capture_output=True, text=True)


class Script(unittest.TestCase):
    def test_it_takes_nothing_and_can_only_read(self):
        r = run('docker() { cat >/dev/null; echo "$*"; }')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(READ_ONLY, r.stdout)
        self.assertEqual(run("docker() { :; }", "x").returncode, 2)

    def test_a_count_that_fails_says_so_and_shows_no_reason(self):
        r = run("docker() { cat >/dev/null; echo secret >&2; return 1; }")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the Sticks could not be counted\n"))

    def test_the_workflow_offers_it(self):
        self.assertIn("count-sticks) file=own_sticks_count.sh ACTION= ;;", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class Counts(unittest.TestCase):
    def psql(self, sql, db="own_count", **env):
        e = dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"], **env)
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"],
                               "-U", "postgres", "-d", db], input=sql, capture_output=True, text=True, env=e)

    def setUp(self):
        self.psql("DROP DATABASE IF EXISTS own_count;", "postgres")
        self.psql("CREATE DATABASE own_count;", "postgres")
        r = self.psql(TABLES)
        self.assertEqual(r.returncode, 0, r.stderr)

    def tearDown(self):
        self.psql("DROP DATABASE IF EXISTS own_count;", "postgres")

    def lines(self, *sticks):
        for space, key, gone in sticks:
            r = self.psql("INSERT INTO bots (\"spaceId\", \"spawnKey\", \"archivedAt\") VALUES ('%s', %s, %s);" % (space, "'%s'" % key if key else "NULL", "now()" if gone else "NULL"))
            self.assertEqual(r.returncode, 0, r.stderr)
        r = self.psql(SQL, PGOPTIONS=READ_ONLY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Thandi", r.stdout)
        self.assertNotIn("acme", r.stdout)
        return r.stdout.splitlines()

    def test_nobody(self):
        self.assertEqual(self.lines(), ["all together: 0 (who leads 0, planned team 0, Market watch 0, reliability engineer 0, other 0), archived 0"])

    def test_each_in_its_place(self):
        self.assertEqual(self.lines(
            ("s1", "chief-of-staff:a", False), ("s1", "preset-team:supacharge:support:s1", False), ("s1", "sticks-market-watch:s1", False),
            ("s0", "sticks-hub-lead", False), ("s9", "sticks-hub-senior-chief-of-staff", False), ("s9", "sticks-hub-reliability-engineer", False),
            ("s0", "sticks-hub-reliability-engineer", True), ("s4", None, False)),
            ["supacharge: 3 (who leads 1, planned team 1, Market watch 1, reliability engineer 0, other 0), archived 0",
             "the hub's own business: 1 (who leads 1, planned team 0, Market watch 0, reliability engineer 0, other 0), archived 1",
             "the hub's team: 2 (who leads 1, planned team 0, Market watch 0, reliability engineer 1, other 0), archived 0",
             "everybody else: 1 (who leads 0, planned team 0, Market watch 0, reliability engineer 0, other 1), archived 0",
             "all together: 7 (who leads 3, planned team 1, Market watch 1, reliability engineer 1, other 1), archived 1"])


if __name__ == "__main__":
    unittest.main()
