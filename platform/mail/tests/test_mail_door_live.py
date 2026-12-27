#!/usr/bin/env python3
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
"""The real hub-mail image behind the doors that docker-compose.yml gives it: it sees every sender's own address.

    docker build -f platform/mail/Dockerfile -t hub-mail:test platform
    sudo python3 platform/mail/tests/test_mail_door_live.py

Queue item 555. The sender is a made-up computer (a network of its own with test-range addresses, IPv4 and IPv6) that
comes in through the ports of this machine, as one on the internet does. Needs root, Docker, ip and openssl. Nothing
leaves the machine. What the server wrote down is counted, never printed."""
import json
import pathlib
import subprocess
import tempfile
import time
import unittest

import yaml

PLATFORM = pathlib.Path(__file__).resolve().parents[2]
NAME, USER, PASSWORD = "mail.door.test", "hello@juvo.app", "not-a-secret"
FOUR, SIX = ("203.0.113.1", "203.0.113.2"), ("2001:db8:25::1", "2001:db8:25::2")  # this machine, the sender
BOX, IMAGE = "maildoor-t", "hub-mail:test"
LIMIT = 10  # sign-ins an hour from one address, exim4_bootstrap.sh

SIGN_IN = """
import json, smtplib, ssl, sys
where, user, word, times = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
out = []
for i in range(times):
    try:
        with smtplib.SMTP(where, 587, timeout=20) as s:
            s.starttls(context=ssl._create_unverified_context())
            try:
                # smtplib takes 503 for "signed in already"; past the limit Exim answers just that
                out.append("in" if s.login(user, word)[0] == 235 else "limit")
            except smtplib.SMTPException as e:
                out.append("refused")
    except OSError:
        out.append("no door")
print(json.dumps(out))
"""
HELLO = """
import smtplib, sys
with smtplib.SMTP(sys.argv[1], int(sys.argv[2]), timeout=20) as s:
    print(s.sock.getpeername()[0], s.ehlo()[0])
"""


def sh(*cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError("%s\n%s%s" % (" ".join(cmd[:6]), r.stdout, r.stderr))
    return r.stdout.strip()


def sender(code, *args):
    return sh("ip", "netns", "exec", BOX, "python3", "-c", code, *map(str, args))


def log():
    return sh("docker", "exec", BOX, "sh", "-c", "cat /var/log/exim4/mainlog /var/log/exim4/rejectlog 2>/dev/null; true")


def clean():
    sh("docker", "rm", "-f", "-v", BOX, check=False)
    sh("docker", "network", "rm", BOX, check=False)
    sh("ip", "netns", "del", BOX, check=False)
    sh("ip", "link", "del", "maildoor0", check=False)
    sh("rm", "-rf", "/etc/netns/" + BOX)


def setUpModule():
    clean()
    sh("ip", "netns", "add", BOX)
    sh("ip", "link", "add", "maildoor0", "type", "veth", "peer", "name", "maildoor1", "netns", BOX)
    sh("ip", "link", "set", "maildoor0", "up")
    sh("ip", "-n", BOX, "link", "set", "maildoor1", "up")
    sh("ip", "-n", BOX, "link", "set", "lo", "up")
    for net, flags in ((FOUR, ()), (SIX, ("nodad",))):
        bits = "24" if net is FOUR else "64"
        sh("ip", "addr", "add", net[0] + "/" + bits, "dev", "maildoor0", *flags)
        sh("ip", "-n", BOX, "addr", "add", net[1] + "/" + bits, "dev", "maildoor1", *flags)
    hosts = pathlib.Path("/etc/netns", BOX, "hosts")  # the mail server's name has both addresses, as in our DNS
    hosts.parent.mkdir(parents=True)
    hosts.write_text("%s %s\n%s %s\n" % (SIX[0], NAME, FOUR[0], NAME))

    certs = tempfile.mkdtemp()
    live = certs + "/live/" + NAME
    sh("mkdir", "-p", live)
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=" + NAME,
       "-keyout", live + "/privkey.pem", "-out", live + "/fullchain.pem")
    ports = yaml.safe_load((PLATFORM / "docker-compose.yml").read_text())["services"]["hub-mail"]["ports"]
    sh("docker", "network", "create", BOX)
    sh("docker", "run", "-d", "--name", BOX, "--network", BOX, "--network-alias", NAME, *[x for p in ports for x in ("-p", p)],
       "-e", "PRIMARY_HOSTNAME=" + NAME, "-e", "SMTP_AUTH_USER=" + USER, "-e", "SMTP_AUTH_PASS=" + PASSWORD,
       "-v", certs + ":/etc/letsencrypt:ro", IMAGE)
    for _ in range(60):
        try:
            return sender(HELLO, FOUR[0], 587)
        except RuntimeError:
            time.sleep(1)
    raise RuntimeError("hub-mail did not start:\n" + sh("docker", "logs", BOX, check=False))


def tearDownModule():
    clean()


class MailDoor(unittest.TestCase):
    def test_1_a_name_with_both_addresses_still_gets_through(self):
        for port in (25, 587):
            self.assertEqual(sender(HELLO, NAME, port), "%s 250" % FOUR[0])

    def test_2_every_way_in_has_the_limit_on_sign_ins(self):
        for where in (SIX[0], FOUR[0]):
            said = json.loads(sender(SIGN_IN, where, USER, "wrong", LIMIT + 3))
            self.assertNotIn("in", said)
            self.assertEqual(said[-1], "limit" if where == FOUR[0] else "no door")
            # past the limit even the right password is refused
            self.assertNotEqual(json.loads(sender(SIGN_IN, where, USER, PASSWORD, 1)), ["in"], "the limit doesn't hold on one way in")
        self.assertTrue("AUTH rate limit exceeded" in log(), "nobody was stopped by the limit")

    def test_3_the_log_names_the_senders_own_address(self):
        gateway = sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}", BOX)
        said = log()
        self.assertTrue("[%s]" % FOUR[1] in said, "the sender's own address isn't in the log")
        self.assertEqual(said.count("[%s]" % gateway), 0, "somebody came in without an address of their own")

    def test_4_our_own_containers_sign_in_as_often_as_they_like(self):
        said = json.loads(sh("docker", "run", "--rm", "--network", BOX, "python:3.12-alpine", "python3", "-c", SIGN_IN,
                             NAME, USER, PASSWORD, str(LIMIT + 5)).splitlines()[-1])
        self.assertEqual(said, ["in"] * (LIMIT + 5))


if __name__ == "__main__":
    unittest.main(verbosity=2)
