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
import importlib.util
"""The real hub-mail image against a pretend Gmail and a pretend DNS, on this machine only: nothing leaves it.

    docker build -f platform/mail/Dockerfile -t hub-mail:test platform
    sudo python3 platform/mail/tests/test_hub_mail_live.py [--image hub-mail:test] [--upgrade-from hub-mail:old]

Queue item 542. Needs root (ports 25 and 53 on the test network's own address), Docker and openssl; runs about six
minutes, because it waits for real second and third tries. --upgrade-from first sets the volumes up with an older
image, as on the live server, where /etc/exim4 is a volume."""
import argparse
import base64
import hashlib
import json
import re
import smtplib
import socketserver
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

NET, HOST, MAIL = "203.0.113.0/24", "203.0.113.1", "203.0.113.10"  # a test range: Exim ignores hosts on private ones
NAME, USER, PASSWORD, OWNER = "mail.juvo.app", "hello@juvo.app", "not-a-secret", "owner@gmail.com"
ARGS = argparse.Namespace(image="hub-mail:test", upgrade_from="")
OFF = ("421-4.7.28 Gmail has detected an unusual rate of unsolicited mail originating\r\n"
       "421-4.7.28 from your IP address [203.0.113.10 19]. To protect our users from\r\n"
       "421 4.7.28 spam, mail has been temporarily rate limited. x-20 - gsmtp")
GOT, TRIES, DKIM_KEY = [], [], {}


def sh(*cmd, check=True, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if check and r.returncode:
        raise RuntimeError("%s\n%s%s" % (" ".join(cmd), r.stdout, r.stderr))
    return r.stdout.strip()


# -- pretend DNS: Gmail's mail server is this machine; one good sender with SPF, one with DKIM, one with neither ------
def answer(name, kind):
    a = lambda ip: bytes(int(x) for x in ip.split("."))  # noqa: E731
    label = lambda n: b"".join(bytes([len(p)]) + p.encode() for p in n.split(".")) + b"\0"  # noqa: E731
    text = lambda t: b"".join(bytes([len(t[i:i + 250])]) + t[i:i + 250].encode() for i in range(0, len(t), 250))  # noqa: E731
    if kind == 15 and name == "gmail.com":
        return struct.pack("!H", 5) + label("mx.gmail.test")
    if kind == 1:
        return {"mx.gmail.test": a(HOST), "spf-ok.test": a(HOST), "dkim-ok.test": a(HOST), "nothing.test": a(HOST),
                NAME: a(MAIL)}.get(name)
    if kind == 16:
        t = {"spf-ok.test": "v=spf1 ip4:%s -all" % HOST, "juvo.app": "v=spf1 ip4:%s -all" % MAIL,
             "dkim-ok.test": "v=spf1 -all", "s1._domainkey.dkim-ok.test": DKIM_KEY.get("dns", "")}.get(name)
        return text(t) if t else None
    return None


KNOWN = ("gmail.com", "mx.gmail.test", "spf-ok.test", "dkim-ok.test", "nothing.test", "juvo.app", NAME, "s1._domainkey.dkim-ok.test")


class Dns(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        i, labels = 12, []
        while data[i]:
            labels.append(data[i + 1:i + 1 + data[i]].decode("latin1"))
            i += data[i] + 1
        question, kind = data[12:i + 5], struct.unpack("!H", data[i + 1:i + 3])[0]
        name = ".".join(labels).lower()
        rdata = answer(name, kind)
        rcode = 0 if rdata is not None or name in KNOWN else 3
        reply = data[:2] + struct.pack("!HHHHH", 0x8580 | rcode, 1, 1 if rdata is not None else 0, 0, 0) + question
        if rdata is not None:
            reply += b"\xc0\x0c" + struct.pack("!HHIH", kind, 1, 5, len(rdata)) + rdata
        sock.sendto(reply, self.client_address)


# -- pretend Gmail: puts a mail off as often as its subject says ------------------------------------------------------
class Gmail(socketserver.StreamRequestHandler):
    def say(self, text):
        self.wfile.write((text + "\r\n").encode())

    def handle(self):
        self.say("220 mx.gmail.test ESMTP gsmtp")
        sender = to = ""
        while True:
            line = self.rfile.readline().decode("latin1").strip()
            verb = line[:4].upper()
            if not line or verb == "QUIT":
                self.say("221 bye")
                return
            if verb == "EHLO":
                self.say("250-mx.gmail.test\r\n250 8BITMIME")
            elif verb == "MAIL":
                sender = line.split("<", 1)[1].split(">")[0]
                self.say("250 ok")
            elif verb == "RCPT":
                to = line.split("<", 1)[1].split(">")[0]
                self.say("250 ok")
            elif verb == "DATA":
                self.say("354 go")
                body = []
                while True:
                    part = self.rfile.readline().decode("latin1")
                    if part in (".\r\n", ""):
                        break
                    body.append(part)
                mail = "".join(body)
                subject = re.search(r"^Subject: (.*?)\r?$", mail, re.M)
                subject = subject[1] if subject else ""
                TRIES.append((time.time(), subject))
                off = re.search(r"off=(\d+)", subject)
                if off and sum(1 for _, s in TRIES if s == subject) <= int(off[1]):
                    self.say(OFF)
                    return  # as Gmail does: the connection closes after a 421
                GOT.append({"at": time.time(), "subject": subject, "from": sender, "to": to, "mail": mail})
                self.say("250 2.0.0 OK gsmtp")
            else:
                self.say("250 ok")


class Tcp(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True


class Udp(socketserver.ThreadingUDPServer):
    allow_reuse_address = daemon_threads = True


# -- the mail server under test ---------------------------------------------------------------------------------------
def start(image, tmp):
    sh("docker", "run", "-d", "--name", "hubmail-t", "--network", "hubmail-t", "--ip", MAIL, "--dns", HOST,
       "-e", "PRIMARY_HOSTNAME=" + NAME, "-e", "SMTP_AUTH_USER=" + USER, "-e", "SMTP_AUTH_PASS=" + PASSWORD,
       "-e", "FORWARD_TO=" + OWNER, "-v", "hubmail-t-etc:/etc/exim4", "-v", "hubmail-t-spool:/var/spool/exim4",
       "-v", "hubmail-t-log:/var/log/exim4", "-v", tmp + ":/etc/letsencrypt:ro", image)
    for _ in range(90):
        try:
            with smtplib.SMTP(MAIL, 587, timeout=5) as s:
                s.ehlo()
                return
        except OSError:
            time.sleep(1)
    raise RuntimeError("hub-mail did not start:\n" + sh("docker", "logs", "hubmail-t", check=False))


def clean():
    sh("docker", "rm", "-f", "hubmail-t", check=False)
    sh("docker", "volume", "rm", "hubmail-t-etc", "hubmail-t-spool", "hubmail-t-log", check=False)
    sh("docker", "network", "rm", "hubmail-t", check=False)


def own(subject, to="customer@gmail.com"):
    """As the hub sends: signed in on 587 (core pulsar/ignition/services.py)."""
    with smtplib.SMTP(MAIL, 587, timeout=30) as s:
        s.starttls(context=ssl._create_unverified_context())
        s.login(USER, PASSWORD)
        s.sendmail(USER, [to], "From: %s\r\nTo: %s\r\nSubject: %s\r\n\r\nYour code: 123456\r\n" % (USER, to, subject))
    return time.time()


def outside(sender, subject, to="sales@juvo.app", header=None, sign=None):
    """As any server on the internet sends to one of our domains. Returns the refusal, or None when it was taken."""
    mail = "From: %s\r\nTo: %s\r\nSubject: %s\r\n\r\nHello\r\n" % (header or sender, to, subject)
    if sign:
        mail = dkim(sign, mail) + mail
    try:
        with smtplib.SMTP(MAIL, 25, timeout=30, local_hostname="nothing.test") as s:
            s.sendmail(sender, [to], mail)
    except smtplib.SMTPRecipientsRefused as e:
        return list(e.recipients.values())[0]
    except smtplib.SMTPResponseException as e:
        return e.smtp_code, e.smtp_error
    return None


def dkim(domain, mail):
    """A DKIM signature (rsa-sha256, relaxed/simple) made with openssl, so the check of a real one is tried too."""
    head, body = mail.split("\r\n\r\n", 1)
    tags = "v=1; a=rsa-sha256; c=relaxed/simple; d=%s; s=s1; h=from:to:subject; bh=%s; b=" % (
        domain, base64.b64encode(hashlib.sha256(body.encode()).digest()).decode())
    lines = ["%s:%s" % (k.lower(), v.strip()) for k, v in (h.split(":", 1) for h in head.split("\r\n"))]
    signed = "\r\n".join(lines + ["dkim-signature:" + tags]).encode()
    sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", DKIM_KEY["file"]], input=signed, capture_output=True, check=True).stdout
    return "DKIM-Signature: %s%s\r\n" % (tags, base64.b64encode(sig).decode())


def got(subject, within):
    end = time.time() + within
    while time.time() < end:
        for m in GOT:
            if m["subject"] == subject:
                return m
        time.sleep(0.5)
    return None


def tries(subject):
    return [t for t, s in TRIES if s == subject]


def setUpModule():
    clean()
    tmp = tempfile.mkdtemp()
    live = tmp + "/live/" + NAME
    sh("mkdir", "-p", live)
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=" + NAME,
       "-keyout", live + "/privkey.pem", "-out", live + "/fullchain.pem")
    DKIM_KEY["file"] = tmp + "/dkim.pem"
    sh("openssl", "genrsa", "-out", DKIM_KEY["file"], "2048")
    public = sh("openssl", "rsa", "-in", DKIM_KEY["file"], "-pubout")
    DKIM_KEY["dns"] = "v=DKIM1; k=rsa; p=" + "".join(line for line in public.split("\n") if "-----" not in line)
    sh("docker", "network", "create", "--subnet", NET, "--gateway", HOST, "hubmail-t")
    for server in (Udp((HOST, 53), Dns), Tcp((HOST, 25), Gmail)):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    if ARGS.upgrade_from:
        start(ARGS.upgrade_from, tmp)
        sh("docker", "rm", "-f", "hubmail-t")
    start(ARGS.image, tmp)


def tearDownModule():
    if ARGS.show_log:
        print(sh("docker", "exec", "hubmail-t", "cat", "/var/log/exim4/mainlog", check=False))
    clean()


class HubMail(unittest.TestCase):
    def test_1_a_code_goes_at_once_and_signed(self):
        sent = own("code A")
        m = got("code A", 20)
        self.assertIsNotNone(m)
        self.assertLess(m["at"] - sent, 10)
        self.assertEqual(m["from"], USER)
        self.assertIn("d=juvo.app", m["mail"], "our own mail must carry our signature")

    def test_2_a_code_put_off_twice_arrives_within_five_minutes_and_takes_no_forward_along(self):
        self.assertIsNone(outside("news@spf-ok.test", "forward off=99"))
        for _ in range(40):
            if tries("forward off=99"):
                break
            time.sleep(0.5)
        self.assertEqual(len(tries("forward off=99")), 1)
        sent = own("code B off=2")
        own("code C")
        self.assertIsNotNone(got("code C", 20), "a code must not wait because another mail was put off")
        m = got("code B off=2", 300)
        self.assertIsNotNone(m, "tries: %s" % [round(t - sent) for t in tries("code B off=2")])
        print("code put off twice: arrived after %d s, tries at %s s"
              % (m["at"] - sent, [round(t - sent) for t in tries("code B off=2")]), file=sys.stderr)
        self.assertEqual(len(tries("forward off=99")), 1, "mail we pass on is tried again after an hour, not with our codes")

    def test_3_mail_that_proves_its_sender_is_passed_on(self):
        self.assertIsNone(outside("shop@spf-ok.test", "with SPF"))
        m = got("with SPF", 20)
        self.assertEqual(m["to"], OWNER)
        self.assertRegex(m["from"], r"^SRS0=.*@juvo\.app$")  # not sent on in the shop's name
        self.assertNotIn("d=juvo.app", m["mail"])  # and not signed as ours
        self.assertIsNone(outside("someone@dkim-ok.test", "with DKIM", sign="dkim-ok.test"))
        self.assertIsNotNone(got("with DKIM", 20))
        self.assertIsNone(outside("", "a bounce", header="mailer-daemon@nothing.test"))
        self.assertIsNotNone(got("a bounce", 20))

    def test_4_junk_is_refused_with_the_reason(self):
        code, why = outside("junk@nothing.test", "no proof")
        self.assertEqual(code, 550)
        self.assertIn(b"neither SPF nor DKIM", why)
        code, why = outside("junk@dkim-ok.test", "broken proof", sign="nothing.test")
        self.assertEqual(code, 550)
        code, why = outside("hello@juvo.app", "in our name")
        self.assertEqual(code, 550)
        self.assertIn(b"after signing in", why)
        time.sleep(3)
        self.assertFalse([s for _, s in TRIES if s in ("no proof", "broken proof", "in our name")])

    def test_5_the_log_can_be_counted(self):
        log = sh("docker", "exec", "hubmail-t", "cat", "/var/log/exim4/mainlog")
        self.assertNotIn("retry time not reached", log)
        self.assertNotIn("unable to open file", log)
        here = __file__.rsplit("/", 3)[0]
        out = sh("python3", here + "/scripts/mail_diag.py", input=log)
        print(out, file=sys.stderr)
        self.assertIn("our own mail to Gmail: 3 mails, 3 delivered, 1 put off at least once, 2 tries put off, 0 refused, 0 waiting", out)
        self.assertIn("our own mail, Gmail's reason: our server's address, 2 times", out)
        self.assertNotIn("@", out)

    def test_6_a_second_start_changes_nothing(self):
        before = sh("docker", "exec", "hubmail-t", "exim", "-bP", "router", "dnslookup")
        self.assertIn("remote_smtp_forward", before)
        sh("docker", "exec", "hubmail-t", "rm", "-f", "/var/spool/exim4/exim-daemon.pid", check=False)
        sh("docker", "restart", "hubmail-t")
        time.sleep(8)
        self.assertEqual(sh("docker", "exec", "hubmail-t", "exim", "-bP", "router", "dnslookup"), before)
        own("code D")
        self.assertIsNotNone(got("code D", 20))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--image", default=ARGS.image)
    p.add_argument("--upgrade-from", default="")
    p.add_argument("--show-log", action="store_true")
    ARGS, rest = p.parse_known_args()
    print(json.dumps(vars(ARGS)), file=sys.stderr)
    unittest.main(argv=sys.argv[:1] + rest, verbosity=2, failfast=False)
