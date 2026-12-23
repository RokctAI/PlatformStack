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
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("sites", Path(__file__).resolve().parent.parent / "sites.py")
sites = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sites)

GOOD = {"name": "polaris", "repo": "https://github.com/RokctAI/polaris-web", "ref": "abc123",
        "domains": ["polaris.example.co.za", "www.polaris.example.co.za"], "memory": "512m"}


def load(entries):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.json"
        p.write_text(json.dumps({"sites": entries}))
        return sites.load(p)


class SitesTest(unittest.TestCase):
    def test_render(self):
        s = load([GOOD])
        c = sites.render_compose(s)
        self.assertIn("site-polaris:", c)
        self.assertIn('image: "ghcr.io/rokctai/site-polaris:latest"', c)
        self.assertNotIn("build:", c)
        self.assertIn("memory: 512m", c)
        r = sites.render_routes(s)
        self.assertIn("polaris.example.co.za http://site-polaris:3000", r)
        self.assertIn("www.polaris.example.co.za http://site-polaris:3000", r)

    def test_a_site_knows_the_inside_way_to_the_hub(self):
        """Signing in goes there with the visitor's address. The name, the port and the domains are those of the hub."""
        c = sites.render_compose(load([GOOD]))
        self.assertIn("- ROKCT_INNER_ORIGIN=http://hub-app:8000\n", c)
        self.assertIn("- ROKCT_INNER_HOSTS=${SITE_NAME:-platform.usesticks.com},"
                      "${BUSINESS_BASE_DOMAIN:+.}${BUSINESS_BASE_DOMAIN:-}\n", c)
        hub = (sites.HERE / "docker-compose.yml").read_text()
        app = hub.split("\n  app:\n")[1].split("\n  ocr:\n")[0]
        self.assertIn("rokct_tenants:\n        aliases: [hub-app]", app)
        self.assertIn("HUB_UPSTREAM: http://app:8000", hub)
        self.assertNotRegex(app, r"(?m)^    ports:")  # nobody outside can reach it, so nobody can write an address there

    def test_static(self):
        s = load([GOOD, {**GOOD, "name": "river", "static": True, "domains": ["river.example.co.za"]}])
        c = sites.render_compose(s)
        self.assertIn("site-polaris:", c)
        self.assertNotIn("site-river", c)
        self.assertIn("river.example.co.za static:river", sites.render_routes(s))
        with self.assertRaises(SystemExit):
            load([{**GOOD, "static": "yes"}])

    def test_empty(self):
        self.assertIn("services: {}", sites.render_compose([]))

    def test_rejects(self):
        for bad in ({"name": "Bad Name"}, {"repo": "http://evil"}, {"domains": []},
                    {"domains": ["x;rm -rf"]}, {"ref": "a b"}, {"memory": "lots"}):
            with self.assertRaises(SystemExit):
                load([{**GOOD, **bad}])
        with self.assertRaises(SystemExit):
            load([GOOD, {**GOOD, "name": "other"}])  # same domain twice

    def test_committed_files_current(self):
        self.assertEqual(sites.main(["--check"]), 0)


if __name__ == "__main__":
    unittest.main()
"""A website whose forms send mail gets a login of its own on our mail server (site-mail in pulsar_deploy_run.sh)."""
import json
import os
import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import sites  # noqa: E402
from test_one_update_at_a_time import ROOT, Server, tgz  # noqa: E402

BUILD = (ROOT / ".github/workflows/build.yml").read_text()

# The mail server's list of logins is a file here, and what runs inside that container runs on it.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >>"$FAKE/calls.log"
case "$*" in
"compose ps -q hub-mail") [ -e "$FAKE/mail-is-off" ] || echo mail123 ;;
"exec -i mail123 sh -c "*)
  [ ! -e "$FAKE/mail-refuses" ] || exit 1
  sh -c "$(printf '%s' "${@: -1}" | sed "s|/etc/exim4/passwd|$FAKE/passwd|; s|chown root:Debian-exim|true|")" ;;
esac
"""
OTHER = "hello@example.com:$6$aa$bb"


class SiteMail(Server):
    def setUp(self):
        super().setUp()
        self.put("docker", FAKE_DOCKER)
        self.sites = self.root / "sites"
        self.passwd = self.fake / "passwd"
        self.passwd.write_text(OTHER + "\n")
        (self.root / ".env").write_text("A=1\nSMTP_SERVER=mail.example.com\nSMTP_PASSWORD=the-hubs-own\n")
        (self.sites / "one.env").write_text("A=1\nSMTP_USER=old\n")
        (self.sites / "two.env").write_text("B=1\n")

    def env_of(self, name):
        return dict(line.split("=", 1) for line in (self.sites / f"{name}.env").read_text().splitlines())

    def logins(self):
        return dict(line.split(":", 1) for line in self.passwd.read_text().splitlines())

    def test_it_can_sign_in_and_nothing_else_changes(self):
        rc, out = self.do("site-mail", "one")
        self.assertEqual(rc, 0, out)
        env = self.env_of("one")
        self.assertEqual({k: v for k, v in env.items() if k != "SMTP_PASS"},
                         {"A": "1", "SMTP_HOST": "mail.example.com", "SMTP_PORT": "587", "SMTP_USER": "site-one"})
        kept = self.logins()["site-one"]
        again = subprocess.run(["openssl", "passwd", "-6", "-salt", kept.split("$")[2], env["SMTP_PASS"]],
                               capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(kept, again)
        self.assertEqual(self.passwd.read_text().splitlines()[0], OTHER)
        self.assertEqual((self.sites / "two.env").read_text(), "B=1\n")
        # neither the password nor the hub's own login is shown, handed over on a command line or put anywhere else
        for text in (out, (self.fake / "calls.log").read_text(), self.passwd.read_text()):
            self.assertNotIn(env["SMTP_PASS"], text)
        self.assertNotIn("the-hubs-own", (self.sites / "one.env").read_text())
        for f in (self.sites / ".mail_login_one", self.passwd):
            self.assertEqual(f.stat().st_mode & 0o007, 0, f)
        # the mail server keeps running
        self.assertNotRegex((self.fake / "calls.log").read_text(), r"restart|\bup\b|\bstop\b|\brm\b")

    def test_the_login_stays_the_same_on_every_deploy(self):
        self.assertEqual(self.do("site-mail", "one")[0], 0)
        before = self.env_of("one")
        self.assertEqual(self.do("extract-sites-env", stdin=tgz({"one.env": "A=2\n", "two.env": "B=2\n"}))[0], 0)
        self.assertEqual(self.env_of("one"), {**before, "A": "2"})  # a deploy cut off here leaves it able to send
        self.assertEqual((self.sites / "two.env").read_text(), "B=2\n")
        self.assertEqual(self.do("site-mail", "one")[0], 0)
        self.assertEqual(self.env_of("one"), {**before, "A": "2"})
        self.assertEqual(sorted(self.logins()), ["hello@example.com", "site-one"])
        self.assertEqual(len(self.passwd.read_text().splitlines()), 2)

    def test_every_website_has_its_own(self):
        self.assertEqual(self.do("site-mail", "one", "two")[0], 0)
        self.assertNotEqual(self.env_of("one")["SMTP_PASS"], self.env_of("two")["SMTP_PASS"])
        self.assertEqual(sorted(self.logins()), ["hello@example.com", "site-one", "site-two"])

    def test_no_mail_server_means_no_half_login(self):
        before = (self.sites / "one.env").read_text()
        for flag in ("mail-is-off", "mail-refuses"):
            (self.fake / flag).touch()
            rc, out = self.do("site-mail", "one")
            self.assertNotEqual(rc, 0, flag)
            self.assertEqual((self.sites / "one.env").read_text(), before, out)
            (self.fake / flag).unlink()
        (self.root / ".env").write_text("A=1\n")
        self.assertNotEqual(self.do("site-mail", "one")[0], 0)
        self.assertEqual((self.sites / "one.env").read_text(), before)
        self.assertEqual(self.passwd.read_text(), OTHER + "\n")

    def test_a_strange_name_is_refused(self):
        for name in ("../x", "a b", "one;id", ".*", ""):
            self.assertNotEqual(self.do("site-mail", name)[0], 0, name)
        self.assertEqual(self.passwd.read_text(), OTHER + "\n")


class WhoGetsOne(unittest.TestCase):
    def test_only_the_websites_that_ask_for_it(self):
        out = subprocess.run([sys.executable, str(ROOT / "platform/scripts/sites.py"), "--mail-list"],
                             capture_output=True, text=True, check=True).stdout.split()
        asked = [s["name"] for s in json.loads(sites.SITES.read_text())["sites"] if s.get("mail")]
        self.assertEqual(out, asked)
        self.assertEqual(asked, ["hosting"])

    def test_the_deploy_gives_it_before_the_websites_start(self):
        order = [BUILD.index(x) for x in ("| RUN extract-sites-env", 'RUN site-mail "${MAIL_SITES[@]}"', "| RUN sites-up ")]
        self.assertEqual(order, sorted(order))


del Server  # its own tests run in their own file


if __name__ == "__main__":
    unittest.main()
