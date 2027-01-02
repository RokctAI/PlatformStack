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

"""The look at the Sticks' accounts (scripts/stick_accounts_look.sh): it takes nothing, writes nothing, counts right on a real
Postgres and prints no Stick's or business's name. The second part needs HUB_CHECK_PG_PORT."""
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "stick_accounts_look.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
# docker exec -i -e PGOPTIONS=... <container> psql ...: the same call on the test's own Postgres.
DOCKER = """docker() { shift 2; [ "$1" = -e ] && shift; local o="${1#PGOPTIONS=}"; shift 2
  case "$o" in *default_transaction_read_only=on*) ;; *) return 9 ;; esac
  shift; PGOPTIONS="$o" command psql -h 127.0.0.1 -p "$HUB_CHECK_PG_PORT" "$@"; }"""
ENGINE = """
CREATE TABLE bots (id text PRIMARY KEY, "archivedAt" timestamp(3));
CREATE TABLE sticks_pulsar_tokens (stick_id text PRIMARY KEY);
INSERT INTO bots VALUES ('b-work', NULL), ('b-lost', NULL), ('b-new', NULL), ('b-old', now());
INSERT INTO sticks_pulsar_tokens VALUES ('b-work'), ('b-lost'), ('b-old'), ('b-left');
"""
HUB = """
CREATE TABLE "tabPulsar Document" (tenant text, doctype text, name text, data text);
INSERT INTO "tabPulsar Document" VALUES
 ('cortex', 'Pulsar User', 'a', '{"is_stick": 1, "stick_id": "b-work", "enabled": 1}'),
 ('cortex', 'Pulsar User', 'b', '{"is_stick": 1, "stick_id": "b-lost", "enabled": 0, "gone_on": "2027-01-02 10:00:00"}'),
 ('cortex', 'Pulsar User', 'c', '{"is_stick": true, "stick_id": "b-old"}'),
 ('acme', 'Pulsar User', 'd', '{"is_stick": 1, "stick_id": "b-left", "enabled": true}'),
 ('acme', 'Pulsar User', 'e', '{"is_stick": 1, "stick_id": "b-closed", "enabled": false, "gone_on": "2027-01-02 10:00:00"}'),
 ('acme', 'Pulsar User', 'sam@acme.test', '{"enabled": 1}');
"""
LOG = """{"message":"switched off the accounts of Sticks that are gone","sticks":50}
{"message":"something else","sticks":7}
{"message":"switched off the accounts of Sticks that are gone","sticks":3}
{"message":"closing the accounts of Sticks that are gone failed, tried again at the next pass","org":"acme"}
"""


def run(docker, *args, **env):
    return subprocess.run(["bash", "-c", '%s\nexport -f docker; bash "$@"' % docker, "x", str(SCRIPT), *args], capture_output=True, text=True,
                          env=dict(os.environ, **env))


class Script(unittest.TestCase):
    def test_it_takes_nothing_and_says_no_reason(self):
        self.assertEqual(run("docker() { :; }", "x").returncode, 2)
        r = run("docker() { echo secret >&2; return 1; }")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the hub's database was not found\n"))

    def test_the_workflow_offers_it(self):
        self.assertIn("accounts-look) file=stick_accounts_look.sh ACTION= ;;", WORKFLOW)
        self.assertIn("accounts-look", WORKFLOW[WORKFLOW.index("options: ["):].splitlines()[0])


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class Counts(unittest.TestCase):
    def psql(self, sql, db="postgres"):
        r = subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"], "-U", "postgres",
                            "-d", db], input=sql, capture_output=True, text=True, env=dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"]))
        self.assertEqual(r.returncode, 0, r.stderr)

    def setUp(self):
        for db, sql in (("sticks_shared", ENGINE), ("accounts_hub", HUB)):
            self.psql("DROP DATABASE IF EXISTS %s;" % db)
            self.psql("CREATE DATABASE %s;" % db)
            self.psql(sql, db)

    def tearDown(self):
        for db in ("sticks_shared", "accounts_hub"):
            self.psql("DROP DATABASE IF EXISTS %s;" % db)

    def test_each_is_counted_once_and_nobody_is_named(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log") as f:
            f.write(LOG)
            f.flush()
            r = run(DOCKER, ENGINE_LOG=f.name, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"])
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout.splitlines(), [
            "Sticks at work: 3, account open 1, switched off 1 (as gone 1), no account 1, no key 1",
            "archived Sticks: 1, account open 1, switched off 0 (as gone 0), no account 0, no key 0",
            "Sticks that are gone: 2, account still open 1, switched off 1 (as gone 1), key still kept 1",
            "the engine in the last day: 53 switched off in 2 passes, 1 calls failed"])


if __name__ == "__main__":
    unittest.main()
