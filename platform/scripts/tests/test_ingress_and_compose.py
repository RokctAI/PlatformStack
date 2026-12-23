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
        self.assertIn("limit_req_zone $binary_remote_addr zone=auth", render(False)["security"])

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
