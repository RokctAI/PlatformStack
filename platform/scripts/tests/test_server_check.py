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

# Tests for server-check of pulsar_deploy_run.sh (agent queue item 724) on a made-up server: every program it asks is a
# stand-in, and a stand-in that is asked to change something fails the test.
import gzip
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

WRAPPER = Path(__file__).resolve().parents[1] / "pulsar_deploy_run.sh"
SAFE = "LISTEN 0 4096 {} 0.0.0.0:*"
# what each program may be asked; everything else counts as a change
ALLOWED = {"ufw": ["status"], "iptables": ["-S INPUT", "-w -S f2b-sshd"], "ip6tables": ["-w -S f2b-sshd"], "nft": ["list ruleset", "list table inet f2b-table"],
           "fail2ban-client": ["status sshd", "get sshd actions", "get sshd banip"], "sshd": ["-T"], "ss": ["-ltnH"],
           "apt-config": ["dump"], "systemctl": ["is-active apt-daily-upgrade.timer"], "unattended-upgrade": [],
           "apt-get": ["-s -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= dist-upgrade"]}
GOOD = ["0.0.0.0:22", "[::]:22", "0.0.0.0:80", "[::]:443", "*:25", "0.0.0.0:587", "127.0.0.1:5432", "172.18.0.1:8000", "[::1]:3100",
        "127.0.0.53%lo:53"]


class ServerCheck(unittest.TestCase):
    def look(self, doors=GOOD, ufw="Status: active", iptables="-P INPUT ACCEPT", nft="", guard=True, password="no", tool="iptables-multiport", held="",
             kept_out="", away=(), system="24.04", today="2027-01-01", by_itself="1", restart=None,
             waits="", fetched=1, history=()):
        with tempfile.TemporaryDirectory() as d:
            say = {"ufw": ufw, "iptables": iptables, "nft": nft, "sshd": f"port 22\npasswordauthentication {password}",
                   "ss": "\n".join(SAFE.format(x) for x in doors), "fail2ban-client": "ok" if guard else None, "ip6tables": "",
                   "apt-config": f'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "{by_itself}";', "systemctl": "active",
                   "unattended-upgrade": "", "apt-get": waits}
            answers = {"get sshd actions": f"The jail sshd has the following actions:\n{tool}", "get sshd banip": held,
                       "-w -S f2b-sshd": kept_out, "list table inet f2b-table": kept_out}
            for name, text in say.items():
                if name in away:
                    continue
                body = "#!/bin/bash\n"
                for asked in ALLOWED[name]:
                    said = answers.get(asked, text)
                    say_it = f"cat <<'X'\n{said}\nX\nexit 0" if text is not None else "exit 255"
                    body += f'if [ "$*" = "{asked}" ]; then\n{say_it}\nfi\n'
                Path(d, name).write_text(f'{body}echo "$0 $*" >>{d}/changed; exit 9\n')
                Path(d, name).chmod(0o755)
            Path(d, "id").write_text("#!/bin/bash\necho 0\n")
            Path(d, "id").chmod(0o755)
            Path(d, "os-release").write_text(f'PRETTY_NAME="Something {system}"\nVERSION_ID="{system}"\nID={"debian" if system == "12" else "ubuntu"}\nID_LIKE=debian\n')
            Path(d, "apt").mkdir()
            Path(d, "lists").touch()
            os.utime(Path(d, "lists"), (time.time() - fetched * 86400 - 60,) * 2)
            for name, days, what in history:
                day = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
                text = f"\nStart-Date: {day}  06:00:00\nCommandline: x\n{what}: openssl:amd64 (1, 2)\nEnd-Date: {day}  06:00:09\n".encode()
                Path(d, "apt", name).write_bytes(gzip.compress(text) if name.endswith(".gz") else text)
            if restart is not None:
                Path(d, "reboot-required").touch()
                os.utime(Path(d, "reboot-required"), (time.time() - restart * 86400 - 60,) * 2)
            # a copy that finds the stand-ins first; the wrapper sets its own PATH
            copy, text = Path(d, "wrapper.sh"), WRAPPER.read_text(encoding="utf-8")
            self.assertEqual(text.count("export PATH="), 1)
            text = text.replace("export PATH=", f"export PATH={d}:").replace("sleep 3", ":")
            text = text.replace("/etc/os-release", f"{d}/os-release").replace("/var/run/reboot-required", f"{d}/reboot-required")
            text = text.replace("/var/lib/apt/periodic/", f"{d}/none/").replace("/var/lib/apt/lists", f"{d}/lists").replace("/var/log/apt/", f"{d}/apt/")
            text = text.replace("$(date -u +%Y)", today[:4]).replace("$(date -u +%m)", today[5:7])
            if away:  # a program that isn't on the server: only the stand-ins and the plain tools are found
                for name in ("bash", "cat", "grep", "awk", "sed", "sort", "tr", "head", "paste", "stat", "date", "zcat", "gzip"):
                    Path(d, name).symlink_to(shutil.which(name))
                text = text.replace(f"export PATH={d}:", f"export PATH={d} #")
            copy.write_text(text, encoding="utf-8")
            run = subprocess.run(["bash", str(copy), "server-check"], capture_output=True, text=True, cwd=d)
            self.assertFalse(Path(d, "changed").exists(), "it asked for a change")
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def test_all_in_order(self):
        said = self.look()
        self.assertIn("firewall on: yes", said)
        self.assertIn("websites (443) open to everybody: yes", said)
        self.assertIn("database (5432) open to everybody: no", said)
        self.assertIn("hub (8000) open to everybody: no", said)
        self.assertIn("other doors open to everybody: 0", said)
        self.assertIn("needs a look: nothing", said)

    def test_until_when_its_own_system_is_looked_after(self):
        fixes = "the server's own system still gets security fixes: "
        for system, today, answer in (
                ("24.04", "2027-01-01", "yes, months left: 29"), ("24.04", "2029-05-31", "yes, months left: 1"), ("24.04", "2029-06-01", "no"),
                ("26.04", "2027-01-01", "yes, months left: 53"), ("25.04", "2025-12-31", "yes, months left: 1"), ("25.04", "2026-01-31", "no"),
                ("25.10", "2026-06-30", "yes, months left: 1"), ("25.10", "2026-07-31", "no"), ("26.10", "2027-01-01", "yes, months left: 6"),
                ("12", "2027-01-01", "unknown"), ("", "2027-01-01", "unknown")):
            said = self.look(system=system, today=today)
            self.assertIn(fixes + answer + "\n", said, system)
            needs = said.splitlines()[-1]
            self.assertEqual(needs == "needs a look: nothing", answer.startswith("yes") and int(answer.split(": ")[1]) > 6, (system, today, needs))
            if system:
                self.assertNotIn(system, said)  # which one it is, is not for a public log

    def test_fixes_that_stay_out(self):
        self.assertIn("they go in by themselves: yes\n", self.look())
        self.assertIn("some of them wait for a restart of the server: no\n", self.look())
        for other in ({"by_itself": "0"}, {"away": ["unattended-upgrade"]}):
            self.assertIn("needs a look: they go in by themselves: no", self.look(**other))
        self.assertTrue(self.look(restart=3).endswith("needs a look: nothing\n"))
        self.assertIn("needs a look: security fixes wait for a restart of the server for 40 days", self.look(restart=40))

    def test_what_waits_to_go_in(self):
        self.assertIn("updates that wait to go in: 0, for security: 0\nthe list of updates was last fetched: 1 days ago\nupdates last went in: not known\n", self.look())
        waits = ("Inst openssl [3.0.13-0ubuntu3.4] (3.0.13-0ubuntu3.5 Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security [amd64])\n"
                 "Inst tzdata [1] (2 Ubuntu:24.04/noble-updates [all])\nInst docker-ce [1] (2 Docker CE:noble [amd64])\nConf openssl (3 x/noble-security [amd64])")
        said = self.look(waits=waits, fetched=40, history=(("history.log", 200, "Install"), ("history.log.1.gz", 90, "Upgrade"), ("history.log.2.gz", 120, "Upgrade")))
        self.assertIn("updates that wait to go in: 3, for security: 1\nthe list of updates was last fetched: 40 days ago\nupdates last went in: 90 days ago\n", said)
        self.assertIn("needs a look: security fixes wait to go in: 1; the list of updates is 40 days old", said)
        self.assertNotIn("openssl", said)
        self.assertIn("updates that wait to go in: could not read", self.look(waits=None))

    def test_no_firewall_and_no_guard(self):
        said = self.look(ufw="Status: inactive", guard=False, password="yes")
        self.assertIn("firewall on: no", said)
        self.assertIn("the server's own login takes a password: yes", said)
        self.assertRegex(said, r"needs a look: firewall on: no; password guessers .* blocked: no\n")

    def blocked(self, **server):
        said = self.look(**server)
        for word in ("203.0.113", "2001:db8"):
            self.assertNotIn(word, said)  # the log is public
        line = next(x for x in said.splitlines() if x.startswith("password guessers"))
        self.assertEqual("needs a look: nothing" in said, line.endswith(": yes"), said)
        return line.split(" are blocked: ")[1]

    def test_guessers_that_are_only_counted_are_not_blocked(self):
        self.assertEqual(self.blocked(), "yes")
        self.assertEqual(self.blocked(tool="nftables"), "yes")
        self.assertEqual(self.blocked(tool="nftables", away=["nft"]), "no, they are only counted: the tool of its blocks is not on this server")
        self.assertEqual(self.blocked(tool="sendmail"), "no, they are only counted: the tool of its blocks is not on this server")
        self.assertEqual(self.blocked(held="203.0.113.7 203.0.113.8"), "no, they are only counted: nobody on its list is kept out")
        self.assertEqual(self.blocked(held="203.0.113.7", kept_out="-A f2b-sshd -s 203.0.113.70/32 -j REJECT"),
                         "no, they are only counted: nobody on its list is kept out")
        self.assertEqual(self.blocked(held="203.0.113.7", kept_out="-A f2b-sshd -s 203.0.113.7/32 -j REJECT"), "yes")
        self.assertEqual(self.blocked(held="2001:db8::7", kept_out="-A f2b-sshd -s 2001:db8::7/128 -j REJECT"), "yes")
        self.assertEqual(self.blocked(tool="nftables", held="203.0.113.7", kept_out="elements = { 203.0.113.7 }"), "yes")

    def test_a_firewall_without_ufw_counts(self):
        self.assertIn("firewall on: yes", self.look(ufw="", iptables="-P INPUT DROP"))
        self.assertIn("firewall on: yes", self.look(ufw="", nft="type filter hook input priority filter; policy drop;"))

    def test_our_own_service_open_to_the_world_is_named(self):
        said = self.look(doors=GOOD + ["0.0.0.0:5432"])
        self.assertIn("needs a look: database (5432) open to everybody: yes", said)

    def test_a_strange_door_is_only_counted(self):
        said = self.look(doors=GOOD + ["203.0.113.9:4711", "[2001:db8::1]:4712"])
        self.assertIn("other doors open to everybody: 2", said)
        for word in ("4711", "4712", "203.0.113", "2001:db8"):
            self.assertNotIn(word, said)

    def test_doors_that_can_not_be_read_are_said(self):
        self.assertIn("the open doors could not be read", self.look(doors=[]))


if __name__ == "__main__":
    unittest.main()
