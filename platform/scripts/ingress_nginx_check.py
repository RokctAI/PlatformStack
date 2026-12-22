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

"""Config check for the ingress: render the generated nginx config both ways (plain HTTP, and HTTPS with
certificates) and run `nginx -t` on each in the production nginx image (nginx:1.30.9-alpine, as in docker-compose.yml).

Run from CI on every change to the ingress. Needs docker and openssl; exits non-zero if nginx rejects a config."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1]
ENTRYPOINT = PLATFORM / "pulsar" / "ingress" / "entrypoint.sh"
NGINX_IMAGE = "nginx:1.30.9-alpine"
LONG = "l" * 63 + ".biz.test"
DOMAINS = ("hub.test", "shop.test", "app.test", "acm.biz.test", LONG)
# two business addresses on the one Pulsar site (BUSINESS_BASE_DOMAIN), one as long as they get, with a certificate when tls


def build(tls):
    """Lay out /etc/nginx, /etc/letsencrypt, /var/cache/nginx and the ACME webroot under one temp dir, then run the
    entrypoint's write() there. Paths in the generated config point at this dir, so it is mounted at the same path."""
    work = Path(tempfile.mkdtemp(prefix="ingress-check-"))
    for d in ("nginx/conf.d", "cache", "www"):
        (work / d).mkdir(parents=True, exist_ok=True)
    for d in DOMAINS:
        live = work / "le" / "live" / d
        live.mkdir(parents=True, exist_ok=True)
        if tls:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", f"/CN={d[:64]}", "-keyout", str(live / "privkey.pem"),
                            "-out", str(live / "fullchain.pem")], check=True, capture_output=True)
    (work / "routes.list").write_text("shop.test static:shop\napp.test http://app2:8000\n")
    (work / "businesses.list").write_text("acm.biz.test\n%s\n" % LONG)
    src = ENTRYPOINT.read_text().split("rm -f /etc/nginx/conf.d/default.conf")[0]
    for old, new in (("/etc/nginx", work / "nginx"), ("/etc/letsencrypt", work / "le"),
                     ("/var/cache/nginx", work / "cache"), ("/var/www/acme", work / "www"),
                     ('ROUTES="${SITES_ROUTES:-/rokct/routes/routes.list}"', f'ROUTES="{work}/routes.list"')):
        src = src.replace(old, str(new))
    script = work / "render.sh"
    script.write_text(src + "\nwrite || true\n")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SITE_NAME": "hub.test",
           "BUSINESS_BASE_DOMAIN": "biz.test", "BUSINESS_HOSTS_FILE": str(work / "businesses.list")}
    subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True)
    (work / "nginx.conf").write_text(
        "events {}\nhttp {\n    include /etc/nginx/mime.types;\n    include %s/nginx/conf.d/*.conf;\n}\n" % work)
    return work


def nginx_test(work):
    cmd = ["docker", "run", "--rm", "-v", f"{work}:{work}", NGINX_IMAGE,
           "nginx", "-t", "-c", f"{work}/nginx.conf", "-p", f"{work}/"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    output = (proc.stdout + proc.stderr).strip()
    print(output)
    return proc.returncode == 0


def main():
    ok = True
    for tls in (False, True):
        work = build(tls)
        try:
            label = "HTTPS (with certificates)" if tls else "plain HTTP"
            print(f"== nginx -t, {label}")
            print("   generated files:", sorted(p.name for p in (work / "nginx").iterdir()))
            ok = nginx_test(work) and ok
        finally:
            shutil.rmtree(work, ignore_errors=True)
    if not ok:
        print("nginx rejected the generated config", file=sys.stderr)
        return 1
    print("nginx -t passed for both configs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
