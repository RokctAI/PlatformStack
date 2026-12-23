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

    def test_the_certificate_check_is_answered_over_https_too(self):
        # Cloudflare may send it there; an address without its certificate lands at the first https server, the hub's
        conf, _ = render("usesticks.com", listed=["acm.usesticks.com"], certs=["hub.test", "acm.usesticks.com"])
        https = [b for b in blocks(conf) if "listen 443" in b]
        self.assertGreaterEqual(len(https), 2)
        for b in https:
            self.assertRegex(b, r"location \^~ /\.well-known/acme-challenge/ \{ root /[^;]+; \}")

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

    def test_a_long_business_address_does_not_break_the_config(self):
        # nginx's own 64 refuses the whole config once an address is over about 47 characters
        self.assertIn("server_names_hash_bucket_size 128;", ENTRYPOINT.read_text())

    def test_a_config_nginx_refused_is_tried_again(self):
        loop = ENTRYPOINT.read_text().split("write || true\n(")[1].split(") &")[0]
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, True)
        # the config changes once; nginx refuses it twice, then takes it
        (work / "run.sh").write_text("""n=0; r=0
sleep() { r=$((r + 1)); [ $r -le 6 ]; }
write() { [ $r = 1 ]; }
nginx() { if [ "$1" = -t ]; then t=$((${t:-0} + 1)); [ $t -ge 3 ]; else echo reload $r; fi; }
""" + loop)
        r = subprocess.run(["sh", str(work / "run.sh")], capture_output=True, text=True)
        self.assertEqual(r.stdout, "reload 3\n", r.stderr)

    @unittest.skipUnless(shutil.which("nginx"), "needs the nginx binary")
    def test_nginx_accepts_the_rendered_config(self):
        result = {}

        def check(work):
            for host in hosts:
                live = work / "le/live" / host
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                                "-subj", "/CN=acm.usesticks.com", "-keyout", str(live / "privkey.pem"),
                                "-out", str(live / "fullchain.pem")], check=True, capture_output=True)
            for conf in (work / "nginx/conf.d").glob("*.conf"):  # nginx -t opens the ports, and only root may open 80 and 443
                conf.write_text(re.sub(r"listen (80|443)\b", r"listen 18\g<1>", conf.read_text()))
            (work / "nginx.conf").write_text(
                "pid %s/nginx.pid; error_log stderr; events {} http { access_log off; include %s/nginx/conf.d/*.conf; }"
                % (work, work))
            r = subprocess.run(["nginx", "-t", "-q", "-p", str(work), "-c", str(work / "nginx.conf")],
                               capture_output=True, text=True)
            result.update(code=r.returncode, err=r.stderr)
        hosts = ["acm.usesticks.com", "l" * 63 + ".usesticks.com"]
        render("usesticks.com", listed=hosts, certs=hosts, keep=check)
        self.assertEqual(result["code"], 0, result["err"])


class BusinessCertificates(unittest.TestCase):
    """hub-cert's business_certs, with a certbot, a wget and a clock that do as the test says."""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work, True)
        for d in ("bin", "le/live/have.usesticks.com", "www"):
            (self.work / d).mkdir(parents=True)
        (self.work / "le/live/have.usesticks.com/fullchain.pem").write_text("x")
        self.tool("certbot", """for a; do case "$n" in 1) d=$a; n= ;; esac; [ "$a" != -d ] || n=1; done
echo "$d" >>%(w)s/asked
answer=$(cat %(w)s/answer 2>/dev/null || true)
if [ -n "$answer" ]; then echo "$answer"; exit 1; fi
mkdir -p "%(w)s/le/live/$d"; echo x >"%(w)s/le/live/$d/fullchain.pem"
""")
        # reads the file back from the webroot, unless the address is listed as not reaching this server
        self.tool("wget", """for a; do u=$a; done
echo "$u" >>%(w)s/read
h=${u#http://}; h=${h%%%%/*}
! grep -qxF "$h" %(w)s/lost 2>/dev/null || exit 1
cat "%(w)s/www/${u#http://*/}"
""")
        self.tool("timeout", 'shift; exec "$@"\n')
        self.tool("date", 'cat %(w)s/now\n')
        self.now = 1_800_000_000

    def tool(self, name, body):
        path = self.work / "bin" / name
        path.write_text("#!/bin/sh\n" + body % {"w": self.work} if "%(w)s" in body else "#!/bin/sh\n" + body)
        path.chmod(0o755)

    def lines(self, name):
        path = self.work / name
        return path.read_text().split("\n")[:-1] if path.exists() else []

    def run_certs(self, listed, base="usesticks.com", after=0, **env):
        """One round, `after` seconds later. Returns (the addresses asked for in it, what it printed)."""
        self.now += after
        (self.work / "now").write_text("%d\n" % self.now)
        (self.work / "businesses.list").write_text("\n".join(listed) + "\n")
        before = len(self.lines("asked"))
        src = HUB_CERT.read_text()
        body = src[src.index("CERT_STATE=/etc/letsencrypt"):src.index("# So a restart waits")]
        body = body.replace("/etc/letsencrypt", str(self.work / "le")).replace("/var/www/acme", str(self.work / "www"))
        script = self.work / "run.sh"
        script.write_text('set -eu\nwho=""\n' + body + "\nbusiness_certs\necho done\n")
        full = {"PATH": "%s:%s" % (self.work / "bin", os.environ.get("PATH", "/usr/bin:/bin")),
                "BUSINESS_BASE_DOMAIN": base, "BUSINESS_HOSTS_FILE": str(self.work / "businesses.list"), **env}
        r = subprocess.run(["sh", str(script)], env=full, capture_output=True, text=True)
        self.assertTrue(r.stdout.endswith("done\n"), r.stdout + r.stderr)  # it never ends the certificate service
        return self.lines("asked")[before:], r.stdout

    def test_only_business_addresses_under_the_base_get_a_certificate(self):
        asked, _ = self.run_certs(["acm.usesticks.com", "# a note", "have.usesticks.com", "evil.example", "a_b.usesticks.com",
                                   "a.b.usesticks.com", "usesticks.com", "x;rm.usesticks.com", "-x.usesticks.com",
                                   "x-.usesticks.com", "globex.usesticks.com"])
        self.assertEqual(asked, ["acm.usesticks.com", "globex.usesticks.com"])
        self.assertEqual(self.run_certs(["acm.usesticks.com", "globex.usesticks.com"], after=60)[0], [])  # once each

    def test_nothing_without_the_base_domain_or_the_list(self):
        self.assertEqual(self.run_certs(["acm.usesticks.com"], base="")[0], [])
        self.assertEqual(self.run_certs(["acm.usesticks.com"], BUSINESS_HOSTS_FILE="/nowhere")[0], [])

    def test_an_address_that_does_not_reach_this_server_is_not_asked_for(self):
        (self.work / "lost").write_text("acm.usesticks.com\n")
        asked, out = self.run_certs(["acm.usesticks.com", "glx.usesticks.com"])
        self.assertEqual(asked, ["glx.usesticks.com"])
        self.assertIn("does not reach this server yet", out)
        self.assertEqual(self.run_certs(["acm.usesticks.com"], after=30), ([], "done\n"))
        self.assertEqual(len([u for u in self.lines("read") if "//acm." in u]), 1)  # looked at once a minute
        (self.work / "lost").write_text("")
        self.assertEqual(self.run_certs(["acm.usesticks.com"], after=31)[0], ["acm.usesticks.com"])
        self.assertEqual(list((self.work / "www/.well-known/acme-challenge").iterdir()), [])  # nothing left behind

    def test_after_an_hour_of_misses_it_is_asked_for_all_the_same(self):
        (self.work / "lost").write_text("acm.usesticks.com\n")
        for _ in range(60):
            self.assertEqual(self.run_certs(["acm.usesticks.com"], after=60)[0], [])
        self.assertEqual(self.run_certs(["acm.usesticks.com"], after=60)[0], ["acm.usesticks.com"])

    def test_a_refused_address_is_never_asked_for_more_than_three_times_in_an_hour(self):
        (self.work / "answer").write_text("  Type:   unauthorized\n  Detail: no\n")
        times = []
        for _ in range(24 * 12):
            asked, out = self.run_certs(["acm.usesticks.com"], after=300)
            times += [self.now] * len(asked)
            if asked:
                self.assertIn("Detail: no", out)
        most = max(len([t for t in times if s <= t < s + 3600]) for s in times)
        self.assertLessEqual(most, 3)
        self.assertGreaterEqual(len(times), 6)  # and it keeps trying

    def test_the_week_has_a_limit_that_leaves_room_for_the_rest(self):
        names = ["b%d.usesticks.com" % i for i in range(9)]
        got, warned = [], 0
        for _ in range(4):
            asked, out = self.run_certs(names, after=10, BUSINESS_CERTS_PER_WEEK="7")
            got += asked
            warned += "WARNING" in out
        self.assertEqual(got, names[:7])
        self.assertTrue(warned)
        self.assertEqual(self.run_certs(names, after=7 * 86400, BUSINESS_CERTS_PER_WEEK="7")[0], names[7:])
        self.assertIn('"${BUSINESS_CERTS_PER_WEEK:-40}"', HUB_CERT.read_text())  # of the authority's 50

    def test_a_few_at_a_time(self):
        self.assertEqual(len(self.run_certs(["b%d.usesticks.com" % i for i in range(20)])[0]), 5)

    def test_when_the_authority_says_too_much_nobody_asks_for_an_hour(self):
        (self.work / "answer").write_text("An unexpected error: urn:ietf:params:acme:error:rateLimited :: too many certificates\n")
        names = ["b%d.usesticks.com" % i for i in range(3)]
        self.assertEqual(self.run_certs(names)[0], names[:1])
        (self.work / "answer").write_text("")
        self.assertEqual(self.run_certs(names, after=3500)[0], [])
        self.assertEqual(self.run_certs(names, after=101)[0], names)

    def test_a_busy_certbot_is_not_a_refusal(self):
        (self.work / "answer").write_text("Another instance of Certbot is already running.\n")
        self.run_certs(["acm.usesticks.com"])
        (self.work / "answer").write_text("")
        self.assertEqual(self.run_certs(["acm.usesticks.com"], after=30)[0], ["acm.usesticks.com"])


class Compose(unittest.TestCase):
    def test_ingress_and_hub_cert_take_the_base_domain(self):
        compose = (PLATFORM / "docker-compose.yml").read_text()
        self.assertEqual(len(re.findall(r"BUSINESS_BASE_DOMAIN: \$\{BUSINESS_BASE_DOMAIN:-\}", compose)), 2)


if __name__ == "__main__":
    unittest.main()
