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
"""The list of business addresses the certificate service works from follows the hub by itself (queue item 381):
scripts/business_addresses.sh with a made-up platform folder and a docker that answers as the test says."""
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "business_addresses.sh"
DEPLOY = (SCRIPTS / "deploy_master_control_plane.sh").read_text()

DOCKER = """#!/bin/sh
W=%s
echo "$*" >>$W/calls
case "$*" in
"ps "*) [ -f $W/no-hub ] || echo hub1 ;;
*site_config.json*) echo '{"db_name": "p_hub_1"}' ;;
*psql*) [ -f $W/rows ] && cat $W/rows ;;
*"pulsar.engine_spaces hosts"*) echo "a log line"; cat $W/hosts; exit $(cat $W/code 2>/dev/null || echo 0) ;;
esac
"""


class BusinessAddresses(unittest.TestCase):
    def setUp(self):
        self.w = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.w, True)
        (self.w / "bin").mkdir()
        (self.w / "platform/sites/routes").mkdir(parents=True)
        self.tool("docker", DOCKER % self.w)
        self.list = self.w / "platform/sites/routes/businesses.list"
        self.env(PULSAR_MULTI_TENANT="1", BUSINESS_BASE_DOMAIN="usesticks.com", SITE_NAME="platform.usesticks.com")
        self.hub("1 aaa", "sp.usesticks.com")

    def tool(self, name, text):
        path = self.w / "bin" / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def env(self, **kw):
        (self.w / "platform/.env").write_text("".join("%s=%s\n" % i for i in kw.items()))

    def hub(self, rows, *hosts, code=0):
        """What the database and the hub's own command answer from now on."""
        (self.w / "rows").write_text(rows + "\n") if rows else (self.w / "rows").unlink(missing_ok=True)
        (self.w / "hosts").write_text("".join(h + "\n" for h in hosts))
        (self.w / "code").write_text(str(code))

    def run_it(self, arg="once", **env):
        full = {"PATH": "%s:%s" % (self.w / "bin", os.environ["PATH"]), "BUSINESS_ADDRESSES_PLATFORM": str(self.w / "platform"),
                "BUSINESS_ADDRESSES_STATE": str(self.w / "state"), "BUSINESS_ADDRESSES_LOG": str(self.w / "log"),
                "BUSINESS_ADDRESSES_CERTS": str(self.w / "live"), "BUSINESS_ADDRESSES_SWITCH_LOCK": str(self.w / "switch.lock"), **env}
        r = subprocess.run(["bash", str(SCRIPT), arg], env=full, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def listed(self):
        return self.list.read_text().split() if self.list.exists() else None

    def asked_the_hub(self):
        calls = (self.w / "calls").read_text().split("\n") if (self.w / "calls").exists() else []
        return len([c for c in calls if "engine_spaces hosts" in c])

    def age(self, seconds):
        at = self.w / "state/at"
        at.write_text(str(int(at.read_text()) - seconds))

    def test_nothing_until_the_switch_has_been_made(self):
        for env in ({}, {"BUSINESS_BASE_DOMAIN": "usesticks.com"}, {"PULSAR_MULTI_TENANT": "1"},
                    {"PULSAR_MULTI_TENANT": "1", "BUSINESS_BASE_DOMAIN": "usesticks.com;x"}):
            self.env(**env)
            self.run_it()
            self.assertIsNone(self.listed())
        self.assertFalse((self.w / "calls").exists())

    def test_a_new_business_is_on_the_list_at_the_next_look(self):
        self.run_it()
        self.assertEqual(self.listed(), ["sp.usesticks.com"])
        self.hub("2 bbb", "sp.usesticks.com", "acm.usesticks.com")
        self.run_it()
        self.assertEqual(self.listed(), ["acm.usesticks.com", "sp.usesticks.com"])
        self.assertEqual(oct(self.list.stat().st_mode & 0o777), "0o644")
        self.assertNotIn("usesticks", (self.w / "log").read_text())  # counts only

    def test_the_hub_is_asked_only_when_its_businesses_changed_or_after_an_hour(self):
        for _ in range(3):
            self.run_it()
        self.assertEqual(self.asked_the_hub(), 1)
        self.age(3600)
        self.run_it()
        self.assertEqual(self.asked_the_hub(), 2)

    def test_when_the_rows_can_not_be_read_the_hub_is_asked_every_five_minutes(self):
        self.hub("", "sp.usesticks.com")
        self.run_it()
        self.run_it()
        self.assertEqual(self.asked_the_hub(), 1)
        self.age(300)
        self.run_it()
        self.assertEqual(self.asked_the_hub(), 2)

    def test_a_business_that_is_switched_off_leaves_the_list(self):
        self.hub("2 bbb", "sp.usesticks.com", "acm.usesticks.com")
        self.run_it()
        self.hub("2 ccc", "sp.usesticks.com")
        self.run_it()
        self.assertEqual(self.listed(), ["sp.usesticks.com"])

    def test_a_hub_that_fails_or_answers_nothing_changes_nothing(self):
        self.run_it()
        for rows, hosts, code in (("2 b", ["sp.usesticks.com", "acm.usesticks.com"], 1), ("3 c", [], 0)):
            self.hub(rows, *hosts, code=code)
            self.run_it()
            self.assertEqual(self.listed(), ["sp.usesticks.com"])
        (self.w / "no-hub").write_text("")
        self.run_it()
        self.assertEqual(self.listed(), ["sp.usesticks.com"])
        (self.w / "no-hub").unlink()
        self.hub("4 d", "sp.usesticks.com", "acm.usesticks.com")  # and it is asked again, not remembered as done
        self.run_it()
        self.assertEqual(len(self.listed()), 2)

    def test_only_names_a_certificate_can_hold_right_under_the_base(self):
        self.hub("9 z", "sp.usesticks.com", "a_b.usesticks.com", "a.b.usesticks.com", "evil.example", "-x.usesticks.com",
                 "spXusesticks.com", "usesticks.com", "l" * 63 + ".usesticks.com", "l" * 64 + ".usesticks.com")
        self.run_it()
        self.assertEqual(self.listed(), ["l" * 63 + ".usesticks.com", "sp.usesticks.com"])

    def test_it_keeps_out_of_a_running_switch(self):
        lock = self.w / "switch.lock"
        with subprocess.Popen(["flock", str(lock), "sh", "-c", "echo in; read x"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as held:
            held.stdout.readline()
            self.run_it()
            self.assertIsNone(self.listed())
            held.communicate("\n")
        self.run_it()
        self.assertEqual(self.listed(), ["sp.usesticks.com"])
        # and it lets go of the switch's lock, or a switch would refuse to start
        self.assertEqual(subprocess.run(["flock", "-n", str(lock), "true"]).returncode, 0)

    def test_it_never_waits_for_the_hubs_tables(self):
        self.run_it()
        call = next(c for c in (self.w / "calls").read_text().split("\n") if "engine_spaces hosts" in c)
        self.assertIn("lock_timeout=2000", call)

    def test_a_run_looks_several_times_and_ends_within_its_minute(self):
        self.assertIn("PAUSE:-10}\nRUN=${BUSINESS_ADDRESSES_RUN:-50}\n", SCRIPT.read_text())
        start = time.monotonic()
        self.run_it("", BUSINESS_ADDRESSES_PAUSE="1", BUSINESS_ADDRESSES_RUN="4")
        self.assertLess(time.monotonic() - start, 5)
        looks = [c for c in (self.w / "calls").read_text().split("\n") if "psql" in c]
        self.assertGreaterEqual(len(looks), 3)

    def test_status_gives_counts_only(self):
        self.hub("2 b", "sp.usesticks.com", "acm.usesticks.com")
        self.run_it()
        (self.w / "live/sp.usesticks.com").mkdir(parents=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "3",
                        "-subj", "/CN=x", "-keyout", "/dev/null", "-out", str(self.w / "live/sp.usesticks.com/fullchain.pem")],
                       check=True, capture_output=True)
        self.assertEqual(self.run_it("status"),
                         "business addresses: 2, with a certificate: 1, waiting: 1, ending within 14 days: 1\n")

    def test_the_deploy_installs_it_and_hub_cert_reads_its_new_script(self):
        self.assertIn("install -m 0755 scripts/business_addresses.sh /usr/local/sbin/rokct-business-addresses &&", DEPLOY)
        self.assertIn("'* * * * * root /usr/local/sbin/rokct-business-addresses' >/etc/cron.d/rokct-business-addresses &&", DEPLOY)
        self.assertLess(DEPLOY.index("docker compose restart ingress &&"), DEPLOY.index("docker compose restart -t 60 hub-cert &&"))


if __name__ == "__main__":
    unittest.main()
