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
"""One Pulsar site for every business (Ray 2026-12-18): with BUSINESS_BASE_DOMAIN set the ingress sends every
<abbr>.<base> address to the hub upstream with its Host kept, serves HTTPS for each listed address once its certificate
exists, and hub-cert asks for each listed address's certificate. Unset, nothing changes."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[2]
ENTRYPOINT = PLATFORM / "pulsar" / "ingress" / "entrypoint.sh"
HUB_CERT = PLATFORM / "pulsar" / "ingress" / "hub-cert.sh"


def render(base, listed=(), certs=(), keep=None):
    """The rendered 00-hub.conf with BUSINESS_BASE_DOMAIN=base, `listed` in the business hosts file and a certificate
    for each of `certs` (paths rewritten into a temp dir, the reload loop cut off). Returns (conf, stderr)."""
    work = Path(tempfile.mkdtemp())
    try:
        for d in ("nginx/conf.d", "le/live/hub.test", "cache", "www", "routes"):
            (work / d).mkdir(parents=True, exist_ok=True)
        for host in certs:
            (work / "le/live" / host).mkdir(parents=True, exist_ok=True)
            for f in ("fullchain.pem", "privkey.pem"):
                (work / "le/live" / host / f).write_text("x")
        (work / "routes/routes.list").write_text("")
        (work / "routes/businesses.list").write_text("".join(h + "\n" for h in listed))
        src = ENTRYPOINT.read_text().split("rm -f /etc/nginx/conf.d/default.conf")[0]
        for old, new in (("/etc/nginx", work / "nginx"), ("/etc/letsencrypt", work / "le"),
                         ("/var/cache/nginx", work / "cache"), ("/var/www/acme", work / "www"),
                         ("/rokct/routes", work / "routes")):
            src = src.replace(old, str(new))
        (work / "render.sh").write_text(src + "\nwrite || true\n")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SITE_NAME": "hub.test"}
        if base is not None:
            env["BUSINESS_BASE_DOMAIN"] = base
        r = subprocess.run(["sh", str(work / "render.sh")], env=env, capture_output=True, text=True)
        conf = (work / "nginx/conf.d/00-hub.conf").read_text()
        if keep is not None:
            keep(work)
        return conf, r.stderr
    finally:
        shutil.rmtree(work, ignore_errors=True)


PATTERN = '"~^[a-z0-9][a-z0-9_-]{0,62}\\.usesticks\\.com$"'


def blocks(conf):
    return conf.split("\nserver ")


class BusinessAddresses(unittest.TestCase):
    def test_unset_serves_no_business_address(self):
        conf, _ = render(None, listed=["acm.usesticks.com"], certs=["acm.usesticks.com"])
        self.assertNotIn("usesticks", conf)

    def test_every_business_address_reaches_the_hub_with_its_host(self):
        conf, _ = render("usesticks.com")
        found = [b for b in blocks(conf) if PATTERN in b]
        self.assertEqual(len(found), 1)
        b = found[0]
        self.assertIn("listen 80;", b)
        self.assertIn("/.well-known/acme-challenge/", b)
        self.assertIn("proxy_pass $hub_up;", b)
        self.assertIn("set $hub_up http://app:8000;", b)
        self.assertIn("proxy_set_header Host $host;", b)
        self.assertIn("limit_req zone=auth", b)  # sign-in stays rate limited at every business address
        self.assertNotIn("/sticks-engine/", b)  # the engine stays at the platform address only
        self.assertNotIn("hsts.conf", b)
        self.assertNotIn("listen 443", conf)  # no certificate yet: no HTTPS block of a business

    def test_a_listed_address_with_its_certificate_gets_https(self):
        conf, _ = render("usesticks.com", listed=["acm.usesticks.com", "glx.usesticks.com"],
                         certs=["acm.usesticks.com"])
        https = [b for b in blocks(conf) if "listen 443" in b and "server_name acm.usesticks.com;" in b]
        self.assertEqual(len(https), 1)
        self.assertRegex(https[0], r"ssl_certificate /[^;$]*/live/acm\.usesticks\.com/fullchain\.pem;")
        self.assertIn("hsts.conf", https[0])
        self.assertIn("proxy_set_header Host $host;", https[0])
        redirect = [b for b in blocks(conf) if "listen 80;" in b and "server_name acm.usesticks.com;" in b]
        self.assertEqual(len(redirect), 1)
        self.assertIn("return 301 https://$host$request_uri;", redirect[0])
        self.assertIn("/.well-known/acme-challenge/", redirect[0])  # renewals still reach the webroot
        self.assertNotIn("glx.usesticks.com", conf)  # no certificate yet: served by the plain HTTP pattern
        self.assertNotIn("$ssl_server_name", conf)

    def test_the_hub_stays_the_first_https_server(self):
        conf, _ = render("usesticks.com", listed=["acm.usesticks.com"], certs=["hub.test", "acm.usesticks.com"])
        first = next(b for b in blocks(conf) if "listen 443" in b)
        self.assertIn("server_name hub.test;", first)

    def test_only_addresses_under_the_base_are_listed(self):
        odd = ["evil.example", "a.b.usesticks.com", "usesticks.com", "x;rm.usesticks.com", "-x.usesticks.com"]
        conf, _ = render("usesticks.com", listed=odd, certs=odd[:2] + odd[3:4])
        self.assertNotIn("listen 443", conf)
        for name in odd:
            self.assertNotIn("server_name %s;" % name, conf)

    def test_a_bad_base_domain_is_refused(self):
        for bad in ("usesticks.com;", "evil com", ".usesticks.com", "a..b", "USESTICKS.COM"):
            conf, err = render(bad)
            self.assertNotIn("~^[a-z0-9]", conf, bad)
            self.assertIn("not a domain name", err)

    @unittest.skipUnless(shutil.which("nginx"), "needs the nginx binary")
    def test_nginx_accepts_the_rendered_config(self):
        result = {}

        def check(work):
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=acm.usesticks.com", "-keyout", str(work / "le/live/acm.usesticks.com/privkey.pem"),
                            "-out", str(work / "le/live/acm.usesticks.com/fullchain.pem")], check=True, capture_output=True)
            (work / "nginx.conf").write_text(
                "pid %s/nginx.pid; error_log stderr; events {} http { access_log off; include %s/nginx/conf.d/*.conf; }"
                % (work, work))
            r = subprocess.run(["nginx", "-t", "-q", "-p", str(work), "-c", str(work / "nginx.conf")],
                               capture_output=True, text=True)
            result.update(code=r.returncode, err=r.stderr)
        render("usesticks.com", listed=["acm.usesticks.com"], certs=["acm.usesticks.com"], keep=check)
        self.assertEqual(result["code"], 0, result["err"])


class BusinessCertificates(unittest.TestCase):
    def run_certs(self, lines, base="usesticks.com"):
        work = Path(tempfile.mkdtemp())
        try:
            (work / "bin").mkdir()
            (work / "le/live/have.usesticks.com").mkdir(parents=True)
            (work / "le/live/have.usesticks.com/fullchain.pem").write_text("x")
            (work / "businesses.list").write_text("\n".join(lines) + "\n")
            log = work / "certbot.log"
            (work / "bin/certbot").write_text('#!/bin/sh\nfor a; do case "$a" in -d) n=1;; *) [ -n "$n" ] && echo "$a" >> %s; n=;; esac; done\n' % log)
            (work / "bin/certbot").chmod(0o755)
            src = HUB_CERT.read_text()
            body = src[src.index("business_certs() {"):src.index("n=0\nwhile :; do")]
            body = body.replace("/etc/letsencrypt", str(work / "le"))
            script = work / "run.sh"
            script.write_text('who=""\n' + body + "\nbusiness_certs\n")
            env = {"PATH": "%s:%s" % (work / "bin", os.environ.get("PATH", "/usr/bin:/bin")),
                   "BUSINESS_BASE_DOMAIN": base, "BUSINESS_HOSTS_FILE": str(work / "businesses.list")}
            subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True)
            return log.read_text().split() if log.exists() else []
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_only_business_addresses_under_the_base_get_a_certificate(self):
        asked = self.run_certs(["acm.usesticks.com", "# a note", "have.usesticks.com", "evil.example",
                                "a.b.usesticks.com", "usesticks.com", "x;rm.usesticks.com", "globex.usesticks.com"])
        self.assertEqual(asked, ["acm.usesticks.com", "globex.usesticks.com"])

    def test_nothing_without_the_base_domain(self):
        self.assertEqual(self.run_certs(["acm.usesticks.com"], base=""), [])


class Compose(unittest.TestCase):
    def test_ingress_and_hub_cert_take_the_base_domain(self):
        compose = (PLATFORM / "docker-compose.yml").read_text()
        self.assertEqual(len(re.findall(r"BUSINESS_BASE_DOMAIN: \$\{BUSINESS_BASE_DOMAIN:-\}", compose)), 2)


if __name__ == "__main__":
    unittest.main()
