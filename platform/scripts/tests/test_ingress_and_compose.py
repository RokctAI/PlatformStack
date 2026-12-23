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
"""Ingress config and compose secrets: the master ingress renders the expected nginx blocks, and the compose files
refuse to start without their secrets."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[2]
ENTRYPOINT = PLATFORM / "pulsar" / "ingress" / "entrypoint.sh"


def render(tls):
    """Run the entrypoint's write() once in a temp dir (paths rewritten, the reload loop cut off)."""
    work = Path(tempfile.mkdtemp())
    try:
        for d in ("nginx/conf.d", "le/live/hub.test", "le/live/shop.test", "le/live/app.test", "cache", "www"):
            (work / d).mkdir(parents=True, exist_ok=True)
        if tls:
            for d in ("hub.test", "shop.test", "app.test"):
                for f in ("fullchain.pem", "privkey.pem"):
                    (work / "le" / "live" / d / f).write_text("x")
        (work / "routes.list").write_text("shop.test static:shop\napp.test http://app2:8000\n")
        src = ENTRYPOINT.read_text()
        src = src.split("rm -f /etc/nginx/conf.d/default.conf")[0]
        for old, new in (("/etc/nginx", work / "nginx"), ("/etc/letsencrypt", work / "le"),
                         ("/var/cache/nginx", work / "cache"), ("/var/www/acme", work / "www"),
                         ('ROUTES="${SITES_ROUTES:-/rokct/routes/routes.list}"', f'ROUTES="{work}/routes.list"')):
            src = src.replace(old, str(new))
        script = work / "render.sh"
        script.write_text(src + "\nwrite || true\n")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SITE_NAME": "hub.test"}
        subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True)
        out = {"hub": (work / "nginx/conf.d/00-hub.conf").read_text(),
               "sites": (work / "nginx/conf.d/10-sites.conf").read_text(),
               "security": (work / "nginx/conf.d/01-security.conf").read_text()}
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def plain_http_blocks(conf):
    """The server blocks that listen on port 80 only (split at each server line; no nested server blocks)."""
    parts = conf.split("\nserver ")
    return [p for p in parts if "listen 80" in p and "listen 443" not in p]


class IngressRenderTest(unittest.TestCase):
    def test_hsts_is_sent_only_from_https_blocks(self):
        for tls in (False, True):
            for block in plain_http_blocks(render(tls)["hub"]):
                self.assertNotIn("hsts.conf", block, "HSTS must not be sent over plain HTTP")
        https = render(True)["hub"]
        self.assertRegex(https, r"listen 443 ssl; server_name hub\.test;\n(?:.*\n)*?\s+include [^;]*/hsts\.conf;")
        self.assertRegex(https, r"location = / \{[^}]*include [^;]*/hsts\.conf;")

    def test_https_locations_with_their_own_headers_get_hsts(self):
        sites = render(True)["sites"]
        self.assertRegex(sites, r"add_header X-Site-Cache[^\n]*\n\s+include [^;]*/security_headers\.conf;\n\s+include [^;]*/hsts\.conf;")
        self.assertNotRegex(render(False)["sites"], r"hsts\.conf")

    def test_app_sign_in_route_reaches_the_engine(self):
        # The app signs in through /sticks-engine/internal/pulsar/sign-in and the GitHub App
        # setup lands on /sticks-engine/internal/github/setup; the engine authenticates these itself.
        hub = render(False)["hub"]
        self.assertNotIn("/sticks-engine/internal { return 404; }", hub)

    def test_sign_in_paths_are_rate_limited(self):
        hub = render(False)["hub"]
        self.assertRegex(hub, r"location ~ \^/api/method/\(login\|sign_up\|register_user[^{]*\{\n\s+limit_req zone=auth")
        sec = render(False)["security"]
        # signing up and codes, which send messages: as slow as ever; only signing in is wide enough for an office
        self.assertIn('map $uri $signs_up { /api/method/login ""; default $binary_remote_addr; }', sec)
        self.assertIn("limit_req_zone $signs_up zone=auth:10m rate=20r/m;", sec)
        self.assertIn("limit_req zone=auth burst=20 nodelay;", hub)

    def test_one_visitor_address_is_held_back_and_an_office_is_not(self):
        out = render(True)
        blocks = re.findall(r"\n    location ([^{]+?) \{([^}]*)\}", out["hub"])
        to_the_server = [(where, body) for where, body in blocks if "proxy_pass" in body]
        self.assertGreaterEqual(len(to_the_server), 3)
        for where, body in to_the_server:
            self.assertRegex(body, r"include [^;]*/limits_(hub|engine)\.conf;", where)
        self.assertRegex(out["sites"], r"location /api/ \{\s+include [^;]*/limits_sites\.conf;")
        sec, script = out["security"], ENTRYPOINT.read_text()
        for zone in ("hub_calls", "engine_calls", "sites_calls"):  # each counts by visitor, our own containers apart
            self.assertRegex(sec, r"limit_req_zone \$visitor zone=%s:10m rate=50r/s;" % zone)
        self.assertIn("172.16.0.0/12 1;", sec)
        self.assertIn('map $our_own $visitor { 0 $binary_remote_addr; default ""; }', sec)
        # 60 people of one office sign in at the same moment
        self.assertRegex(out["hub"], r"limit_req zone=sign_in burst=(6\d|[7-9]\d|\d{3,}) nodelay;")
        self.assertIn("limit_conn_status 429;", sec)
        self.assertIn("client_header_timeout 15s;", sec)
        self.assertIn("worker_connections 8192;", script)

    def test_a_big_request_is_told_from_a_small_one(self):
        rule = re.search(r'map "\$content_length:\$http_transfer_encoding" \$big_visitor \{ "~([^"]+)" \$visitor; "~([^"]+)"',
                         render(False)["security"])
        big = lambda length, encoding="": any(re.search(r, f"{length}:{encoding}") for r in rule.groups())
        self.assertTrue(big(9000000) and big(1000000) and big("", "chunked"))
        self.assertFalse(big(999999) or big(0) or big(""))

    def test_the_hub_gives_memory_back(self):
        app = (PLATFORM / "docker-compose.yml").read_text().split("\n  app:\n")[1].split("\n  ingress:")[0]
        self.assertIn('MALLOC_ARENA_MAX: "4"', app)
        self.assertIn('MALLOC_MMAP_THRESHOLD_: "1048576"', app)

    def test_versions_hidden(self):
        sec = render(False)["security"]
        self.assertIn("server_tokens off;", sec)
        self.assertIn("proxy_hide_header X-Powered-By;", sec)
        self.assertIn("proxy_hide_header Content-Security-Policy;", sec)


    def test_every_way_in_writes_the_visitors_address_itself(self):
        # the servers behind take this line's word for who is calling (IGNITION_TRUSTED_PROXIES in the compose files)
        for tls in (False, True):
            conf = render(tls)
            for text in (conf["hub"], conf["sites"]):
                self.assertGreater(text.count("proxy_pass "), 0)
                self.assertEqual(text.count("proxy_pass "),
                                 text.count("proxy_set_header X-Forwarded-For $remote_addr;"))

    def test_a_website_is_told_the_address_it_was_asked_at(self):
        # both headers carry it, and the front door writes both itself (agent queue item 797)
        for tls in (False, True):
            sites = render(tls)["sites"]
            self.assertGreater(sites.count("proxy_pass "), 0)
            for block in sites.split("proxy_pass ")[1:]:
                block = block.split("}")[0]
                self.assertEqual(block.count("proxy_set_header X-Forwarded-Host $host;"), 1)
                self.assertEqual(block.count("proxy_set_header Host $host;"), 1)


class ComposeSecretsTest(unittest.TestCase):
    def read(self, name):
        return (PLATFORM / name).read_text()

    def test_hub_compose_requires_database_and_admin_passwords(self):
        text = self.read("docker-compose.yml")
        self.assertIn("${DB_PASSWORD:?set DB_PASSWORD}", text)
        self.assertIn("${ADMIN_PASSWORD:?set ADMIN_PASSWORD}", text)
        self.assertNotIn("${DB_PASSWORD:-admin}", text)
        self.assertNotIn("${ADMIN_PASSWORD:-admin}", text)

    def test_tenant_compose_requires_provision_secret(self):
        text = self.read("docker-compose.tenant.yml")
        self.assertIn("PULSAR_PROVISION_SECRET=${PULSAR_PROVISION_SECRET:?set PULSAR_PROVISION_SECRET}", text)
        self.assertNotIn("PULSAR_PROVISION_SECRET:-", text)

    def test_the_servers_know_the_front_door(self):
        nets = "172.16.0.0/12,192.168.0.0/16,10.0.0.0/8"  # Docker's own networks; no visitor comes from one
        self.assertIn("IGNITION_TRUSTED_PROXIES: " + nets, self.read("docker-compose.yml"))
        self.assertIn("- IGNITION_TRUSTED_PROXIES=" + nets, self.read("docker-compose.tenant.yml"))
        app = self.read("docker-compose.yml").split("\n  app:\n")[1].split("\n  ocr:\n")[0]
        self.assertNotRegex(app, r"(?m)^    ports:")  # reached through the front door only

    def test_ingress_image_is_pinned_to_current_stable_nginx(self):
        self.assertIn("image: nginx:1.30.9-alpine", self.read("docker-compose.yml"))


if __name__ == "__main__":
    unittest.main()
