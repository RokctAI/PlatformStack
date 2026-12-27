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

# A drill for firewall-on, firewall-keep and firewall-off of pulsar_deploy_run.sh on a made-up server: a network of its own
# (never this computer's), real iptables, a real Docker with published ports in it, and a visitor on the outside who tries
# every door. Only systemd is a stand-in, because a container has none: its timers are shortened and its units recorded.
# Needs root and Docker, so it runs only with ROKCT_FIREWALL_DRILL=1 (pulsar-images-check.yml).
import hashlib
import os
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path

WRAPPER = Path(__file__).resolve().parents[1] / "pulsar_deploy_run.sh"
IMAGE = "busybox:1.37"
PATHS = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
SIX = os.path.exists("/proc/sys/net/ipv6")  # some computers have no IPv6 at all
OURS, OTHERS = (22, 80, 443, 25, 587), (5432, 8000, 9999)
LISTEN = """
import socket, sys, threading
def serve(s):
    while True:
        c, _ = s.accept(); c.sendall(b"hello\\n"); c.close()
for spec in sys.argv[1:]:
    fam, port = (socket.AF_INET6, int(spec[1:])) if spec[0] == "6" else (socket.AF_INET, int(spec))
    s = socket.socket(fam); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if fam == socket.AF_INET6: s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    s.bind(("::" if spec[0] == "6" else "0.0.0.0", port)); s.listen(50)
    threading.Thread(target=serve, args=(s,)).start()
"""
STAND_INS = {
    # what the wrapper asks of the server, answered from files the drill writes
    "ss": 'cat "$D/doors"',
    "sshd": '[ -e "$D/no-login-port" ] || echo "port 22"',
    "ufw": 'cat "$D/ufw" 2>/dev/null',
    "ip": 'echo "default via 10.0.0.1 dev eth0"',
    "systemd-run": '''[ ! -e "$D/no-timer" ] || exit 1
while [ $# -gt 0 ] && [[ "$1" == --* ]]; do shift; done
rm -f "$D/undo-stopped"; echo "$*" >"$D/undo"
(setsid bash -c 'sleep "$(cat "$D/undo-after")"; [ -e "$D/undo-stopped" ] || bash "$D/wrapper.sh" firewall-off >"$D/undone" 2>&1' >/dev/null 2>&1 &)''',
    "systemctl": '''echo "$*" >>"$D/systemctl"
[[ "$*" != "stop rokct-firewall-undo.timer" ]] || touch "$D/undo-stopped"''',
}


def run(*args, check=True, timeout=120):
    out = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if check and out.returncode:
        raise AssertionError(f"{args}: {out.stdout}{out.stderr}")
    return out


@unittest.skipUnless(os.environ.get("ROKCT_FIREWALL_DRILL") == "1", "needs root and Docker (ROKCT_FIREWALL_DRILL=1)")
class Drill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.id = "fwdrill" + uuid.uuid4().hex[:6]
        tmp = tempfile.TemporaryDirectory(prefix="fwdrill")
        cls.addClassCleanup(tmp.cleanup)
        cls.d = Path(tmp.name)
        run("docker", "network", "create", *(["--ipv6", "--subnet", "fd00:fa11::/64"] if SIX else []), "--subnet", "10.213.7.0/24", cls.id)
        cls.addClassCleanup(run, "docker", "network", "rm", cls.id, check=False)
        cls.addClassCleanup(run, "docker", "rm", "-f", cls.id + "-server", cls.id + "-visitor", check=False)
        # the server: this computer's own programs, in a network and a folder for its Docker of its own
        run("docker", "run", "-d", "--name", cls.id + "-server", "--network", cls.id, "--ip", "10.213.7.2",
            *(["--ip6", "fd00:fa11::2"] if SIX else []),
            "--privileged", "--pid", "host", "-v", "/:/host", IMAGE, "sleep", "3600")
        run("docker", "run", "-d", "--name", cls.id + "-visitor", "--network", cls.id, IMAGE, "sleep", "3600")
        (cls.d / "bin").mkdir()
        (cls.d / "platform").mkdir()
        for name, body in STAND_INS.items():
            (cls.d / "bin" / name).write_text(f"#!/bin/bash\nD={cls.d}\nexport D\n{body}\n")
            (cls.d / "bin" / name).chmod(0o755)
        text = WRAPPER.read_text(encoding="utf-8")
        for old, new in (("export PATH=", f"export PATH={cls.d}/bin:"), ("FW_UNIT=/etc/systemd/system", f"FW_UNIT={cls.d}"),
                         ("WRAPPER=/usr/local/sbin/pulsar-deploy-run", f"WRAPPER={cls.d}/wrapper.sh"),
                         ("ROOT_DIR=/home/frappe/PlatformStack/platform", f"ROOT_DIR={cls.d}/platform"),
                         ("FW_KEPT=/etc/rokct/", f"FW_KEPT={cls.d}/"), ("CHOICES=/etc/rokct/", f"CHOICES={cls.d}/"),
                         (">/root/rokct-firewall-other-doors", f">{cls.d}/other-doors")):
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        (cls.d / "wrapper.sh").write_text(text, encoding="utf-8")
        (cls.d / "listen.py").write_text(LISTEN)
        # its own Docker, with a website, a mail door and one door that somebody published by mistake
        docker = f"docker -H unix://{cls.d}/docker.sock"
        # and its own containerd: this computer's would start the containers outside the made-up server
        cls.on_server(f"nohup containerd --root {cls.d}/ctd --state {cls.d}/ctd-run --address {cls.d}/ctd.sock >{cls.d}/ctd.log 2>&1 &")
        cls.on_server(f"for i in $(seq 50); do [ -S {cls.d}/ctd.sock ] && exit; sleep 0.2; done; exit 1")
        cls.on_server(f"nohup dockerd --data-root {cls.d}/data --exec-root {cls.d}/exec --containerd {cls.d}/ctd.sock -H unix://{cls.d}/docker.sock "
                      f"--pidfile {cls.d}/docker.pid >{cls.d}/dockerd.log 2>&1 &")
        cls.addClassCleanup(run, "umount", "-R", str(cls.d / "data"), check=False)
        for _ in range(60):
            if cls.on_server(f"{docker} info", check=False).returncode == 0:
                break
            time.sleep(1)
        run("docker", "save", "-o", str(cls.d / "image.tar"), IMAGE)
        cls.on_server(f"{docker} load -i {cls.d}/image.tar")
        cls.on_server(f"{docker} network create inside")
        say = "while true; do echo hello | nc -l -p 8080; done"
        cls.on_server(f"{docker} run -d --name web --network inside -p 80:8080 -p 443:8081 -p 9999:8080 {IMAGE} sh -c "
                      f"'(while true; do echo hello | nc -l -p 8081; done) & {say}'")
        cls.on_server(f"{docker} run -d --name mail --network inside -p 25:8080 -p 587:8080 {IMAGE} sh -c '{say}'")
        # what runs on the server itself: its login, and a database that should never have been open
        cls.on_server(f"nohup python3 {cls.d}/listen.py 22 5432 8000 {"622 65432" if SIX else ""} >/dev/null 2>&1 &")
        cls.docker = docker

    @classmethod
    def on_server(cls, command, check=True):
        return run("docker", "exec", cls.id + "-server", "chroot", "/host", "/usr/bin/env", "-i", f"PATH={PATHS}", "HOME=/root",
                   "/bin/bash", "-c", command, check=check)

    def ask(self, *action, check=True):
        return self.on_server(f"bash {self.d}/wrapper.sh {' '.join(action)}", check=check)

    def answers(self, port, host="10.213.7.2"):
        """True when a visitor on the outside gets an answer at this door."""
        return "hello" in run("docker", "exec", self.id + "-visitor", "timeout", "3", "nc", host, str(port), check=False).stdout

    def rules(self):
        return self.on_server("iptables-save; ip6tables-save").stdout

    def doors(self, *ports):
        (self.d / "doors").write_text("".join(f"LISTEN 0 4096 0.0.0.0:{p} 0.0.0.0:*\n" for p in ports))

    def services(self, *ports):
        """What this server's own docker-compose.yml publishes."""
        (self.d / "platform" / "docker-compose.yml").write_text(
            "services:\n  ours:\n    image: x\n    ports:\n" + "".join(f'      - "{p}"\n' for p in ports))

    def state(self):
        return self.ask("doors-state").stdout.splitlines()[0]

    def setUp(self):
        self.services("80:80", "443:443", "25:25", "587:587", "127.0.0.1:9999:9999")
        for f in ("firewall-doors", "server-doors", "no-login-port", "no-timer", "ufw", "undone", "undo", "undo-stopped", "systemctl", "other-doors"):
            (self.d / f).unlink(missing_ok=True)
        self.doors(*OURS)
        (self.d / "undo-after").write_text("300")
        self.addCleanup(self.ask, "firewall-off")

    def count(self, text):
        """The rules without their counters and dates."""
        import re
        return [re.sub(r"\[\d+:\d+\]", "", x) for x in text.splitlines() if not x.startswith("#")]

    def test_only_our_doors_answer_and_off_is_the_whole_way_back(self):
        before = self.count(self.rules())
        for port in OURS + OTHERS:
            self.assertTrue(self.answers(port), port)
        self.assertIn("firewall on: yes, for 5 minutes", self.ask("firewall-on").stdout)
        for port in OURS:
            self.assertTrue(self.answers(port), f"{port} is ours and must stay open")
        for port in OTHERS:
            self.assertFalse(self.answers(port), f"{port} must be shut, also when Docker publishes it")
        # the other way of writing addresses (IPv6) is shut too
        if SIX:
            self.assertTrue(self.answers(22, "fd00:fa11::2"))
            self.assertFalse(self.answers(5432, "fd00:fa11::2"))
        self.ask("firewall-off")
        self.assertTrue(self.answers(5432))
        self.assertEqual([x for x in self.count(self.rules()) if x not in before], [])

    def test_the_server_and_its_containers_still_reach_what_they_need(self):
        self.ask("firewall-on")
        outside = "10.213.7.3"
        run("docker", "exec", "-d", self.id + "-visitor", "sh", "-c", "while true; do echo hello | nc -l -p 7000; done")
        got = run("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", self.id + "-visitor").stdout.strip()
        self.assertEqual(got, outside)
        ask = f"timeout 5 nc {{}} {{}} </dev/null"
        self.assertIn("hello", self.on_server(f"timeout 5 python3 -c \"import socket;print(socket.create_connection(('{outside}',7000),4).recv(9))\"").stdout)
        inside = lambda host, port: self.on_server(f"{self.docker} exec web {ask.format(host, port)}", check=False).stdout  # noqa: E731
        self.assertIn("hello", inside(outside, 7000))  # a container to the internet: mail out, the phone service, PayFast
        self.assertIn("hello", inside("mail", 8080))  # one container to another
        self.assertIn("hello", inside("10.213.7.2", 443))  # a container to our own public address
        run("docker", "exec", self.id + "-visitor", "ping", "-c", "1", "-W", "3", "10.213.7.2")

    def test_the_safety_catch_lets_us_back_in_by_itself(self):
        (self.d / "undo-after").write_text("4")
        self.ask("firewall-on")
        self.assertIn("wrapper.sh firewall-off", (self.d / "undo").read_text())
        self.assertFalse(self.answers(5432))
        time.sleep(6)
        self.assertTrue(self.answers(5432))
        self.assertIn("firewall on: no", (self.d / "undone").read_text())

    def test_kept_it_stays_and_comes_back_after_a_restart(self):
        (self.d / "undo-after").write_text("4")
        self.ask("firewall-on")
        self.assertIn("firewall kept: yes", self.ask("firewall-keep").stdout)
        time.sleep(6)
        self.assertFalse(self.answers(5432))
        self.assertIn("firewall-start", (self.d / "rokct-firewall.service").read_text())
        self.assertIn("enable --quiet rokct-firewall.service", (self.d / "systemctl").read_text())
        rules = self.count(self.rules())
        self.ask("firewall-start")  # as at a restart, with the rules already there
        self.assertEqual(sorted(self.count(self.rules())), sorted(rules))
        self.ask("firewall-off")
        self.assertFalse((self.d / "rokct-firewall.service").exists())

    def test_docker_starts_again_and_a_block_on_somebody_still_holds(self):
        self.on_server("iptables -N f2b-sshd; iptables -A f2b-sshd -s 10.213.7.3 -j REJECT; iptables -I INPUT -p tcp --dport 22 -j f2b-sshd")
        self.addCleanup(self.on_server, "iptables -D INPUT -p tcp --dport 22 -j f2b-sshd; iptables -F f2b-sshd; iptables -X f2b-sshd")
        self.ask("firewall-on")
        self.assertFalse(self.answers(22))
        self.assertTrue(self.answers(80))
        # a container that comes later, on a network that comes later
        self.on_server(f"{self.docker} network create later && {self.docker} run -d --name late --network later -p 7777:8080 {IMAGE} "
                       "sh -c 'while true; do echo hello | nc -l -p 8080; done'")
        self.addCleanup(self.on_server, f"{self.docker} rm -f late; {self.docker} network rm later")
        time.sleep(1)
        self.assertFalse(self.answers(7777))

    def test_another_server_gets_its_own_doors(self):
        self.services("80:80", "443:443")
        self.doors(22, 80, 443)
        self.assertEqual(self.state(), "firewall new no")
        self.assertIn("besides the server's own login: 443/tcp 80/tcp", self.ask("firewall-on").stdout.replace("80/tcp 443/tcp", "443/tcp 80/tcp"))
        self.assertEqual([self.answers(p) for p in (22, 80, 443, 25, 587, 9999)], [True, True, True, False, False, False])
        self.ask("firewall-keep")
        self.assertEqual(self.state(), "firewall on yes")
        # a deploy brings a service with a door of its own, a later one takes it away
        self.services("80:80", "443:443", "587:587", "5060:5060/udp")
        self.assertIn("doors changed with the services", self.ask("firewall-refresh").stdout)
        self.assertEqual([self.answers(p) for p in (22, 80, 587, 25)], [True, True, True, False])
        self.assertIn("-p udp -m udp --dport 5060 -j RETURN", self.rules())
        rules = self.count(self.rules())
        self.assertNotIn("changed", self.ask("firewall-refresh").stdout)
        self.assertEqual(self.count(self.rules()), rules)
        # what can't be read changes nothing
        (self.d / "platform" / "docker-compose.yml").write_text("services: [")
        self.assertEqual(self.ask("firewall-refresh", check=False).returncode, 2)
        self.assertEqual(self.count(self.rules()), rules)
        self.ask("firewall-start")  # a restart of the server goes by the doors it had
        self.assertEqual([self.answers(p) for p in (22, 80, 587, 25)], [True, True, True, False])
        self.ask("firewall-off")
        self.assertEqual(self.state(), "firewall off no")
        self.assertEqual(self.ask("firewall-on", check=False).returncode, 2)  # no list of doors, no firewall

    def test_it_refuses_and_changes_nothing(self):
        before = self.count(self.rules())
        self.doors(*OURS, 3306)
        out = self.ask("firewall-on", check=False)
        self.assertEqual(out.returncode, 2)
        self.assertIn("other doors this closes: 1", out.stdout)
        self.assertNotIn("3306", out.stdout + out.stderr)  # the log is public
        self.assertEqual((self.d / "other-doors").read_text(), "3306\n")
        self.assertEqual((self.d / "other-doors").stat().st_mode & 0o077, 0)
        self.doors(*OURS)
        for name, text in (("no-login-port", ""), ("no-timer", ""), ("ufw", "Status: active\n")):
            (self.d / name).write_text(text)
            self.assertEqual(self.ask("firewall-on", check=False).returncode, 2, name)
            (self.d / name).unlink()
        self.assertEqual(self.ask("firewall-keep", check=False).returncode, 2)
        self.assertEqual(self.count(self.rules()), before)
        self.doors(*OURS, 3306)
        self.ask("firewall-on", "close-others")


class SwitchedOnFromHere(unittest.TestCase):
    """server_firewall_on.sh with a stand-in for the login: what it asks the server, and when it takes the firewall back."""

    def on(self, before="80 443 587", after="80 443 587", refuses="", check="firewall on: yes", args=()):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ssh").write_text(f'''SSH_HOST=made.up
answers() {{ [[ " $(cat {d}/open) " == *" $1 "* ]]; }}
RUN() {{ echo "$*" >>{d}/asked
  [[ " {refuses} " != *" $1 "* ]] || return 255
  case "$1" in firewall-on) echo "{after}" >{d}/open ;; server-check) echo "{check}" ;; esac; }}
''')
            Path(d, "open").write_text(before)
            out = subprocess.run(["bash", str(WRAPPER.with_name("server_firewall_on.sh")), *args], capture_output=True, text=True,
                                 env=dict(os.environ, VPS_SSH=f"{d}/ssh"))
            asked = Path(d, "asked")
            return out.returncode, asked.read_text().splitlines() if asked.exists() else []

    def test_kept_only_when_everything_still_answers(self):
        self.assertEqual(self.on(), (0, ["firewall-on", "server-check", "hub-check", "firewall-keep"]))
        self.assertEqual(self.on(args=("close-others",))[1][0], "firewall-on close-others")
        for wrong in (dict(after="80 443"), dict(check="firewall on: no"), dict(refuses="server-check"), dict(refuses="hub-check"),
                      dict(refuses="firewall-keep")):
            code, asked = self.on(**wrong)
            self.assertEqual((code, asked[-1]), (1, "firewall-off"), wrong)
        self.assertNotIn("firewall-keep", self.on(after="80 443")[1])

    def test_a_refusal_or_a_silent_server_starts_nothing(self):
        self.assertEqual(self.on(refuses="firewall-on"), (255, ["firewall-on"]))
        self.assertEqual(self.on(before=""), (1, []))


class LastStepOfADeploy(unittest.TestCase):
    """server_doors.sh with a stand-in for the login: a new server gets both, a choice made by hand stands, and no deploy stops."""

    def step(self, firewall, guess, refuses=""):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ssh").write_text(f'''SSH_HOST=made.up
answers() {{ [ "$1" = 443 ]; }}
RUN() {{ echo "$*" >>{d}/asked
  [[ " {refuses} " != *" $1 "* ]] || return 2
  case "$1" in doors-state) printf 'firewall {firewall}\\nguess-block {guess}\\n' ;; server-check) echo "firewall on: yes" ;; esac; }}
''')
            out = subprocess.run(["bash", str(WRAPPER.with_name("server_doors.sh"))], capture_output=True, text=True,
                                 env=dict(os.environ, VPS_SSH=f"{d}/ssh"))
            self.assertEqual(out.returncode, 0, out.stderr)
            return Path(d, "asked").read_text().splitlines()[1:], out.stdout.count("::warning")

    def test_a_new_server_gets_both(self):
        self.assertEqual(self.step("new no", "new no"),
                         (["firewall-on", "server-check", "hub-check", "firewall-keep", "guess-block-on"], 0))

    def test_later_deploys_look_and_say_so(self):
        # the block on guessers is gone over at every deploy; where all is well that changes nothing (test_guess_block.py)
        self.assertEqual(self.step("on yes", "on yes"), (["firewall-refresh", "guess-block-on"], 0))
        self.assertEqual(self.step("on no", "on no"), (["guess-block-on"], 1))
        self.assertEqual(self.step("off no", "off no"), ([], 2))  # switched off by hand: named, never switched on again

    def test_a_fault_is_a_warning(self):
        self.assertEqual(self.step("on yes", "on yes", refuses="doors-state"), ([], 1))
        self.assertEqual(self.step("on yes", "on no", refuses="guess-block-on"), (["firewall-refresh", "guess-block-on"], 1))
        asked, warned = self.step("new no", "new no", refuses="firewall-on guess-block-on")
        self.assertEqual((asked, warned), (["firewall-on", "guess-block-on"], 2))


LEFTOVER = """[exim4-auth]
enabled = true
port = smtp,587
filter = exim4
logpath = /var/log/exim4/mainlog
maxretry = 5
bantime = -1
findtime = 3600
"""
LEFTOVER_FILTER = """[Definition]
failregex = authenticator failed for .*\\[<HOST>\\]
ignoreregex =
"""


@unittest.skipUnless(os.environ.get("ROKCT_GUESS_DRILL") == "1", "changes this computer's own login: only on a throwaway one")
class Guesser(unittest.TestCase):
    """The real login and the real fail2ban of a throwaway computer: whoever guesses is held up alone."""

    def ask(self, action):
        return run("bash", str(WRAPPER), action, timeout=300).stdout

    def greeted(self, address):
        code = f"import socket;s=socket.create_connection(('10.213.8.1',22),4,('{address}',0));print(s.recv(20))"
        return "SSH-" in run("ip", "netns", "exec", "guesser", "python3", "-c", code, check=False).stdout

    def test_a_guesser_is_held_up_alone(self):
        # newer logins make a guesser wait some seconds by themselves; off here, so that only our block is tried
        own = "PerSourcePenalties no\n" if "persourcepenalties" in run("sshd", "-T", check=False).stdout else ""
        Path("/etc/ssh/sshd_config.d/00-drill.conf").write_text(own + "PasswordAuthentication yes\nKbdInteractiveAuthentication no\n")
        run("systemctl", "restart", "ssh")
        for c in ("ip netns add guesser", "ip link add drill0 type veth peer name drill1 netns guesser", "ip addr add 10.213.8.1/24 dev drill0",
                  "ip link set drill0 up", "ip -n guesser addr add 10.213.8.2/24 dev drill1", "ip -n guesser addr add 10.213.8.3/24 dev drill1",
                  "ip -n guesser link set drill1 up"):
            run(*c.split())
        self.addCleanup(run, "ip", "netns", "del", "guesser", check=False)
        self.assertIn("are blocked: yes", self.ask("guess-block-on"))
        self.assertTrue(self.greeted("10.213.8.2"))
        for n in range(7):
            try:
                run("ip", "netns", "exec", "guesser", "sshpass", "-p", f"wrong{n}", "ssh", "-b", "10.213.8.2", "-o", "StrictHostKeyChecking=no",
                    "-o", "UserKnownHostsFile=/dev/null", "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=5", "root@10.213.8.1", "true",
                    check=False, timeout=30)
            except subprocess.TimeoutExpired:  # the block came down in the middle of this guess
                break
        for _ in range(20):
            if not self.greeted("10.213.8.2"):
                break
            time.sleep(1)
        self.assertFalse(self.greeted("10.213.8.2"))
        self.assertIn("10.213.8.2", run("fail2ban-client", "status", "sshd").stdout)
        self.assertTrue(self.greeted("10.213.8.3"))
        self.assertIn("are blocked: no", self.ask("guess-block-off"))
        self.assertTrue(self.greeted("10.213.8.2"))

        # an old mail jail whose log is gone, word for word as it lies on the main server (23 Dec 2026, by its checksum; an
        # early exim4_bootstrap.sh wrote it, cc31316): fail2ban alone won't start
        self.assertEqual(hashlib.sha256(LEFTOVER.encode()).hexdigest()[:12], "c55b4a87aeb8")
        old = Path("/etc/fail2ban/jail.d/exim4.conf")
        for path, text in ((old, LEFTOVER), (Path("/etc/fail2ban/filter.d/exim4.conf"), LEFTOVER_FILTER)):
            self.addCleanup(path.unlink, missing_ok=True)
            path.write_text(text)
        look = self.ask("guess-block-look")
        self.assertIn("jail.d/exim4.conf", look)
        self.assertIn("it takes its settings: no (Have not found any log file for exim4-auth jail)", look)
        without = run("fail2ban-client", "-t", check=False)
        self.assertNotEqual(without.returncode, 0, without.stdout + without.stderr)
        said = self.ask("guess-block-on")
        self.assertIn("left out, its log is gone: exim4-auth", said)
        self.assertIn("are blocked: yes", said)
        self.assertIn("sshd", run("fail2ban-client", "status").stdout)
        self.assertIn("are blocked: no", self.ask("guess-block-off"))
        self.assertNotEqual(run("fail2ban-client", "status", "sshd", check=False).returncode, 0)
        self.assertIn("exim4-auth", old.read_text())


if __name__ == "__main__":
    unittest.main()
