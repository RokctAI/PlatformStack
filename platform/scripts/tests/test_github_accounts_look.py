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

"""The look at the connected GitHub accounts (scripts/github_accounts_look.sh): it takes nothing, writes nothing, answers right on a
real Postgres and prints no other account's or business's name. The second part needs HUB_CHECK_PG_PORT."""
import os
import pathlib
import subprocess
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "github_accounts_look.sh"
TEXT = SCRIPT.read_text()
SQL = TEXT[TEXT.index("\n", TEXT.index("<<'SQL'")) + 1:TEXT.index("\nSQL\n") + 1]
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
READ_ONLY = "-c default_transaction_read_only=on"
# The tables as the engine makes them (its github-app.ts holds sticks_github_installs).
TABLES = """
CREATE TABLE sticks_tenants (tenant text, org_id text, space_id text);
CREATE TABLE sticks_hub_team_space (org_id text, space_id text);
CREATE TABLE sticks_github_installs (org_id text, installation_id bigint NOT NULL, account text,
  updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (org_id, installation_id));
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

    def test_a_look_that_fails_says_so_and_shows_no_reason(self):
        r = run("docker() { cat >/dev/null; echo secret >&2; return 1; }")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the GitHub accounts could not be looked at\n"))

    def test_the_workflow_offers_it(self):
        self.assertIn("github-look) file=github_accounts_look.sh ACTION= ;;", WORKFLOW)
        self.assertIn("failed-tools, github-look,", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class Looks(unittest.TestCase):
    def psql(self, sql, db="github_look", **env):
        e = dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"], **env)
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"],
                               "-U", "postgres", "-d", db], input=sql, capture_output=True, text=True, env=e)

    def setUp(self):
        self.psql("DROP DATABASE IF EXISTS github_look;", "postgres")
        self.psql("CREATE DATABASE github_look;", "postgres")
        r = self.psql(TABLES)
        self.assertEqual(r.returncode, 0, r.stderr)

    def tearDown(self):
        self.psql("DROP DATABASE IF EXISTS github_look;", "postgres")

    def lines(self, *held):
        for nr, (org, account) in enumerate(held, 77001):
            r = self.psql("INSERT INTO sticks_github_installs VALUES ('%s', %d, %s);" % (org, nr, "'%s'" % account if account else "NULL"))
            self.assertEqual(r.returncode, 0, r.stderr)
        r = self.psql(SQL, PGOPTIONS=READ_ONLY)
        self.assertEqual(r.returncode, 0, r.stderr)
        for hidden in ("globex", "acme", "7700"):
            self.assertNotIn(hidden, r.stdout)
        return r.stdout.splitlines()

    def test_nothing_connected(self):
        self.assertEqual(self.lines(), ["%s: RokctAI connected no, other GitHub accounts 0" % n for n in (
            "the hub's own business", "supacharge", "cortex", "polaris", "every other business together")])

    def test_each_in_its_place(self):
        self.assertEqual(self.lines(("o0", "RokctAI"), ("o0", "globex"), ("o2", "globex-two"), ("o2", None), ("o4", "rokctai"), ("o4", "acme")), [
            "the hub's own business: RokctAI connected yes, other GitHub accounts 1",
            "supacharge: RokctAI connected no, other GitHub accounts 0",
            "cortex: RokctAI connected no, other GitHub accounts 2",
            "polaris: RokctAI connected no, other GitHub accounts 0",
            "every other business together: RokctAI connected yes, other GitHub accounts 1"])


if __name__ == "__main__":
    unittest.main()
