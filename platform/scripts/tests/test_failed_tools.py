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

"""Why a Stick's tools failed (scripts/failed_tools.sh): it can only read, says right what a real Postgres holds and prints no
error's words and no name. The part on a database needs HUB_CHECK_PG_PORT."""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "failed_tools.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()


def ended(tool, error=None):
    return json.dumps({"timestamp": "t", "message": "agent.tool.completed", "tool": tool, "tool.outcome": "error" if error else "succeeded",
                       **({"tool.error": error} if error else {})}, separators=(",", ":"))


LOG = "\n".join([ended("pulsar_update", "This is not in your plan. Tell the person"), ended("pulsar_get", "This is not in your plan."), ended("pulsar_get"),
                 ended("shell", "exit code 1"), ended("list_files", "ENOENT: no such file or directory, scandir '/data/home/sticks/thandi'"),
                 ended("SECRETAPP_READ", "Thandi's gate code is 4711"), ended("connect_app", "Gmail cannot be connected right now."),
                 '{"message":"something.else","text":"Thandi"}', "agent.tool.completed without json"])
WHERE = 'docker() { case "$*" in *datname*) echo hub;; *to_regclass*|*"EXISTS"*) echo t;; *) echo "$*";; esac; }'


def run(docker, *args, log=LOG):
    with tempfile.NamedTemporaryFile("w", suffix=".log") as f:
        f.write(log + "\n")
        f.flush()
        return subprocess.run(["bash", "-c", '%s\nexport -f docker; bash "$@"' % docker, "x", str(SCRIPT), *args],
                              capture_output=True, text=True, env=dict(os.environ, ENGINE_LOG=f.name))


class Script(unittest.TestCase):
    def test_it_can_only_read(self):
        r = run(WHERE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("exec -i"), r.stdout.count("-c default_transaction_read_only=on"))
        self.assertGreaterEqual(r.stdout.count("exec -i"), 3)
        for wrong in (["x"], ["7", "7"], ["7;"]):
            self.assertEqual(run("docker() { :; }", *wrong).returncode, 2)

    def test_a_look_that_fails_shows_no_reason(self):
        r = run("docker() { echo secret >&2; return 1; }")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the hub's database was not found\n"))

    def test_the_reasons_without_a_word_of_the_error(self):
        out = run(WHERE).stdout
        for line in ("failed | pulsar_get | the plan leaves it out | 1, and 1 went well", "failed | pulsar_update | the plan leaves it out | 1, and 0 went well",
                     "failed | shell | a command that ended with a fault | 1", "failed | list_files | not there | 1", "failed | every other tool | another reason | 1",
                     "failed | connect_app | cannot be connected right now | 1", "all tools: 1 went well, 6 failed"):
            self.assertIn(line, out)
        for word in ("SECRETAPP", "handi", "4711", "scandir"):
            self.assertNotIn(word, out)

    def test_the_workflow_offers_it(self):
        self.assertIn("failed-tools) file=failed_tools.sh ACTION= ;;", WORKFLOW)
        self.assertIn("run-seconds, failed-tools,", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class OnADatabase(unittest.TestCase):
    def psql(self, sql, db):
        return subprocess.run(["psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"],
                               "-U", "postgres", "-d", db], input=sql, text=True, capture_output=True, check=True,
                              env=dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"])).stdout

    def setUp(self):
        for db in ("sticks_shared", "failed_tools_hub"):
            self.psql(f"DROP DATABASE IF EXISTS {db}", "postgres")
            self.psql(f"CREATE DATABASE {db}", "postgres")
            self.addCleanup(self.psql, f"DROP DATABASE {db}", "postgres")
        rows = [("cortex", "Hub Features", "Hub Features", {"allowed_plugins": json.dumps(["email", "pulsar-accounts", "pulsar-crm", "pulsar-documents", "pulsar-selling", "pulsar-stock", "tenders"])}),
                ("polaris", "Hub Features", "Hub Features", {"allowed_plugins": "null"}),
                ("cortex", "Project", "PROJ-0001", {"status": "Completed", "project_name": "Thandi's tender"}), ("cortex", "Project", "PROJ-0002", {"status": "Odd words"}),
                ("acme", "Project", "PROJ-0001", {"status": "Open"}),
                *(("cortex", "Task", f"T{n}", {"project": "PROJ-0001", "status": s}) for n, s in enumerate(("Open", "Working", "Completed", "Cancelled"))),
                ("acme", "Task", "T9", {"project": "PROJ-0001", "status": "Open"})]
        quoted = ", ".join("(%s)" % ", ".join("'" + str(c if isinstance(c, str) else json.dumps(c)).replace("'", "''") + "'" for c in r) for r in rows)
        self.psql(f'CREATE TABLE "tabPulsar Document" (tenant text, doctype text, name text, data text); INSERT INTO "tabPulsar Document" VALUES {quoted};', "failed_tools_hub")
        self.psql("""CREATE TABLE computers (id text, scope text); CREATE TABLE bots (id text, "computerId" text, "archivedAt" timestamp);
                     INSERT INTO computers VALUES ('a', 'team'), ('b', 'dedicated');
                     INSERT INTO bots VALUES ('1', 'a', NULL), ('2', 'a', NULL), ('3', 'b', NULL), ('4', NULL, NULL), ('5', 'a', now());""", "sticks_shared")

    def test_what_it_says(self):
        docker = """docker() { while [ "$1" != psql ]; do case "$1" in PGOPTIONS=*) export "${1?}";; esac; shift; done; shift
          psql -h 127.0.0.1 -p "$HUB_CHECK_PG_PORT" "$@"; }"""
        os.environ["PGPASSWORD"] = os.environ["HUB_CHECK_PG_PASSWORD"]
        r = run(docker, log="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "cortex: the hub's list leaves out pulsar-hr, pulsar-maintenance, pulsar-manufacturing, pulsar-projects, pulsar-quality",
            "supacharge: the hub's list was never sent", "polaris: the hub's list leaves nothing out", "sticks-platforms: the hub's list was never sent",
            "cortex PROJ-0001: Completed, tasks still open 2", "cortex PROJ-0002: another state, tasks still open 0",
            "Sticks on a shared computer 2, on one of their own 1, other 1", "all tools: 0 went well, 0 failed"])


if __name__ == "__main__":
    unittest.main()
