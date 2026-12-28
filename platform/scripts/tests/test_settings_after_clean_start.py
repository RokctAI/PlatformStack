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
"""The look at which settings the clean start took (scripts/settings_after_clean_start.sh): it takes nothing, writes nothing and
prints names only, never a value. The second part needs HUB_CHECK_PG_PORT, with psql, pg_dump and pg_restore at hand."""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "settings_after_clean_start.sh"
TEXT = SCRIPT.read_text()
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
# docker exec [-i] [-e PGOPTIONS=...] <container> <program> ...: the program itself, on the made-up database.
DOCKER = '''docker() { shift; while :; do case "$1" in -i) shift ;; -e) export "$2"; shift 2 ;; *) break ;; esac; done; shift; "$@"; }'''


def run(state, docker=DOCKER, *args, **env):
    return subprocess.run(["bash", "-c", '%s\nexport -f docker; bash "$@"' % docker, "x", str(SCRIPT), *args], capture_output=True, text=True,
                          env=dict(os.environ, FRESH_STATE_DIR=state, **env))


class Script(unittest.TestCase):
    def test_it_takes_nothing_and_can_only_read(self):
        self.assertIn("default_transaction_read_only=on", TEXT)
        self.assertEqual(run("/nowhere", DOCKER, "x").returncode, 2)

    def test_without_the_copy_it_says_so(self):
        r = run("/nowhere")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the copy of the clean start is not on the server\n"))

    def test_the_workflow_offers_it(self):
        self.assertIn("count-sticks, settings-look]", WORKFLOW)
        self.assertIn("settings-look) file=settings_after_clean_start.sh ACTION= ;;", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class Compared(unittest.TestCase):
    def setUp(self):
        self.env = {"PGHOST": "127.0.0.1", "PGPORT": os.environ["HUB_CHECK_PG_PORT"], "PGUSER": "postgres", "PGPASSWORD": os.environ["HUB_CHECK_PG_PASSWORD"]}
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(self.sql, "DROP DATABASE IF EXISTS settings_look;", "postgres")
        self.sql("DROP DATABASE IF EXISTS settings_look;", "postgres")
        self.sql("CREATE DATABASE settings_look;", "postgres")
        self.sql('CREATE TABLE "tabPulsar Document" (tenant varchar(64), doctype varchar(140), name varchar(140), data text);')

    def sql(self, text, db="settings_look"):
        r = subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", db], input=text, capture_output=True, text=True, env=dict(os.environ, **self.env))
        self.assertEqual(r.returncode, 0, r.stderr)

    def rows(self, *rows):
        self.sql('TRUNCATE "tabPulsar Document";' + "".join(
            'INSERT INTO "tabPulsar Document" VALUES (\'%s\', \'%s\', \'%s\', $j$%s$j$);' % (t, d, n, json.dumps(v)) for t, d, n, v in rows))

    def test_it_names_what_went_and_shows_no_value(self):
        home, shared = "sticks-platforms", "_shared"
        self.rows((home, "Weather Settings", "Weather Settings", {"default_location": "private\ttown\\n", "modified": "x", "empty": ""}),
                  (home, "Hub Settings", "Hub Settings", {"mode": "private-a", "kept": 1}),
                  (home, "Pulsar Secret", "s", {"doctype_name": "Brain Settings", "docname": "Brain Settings", "fieldname": "api_key", "value": "private"}),
                  (home, "Pulsar Secret", "t", {"doctype_name": "User", "docname": "private@person", "fieldname": "pin", "value": "private"}),
                  (home, "Email Account", "private-box", {}), (home, "Plan Answer", "p", {"question_key": "head_office", "answer": "private"}),
                  ("acme-private", "Hub Settings", "Hub Settings", {"mode": "x"}), (shared, "Role", "R", {}))
        copy = pathlib.Path(self.dir.name, "copy")
        copy.mkdir()
        (copy / "hub_db").write_text("settings_look\n")
        (copy / "whole").write_text("x")
        dump = subprocess.run(["pg_dump", "-Fc", "-d", "settings_look"], capture_output=True, env=dict(os.environ, **self.env))
        self.assertEqual(dump.returncode, 0, dump.stderr)
        (copy / "settings_look.pgdump").write_bytes(dump.stdout)
        pathlib.Path(self.dir.name, "state").write_text("phase=started\ncopy=%s\n" % copy)
        self.rows((home, "Hub Settings", "Hub Settings", {"mode": "private-b", "kept": 1}), (shared, "Role", "R", {}),
                  ("cortex", "Address", "a", {"is_your_company_address": 1, "city": "private"}))
        r = run(self.dir.name, **self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("private", r.stdout)
        self.assertEqual(r.stdout.splitlines(), [
            "sticks-platforms: company address with a town no (before: no), head office answered no (before: yes)",
            "supacharge: company address with a town no (before: no), head office answered no (before: no)",
            "cortex: company address with a town yes (before: no), head office answered no (before: no)",
            "polaris: company address with a town no (before: no), head office answered no (before: no)",
            "== Sticks Platforms", "setting Hub Settings, different: mode", "setting Weather Settings, gone: default_location",
            "key gone: Brain Settings: api_key", "key gone: User (one of its rows): pin",
            "list empty now: Email Account (1)", "list empty now: Plan Answer (1)",
            "== what every business starts with", "== the platform's own list"])


if __name__ == "__main__":
    unittest.main()
