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

"""Ray's own businesses on the one site (pulsar_deploy_run.sh own-businesses-look and -add): the look takes nothing and
makes no backup, the add makes a backup first and stops when it can't, both run the hub's own command, and the public log
gets short names and counts only."""
import contextlib
import io
import pathlib
import subprocess
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WRAPPER = (HERE.parent / "pulsar_deploy_run.sh").read_text()
BLOCK = WRAPPER[WRAPPER.index("\nown-businesses-look | own-businesses-add | coupon-ends-look | coupon-ends-set)\n") + 1:]
BLOCK = BLOCK[:BLOCK.index("\n  exit $?\n  ;;\n") + 15]
SOURCE = BLOCK[BLOCK.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]
LINK = WRAPPER[WRAPPER.index("\nown-businesses-link)\n") + 1:]
LINK = LINK[:LINK.index("\n  exit $?\n  ;;\n") + 15]
LINK_SOURCE = LINK[LINK.index("<<'PY'"):]
LINK_SOURCE = LINK_SOURCE[LINK_SOURCE.index("\n") + 1:LINK_SOURCE.index("\nPY\n") + 1]
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "signup-ops.yml").read_text()


EXEC = ("docker compose exec -T -u pulsar -e STICKS_ENGINE_URL=http://sticks-engine:3100 "
        "-e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 app python - ")


class Action(unittest.TestCase):
    def run_block(self, action, *args, backup=0):
        script = ("die() { echo \"$*\" >&2; exit 2; }\nROOT_DIR=/\naction=$1; shift\n"
                  "docker() { cat >/dev/null; echo \"docker $*\"; }\nbash() { echo \"$HUB_DB_BACKUPS $*\" >&3; return %d; }\n"
                  "case $action in\n%s\nesac\n" % (backup, BLOCK))
        r = subprocess.run(["bash", "-c", "exec 3>&1; " + script, "x", action, *args], capture_output=True, text=True)
        return r.returncode, r.stdout

    def test_the_look_takes_nothing_and_makes_no_backup(self):
        self.assertEqual(self.run_block("own-businesses-look"),
                         (0, EXEC + "own-businesses-look\n"))
        self.assertEqual(self.run_block("own-businesses-look", "x"), (2, ""))

    def test_the_add_makes_a_backup_first_and_stops_without_one(self):
        backup = "/var/backups/rokct/own-businesses scripts/hub_db_backup.sh\n"
        self.assertEqual(self.run_block("own-businesses-add", backup=1), (2, backup))
        self.assertEqual(self.run_block("own-businesses-add"),
                         (0, backup + "backup made and read back: yes\n" + EXEC + "own-businesses-add\n"))
        self.assertEqual(self.run_block("own-businesses-add", "all"), (2, ""))

    def test_the_day_a_coupon_ends(self):
        backup = "/var/backups/rokct/own-businesses scripts/hub_db_backup.sh\n"
        self.assertEqual(self.run_block("coupon-ends-look"), (0, EXEC + "coupon-ends-look\n"))
        self.assertEqual(self.run_block("coupon-ends-set", "2027-01-18"),
                         (0, backup + "backup made and read back: yes\n" + EXEC + "coupon-ends-set 2027-01-18\n"))
        self.assertEqual(self.run_block("coupon-ends-set", "2027-01-18", backup=1), (2, backup))
        for wrong in ((), ("soon",), ("2027-01-18", "x"), ("2027-01-18; id",)):
            self.assertEqual(self.run_block("coupon-ends-set", *wrong), (2, ""), wrong)

    def test_the_log_says_how_the_coupon_ends_and_nothing_else(self):
        said = {}
        exec(compile(SOURCE, "own-businesses", "exec"), said)  # noqa: S102  our own script
        one = {"coupons": 1, "changed": True, "uses": 1, "ends_on": "2027-01-18", "just_ends": True}
        for out, text in ((one, "used: 1; the last free day is the same for everybody: 2027-01-18; it just ends, with no card emails: yes; changed now: yes"),
                          ({"coupons": 2, "changed": False}, "free coupons it could be: 2; it has to be one, so nothing is changed")):
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                said["show"](out)
            self.assertIn(text, log.getvalue())
        self.assertIn("coupon-ends-set) who=", WRAPPER)
        for action in ("coupon-ends-look", "coupon-ends-set"):
            self.assertIn("RUN " + action, WORKFLOW)

    def test_the_engine_is_named_as_the_hubs_start_script_names_it(self):
        """A business made without it is one that the Sticks engine never heard of (2026-12-25)."""
        start = (HERE.parents[1] / "pulsar" / "entrypoint.sh").read_text()
        for value in ("http://sticks-engine:3100", "/sticks-engine/secrets/engine_secret", "0.0.0.0:8001"):
            self.assertIn(value, start)
            self.assertIn("=" + value, EXEC)

    def test_the_add_takes_its_turn(self):
        self.assertIn('own-businesses-add) who="adding Ray\'s own businesses"', WRAPPER)

    def test_its_python_compiles_runs_the_hubs_command_and_prints_no_email(self):
        compile(SOURCE, "own-businesses", "exec")
        self.assertIn('"control:setup_own_businesses", "control:coupon_just_ends"', SOURCE)
        self.assertIn("default_transaction_read_only", SOURCE)  # the look can't write
        for word in ("owner", "email", "address", "needs\") or ()))"):
            self.assertNotIn('row.get("%s")' % word, SOURCE.replace('row.get("needs") or ()', ""))

    def test_the_link_takes_nothing_takes_its_turn_and_never_prints_his_email(self):
        script = ("die() { echo \"$*\" >&2; exit 2; }\nROOT_DIR=/\naction=$1; shift\n"
                  "docker() { cat >/dev/null; echo \"docker $*\"; }\ncase $action in\n%s\nesac\n" % LINK)
        run = lambda *a: subprocess.run(["bash", "-c", script, "x", *a], capture_output=True, text=True)
        self.assertEqual((run("own-businesses-link").returncode, run("own-businesses-link").stdout),
                         (0, "docker compose exec -T -u pulsar app python -\n"))
        self.assertEqual(run("own-businesses-link", "x").returncode, 2)
        self.assertIn('own-businesses-link) who="linking Ray\'s own businesses', WRAPPER)
        compile(LINK_SOURCE, "own-businesses-link", "exec")
        self.assertIn("pw.add(store, admin, key, by=admin)", LINK_SOURCE)
        self.assertNotIn("print(admin", LINK_SOURCE.replace(" ", ""))
        self.assertNotIn("%s" % "admin)", [l.strip() for l in LINK_SOURCE.splitlines() if l.strip().startswith("print(")])

    def test_the_workflow_offers_all_three(self):
        for action in ("own-businesses-look", "own-businesses-add", "own-businesses-link"):
            self.assertIn(action, WORKFLOW)
            self.assertIn("%s) RUN %s ;;" % (action, action), WORKFLOW)


if __name__ == "__main__":
    unittest.main()
