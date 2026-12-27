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

# The block on password guessers (guess-block-on of pulsar_deploy_run.sh) on a made-up server as ours is: the same release
# of fail2ban with the same settings files, a real login that takes a password, and visitors from outside, each with an
# address of their own (agent queue item 1145). One such server has the tool "nft", one doesn't.
# Needs Docker, so it runs only by hand: ROKCT_GUESS_SERVER=1 python3 test_guess_block.py. ubuntu:25.04 is what ours
# runs on; ROKCT_GUESS_SYSTEM tries another one (ubuntu:26.04 needs a computer with cgroups v2).
import hashlib
import importlib.util
import os
import subprocess
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
SYSTEM = os.environ.get("ROKCT_GUESS_SYSTEM", "ubuntu:25.04")
spec = importlib.util.spec_from_file_location("firewall_drill", HERE / "test_server_firewall.py")
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)
JAIL = "/etc/fail2ban/jail.d/rokct-login.conf"
# our jail as every server has it that was set up before 27 Dec 2026: the tool is left to fail2ban
BEFORE = """# Written by pulsar-deploy-run guess-block-on, taken away by guess-block-off.
[sshd]
enabled = true
backend = systemd
port = 22
maxretry = 6
findtime = 10m
bantime = 1h
bantime.increment = true
bantime.maxtime = 1w
ignoreip = 127.0.0.1/8 ::1
[exim4-auth]
enabled = false
"""
BUILD = f"""FROM {SYSTEM} AS server
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends systemd systemd-sysv dbus openssh-server openssh-client \\
  sshpass sudo iptables iproute2 python3 python3-systemd python3-setuptools procps fail2ban >/dev/null
RUN echo root:right-one | chpasswd && systemctl disable fail2ban && mkdir -p /etc/rokct
RUN printf 'PermitRootLogin yes\\nPasswordAuthentication yes\\n' >/etc/ssh/sshd_config.d/00.conf
# newer logins make a guesser wait some seconds by themselves; off here, so that only our block is tried
RUN mkdir -p /run/sshd && ssh-keygen -A >/dev/null && if sshd -T | grep -q ^persourcepenalties; then echo 'PerSourcePenalties no' >>/etc/ssh/sshd_config.d/00.conf; fi
CMD ["/sbin/init"]
FROM server AS server-nft
RUN apt-get install -y -qq --no-install-recommends nftables >/dev/null
"""


def sh(*args, check=True, given=None, timeout=100):
    out = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=given)
    if check and out.returncode:
        raise AssertionError(f"{args}: {out.stdout}{out.stderr}")
    return out


class Server:
    def __init__(self, test, number, nft):
        self.name, self.net = f"guess{uuid.uuid4().hex[:8]}", f"10.214.{number}"
        sh("docker", "network", "create", "--subnet", f"{self.net}.0/24", self.name)
        test.addCleanup(sh, "docker", "network", "rm", self.name, check=False)
        test.addCleanup(sh, "docker", "rm", "-f", self.name, self.name + "-out", check=False)
        image = "rokct-guess-server" + ("-nft" if nft else "")
        sh("docker", "run", "-d", "--name", self.name, "--network", self.name, "--ip", f"{self.net}.2", "--privileged", "--cgroupns", "private",
           "--tmpfs", "/run", "--tmpfs", "/tmp", image)
        # the outside: four visitors, each with an address of their own
        sh("docker", "run", "-d", "--name", self.name + "-out", "--network", self.name, "--ip", f"{self.net}.3", "--cap-add", "NET_ADMIN",
           "--entrypoint", "sleep", "rokct-guess-server", "3600")
        for n in (4, 5, 6):
            self.outside(f"ip addr add {self.net}.{n}/24 dev eth0")
        self.up()

    def up(self):
        for _ in range(100):
            if self("systemctl is-active ssh || systemctl is-active ssh.socket", check=False).returncode == 0:
                return
            time.sleep(0.3)
        raise AssertionError("the made-up server does not start")

    def __call__(self, command, check=True, given=None):
        return sh("docker", "exec", "-i", self.name, "bash", "-c", command, check=check, given=given)

    def outside(self, command, check=True):
        return sh("docker", "exec", self.name + "-out", "bash", "-c", command, check=check)

    def install(self):
        """The wrapper as the deploy brings it: over the bootstrap."""
        self("mkdir -p /tmp/new")
        for f in ("pulsar_deploy_bootstrap.sh", "pulsar_deploy_run.sh", "deploy_master_control_plane.sh"):
            self(f"cat >/tmp/new/{f}", given=(SCRIPTS / f).read_text(encoding="utf-8"))
        self.outside("[ -f /root/key ] || ssh-keygen -q -t ed25519 -N '' -f /root/key; [ -f /root/wrong ] || ssh-keygen -q -t ed25519 -N '' -f /root/wrong")
        self("cat >/tmp/new/pulsar_deploy.pub", given=self.outside("cat /root/key.pub").stdout)
        self("bash /tmp/new/pulsar_deploy_bootstrap.sh /tmp/new")

    def old(self):
        """As ours was set up on 23 December, with the mail jail that lies there too."""
        self("cat >/etc/fail2ban/jail.d/exim4.conf", given=drill.LEFTOVER)
        self("cat >/etc/fail2ban/filter.d/exim4.conf", given=drill.LEFTOVER_FILTER)
        self(f"cat >{JAIL}", given=BEFORE)
        self("echo 'guess-block on' >/etc/rokct/server-doors; systemctl enable --quiet fail2ban; systemctl restart fail2ban")
        for _ in range(30):
            if self("fail2ban-client status sshd", check=False).returncode == 0:
                return
            time.sleep(0.3)
        raise AssertionError("fail2ban does not start")

    def login(self, visitor, how, times=1):
        opts = (f"-b {self.net}.{visitor} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=4 -o LogLevel=ERROR "
                "-o NumberOfPasswordPrompts=1 -o IdentitiesOnly=yes")
        if how in ("key", "wrong-key"):
            file = "/root/key" if how == "key" else "/root/wrong"
            command = f"timeout 15 ssh {opts} -o BatchMode=yes -i {file} pulsar@{self.net}.2 sudo -n /usr/local/sbin/pulsar-deploy-run doors-state"
        else:
            command = f"timeout 15 sshpass -p '{how}' ssh {opts} -o PubkeyAuthentication=no root@{self.net}.2 echo guess-block"
        with ThreadPoolExecutor(4) as pool:
            return ["guess-block" in x.stdout for x in pool.map(lambda _: self.outside(command, check=False), range(times))]

    def gets_in(self, visitor, how="right-one"):
        return self.login(visitor, how)[0]

    def guess(self, visitor):
        """Eight wrong passwords; waits until fail2ban says that this visitor is held up."""
        self.login(visitor, "wrong", 8)
        for _ in range(40):
            if f"{self.net}.{visitor}" in self.listed():
                return
            time.sleep(0.25)
        raise AssertionError("fail2ban did not notice the guesser")

    def listed(self):
        return self("fail2ban-client get sshd banip 2>/dev/null", check=False).stdout.split()

    def ask(self, action, check=True):
        return self(f"pulsar-deploy-run {action}", check=check)

    def says(self):
        look = self.ask("server-check").stdout
        return next(x.split(": ", 1)[1] for x in look.splitlines() if x.startswith("password guessers at the server's own login are blocked: "))

    def deploy_step(self):
        """server_doors.sh, the last step of every deploy, against this server; the firewall has its own drill."""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ssh").write_text(f'SSH_HOST=made.up\nRUN() {{ case "$1" in firewall*) ;; '
                                      f'*) docker exec {self.name} pulsar-deploy-run "$@" | sed "s/^firewall .*/firewall on yes/"; return ${{PIPESTATUS[0]}} ;; esac; }}\n')
            out = subprocess.run(["bash", str(SCRIPTS / "server_doors.sh")], capture_output=True, text=True, env=dict(os.environ, VPS_SSH=f"{d}/ssh"))
        assert out.returncode == 0, out.stderr
        return out.stdout


@unittest.skipUnless(os.environ.get("ROKCT_GUESS_SERVER") == "1", "needs Docker (ROKCT_GUESS_SERVER=1)")
class GuessBlock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for target, name in (("server", "rokct-guess-server"), ("server-nft", "rokct-guess-server-nft")):
            sh("docker", "build", "-q", "--network", "host", "--target", target, "-t", name, "-", given=BUILD, timeout=600)

    def test_a_server_like_ours_without_nft(self):
        s = Server(self, 1, nft=False)
        s.install()
        s.old()
        if SYSTEM == "ubuntu:25.04":
            self.assertEqual(s("sha256sum /etc/fail2ban/jail.d/defaults-debian.conf").stdout[:12], "aa56cae06ad4")  # as on ours, 23 Dec 2026
        self.assertEqual(hashlib.sha256(BEFORE.encode()).hexdigest()[:12], "690dda086701")  # the same
        s.guess(3)
        self.assertTrue(s.gets_in(3), "the fault this is about: listed, and let in all the same")
        # the look at the server says so now
        self.assertEqual(s.says(), "no, they are only counted: the tool of its blocks is not on this server")
        self.assertIn("made with: nftables", s.ask("guess-block-look").stdout)

        # the deploy mends it, and shuts nobody out who only stood on the list
        said = s.deploy_step()
        self.assertIn("are blocked: yes", said)
        self.assertNotIn("::warning", said)
        self.assertEqual((s.listed(), s.says()), ([], "yes"))
        self.assertTrue(s.gets_in(3))
        # from now on a guesser is held up, also with the right password, and nobody else is
        s.guess(3)
        self.assertFalse(s.gets_in(3))
        self.assertFalse(s.gets_in(3, "key"))
        self.assertTrue(s.gets_in(4))
        self.assertTrue(s.gets_in(5, "key"))
        self.assertEqual(s.says(), "yes")

        # the next deploy restarts nothing and lets nobody out
        pid = s("systemctl show -p MainPID --value fail2ban").stdout
        self.assertNotIn("::warning", s.deploy_step())
        self.assertEqual(s("systemctl show -p MainPID --value fail2ban").stdout, pid)
        self.assertFalse(s.gets_in(3))
        # nor does a restart of the server
        sh("docker", "restart", "-t", "10", s.name)
        s.up()
        for _ in range(60):
            if s.listed():
                break
            time.sleep(0.25)
        time.sleep(1)
        self.assertFalse(s.gets_in(3))
        self.assertTrue(s.gets_in(4))
        # somebody took the rules away behind fail2ban's back: the look says so and the next deploy mends it
        s("iptables -D INPUT -p tcp -m multiport --dports 22 -j f2b-sshd && iptables -F f2b-sshd && iptables -X f2b-sshd")
        self.assertEqual(s.says(), "no, they are only counted: nobody on its list is kept out")
        self.assertIn("are blocked: yes", s.deploy_step())
        self.assertTrue(s.gets_in(4))

    def test_nobody_of_ours_is_locked_out(self):
        s = Server(self, 2, nft=False)
        s.install()
        s.ask("guess-block-on")
        # our deploys come with a key: neither many of them nor many with a key that isn't right are ever counted
        self.assertEqual(s.login(5, "key", 20), [True] * 20)
        self.assertEqual(s.login(6, "wrong-key", 20), [False] * 20)
        # nor somebody who mistypes and then gets it right
        self.assertEqual(s.login(4, "wrong", 4), [False] * 4)
        self.assertTrue(s.gets_in(4))
        time.sleep(2)
        self.assertEqual(s.listed(), [])
        self.assertTrue(s.gets_in(6, "key"))
        # a login that is open while the block is switched on stays open
        s(f"printf '%s\\n' '{BEFORE}' >{JAIL} && systemctl restart fail2ban")
        with ThreadPoolExecutor(1) as pool:
            work = pool.submit(s.outside, f"sshpass -p right-one ssh -b {s.net}.4 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
                                          f"-o LogLevel=ERROR root@{s.net}.2 'pulsar-deploy-run guess-block-on; sleep 2; echo still here'")
            self.assertIn("still here", work.result().stdout)
        # Ray gets his password wrong too often: our workflow, from another address and with the key, lets him in at once
        s.guess(4)
        self.assertFalse(s.gets_in(4))
        s.outside(f"ssh -b {s.net}.5 -i /root/key -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
                  f"pulsar@{s.net}.2 sudo -n /usr/local/sbin/pulsar-deploy-run guess-block-off")
        self.assertTrue(s.gets_in(4))
        # switched off by hand it stays off
        self.assertIn("::warning", s.deploy_step())
        self.assertTrue(s.gets_in(4))

    def test_where_the_block_held_it_goes_on_holding(self):
        s = Server(self, 3, nft=True)
        s.install()
        s.old()
        s.guess(3)
        self.assertFalse(s.gets_in(3))
        self.assertEqual(s.says(), "yes")
        self.assertIn("are blocked: yes", s.deploy_step())
        self.assertIn("made with: iptables-multiport", s.ask("guess-block-look").stdout)
        self.assertEqual(s.listed(), [f"{s.net}.3"])
        self.assertFalse(s.gets_in(3), "whoever was held up stays so")
        self.assertTrue(s.gets_in(4))

    def test_settings_that_do_not_work_change_nothing(self):
        s = Server(self, 4, nft=True)
        s.install()
        s.old()
        s("printf '[broken]\\nenabled = true\\nfilter = not-there\\n' >/etc/fail2ban/jail.d/zz.conf")
        out = s.ask("guess-block-on", check=False)
        self.assertEqual(out.returncode, 2, out.stdout)
        self.assertIn("it is as it was before", out.stderr)
        self.assertEqual(s(f"cat {JAIL}").stdout, BEFORE)
        self.assertEqual(s.says(), "yes")
        self.assertIn("::warning", s.deploy_step())  # a warning, never a stopped deploy
        s("rm /etc/fail2ban/jail.d/zz.conf; mv /usr/sbin/ip6tables /usr/sbin/ip6tables.away")
        out = s.ask("guess-block-on", check=False)
        self.assertIn("nothing changed", out.stderr)
        self.assertEqual(s(f"cat {JAIL}").stdout, BEFORE)
        s.guess(3)
        self.assertFalse(s.gets_in(3))
        self.assertTrue(s.gets_in(4))


if __name__ == "__main__":
    unittest.main()
