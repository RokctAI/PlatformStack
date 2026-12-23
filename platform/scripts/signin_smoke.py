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
"""Sign-in smoke check: signs in to the live hub exactly as the Sticks app does, and fails loudly if any step breaks.

Ray 2026-12-12: "we're breaking sign-in ourselves. Stabilize that." Run after every hub deploy (build.yml) and on a
schedule (signin-check.yml). The three steps are the app's (agent RemoteStickData.signIn):

  1. POST {hub}/api/method/login {usr: ADMIN_EMAIL, pwd: ADMIN_PASSWORD}       -> Pulsar session token
  2. POST {hub}/api/v1/method/rokct.platform.api  cmd api.sticks.engine_token  -> signed engine token
  3. POST {hub}/sticks-engine/internal/pulsar/sign-in  (Bearer engine token)    -> engine session

On failure it prints a GitHub ::error naming the step, the HTTP status and the server's own reason, files a row in
the hub's Error Log (api.errors.report_app, so the error watch emails the admin and wakes the bug fixer Stick), and
exits 1. Credentials come from production.env (never printed). A two-factor challenge at step 1 counts as a pass
for the login and stops there (no code to answer).

After the one-site switch (business mode) the platform's address signs in platform administrators only, always with a
code. The first correct password shows an administrator's setup key, once, so this check must not sign in as one: it
then asks the addresses, gives a made-up person a wrong password (refused with 401), and asks the engine without a
token (refused with 401).

Usage: signin_smoke.py [--env-file overrides/occultation/.env/production.env] [--hub https://platform.example]
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid

TIMEOUT = 30
SITE = re.compile(r"^https://[a-z0-9-]+(\.[a-z0-9-]+)+$")
# One id for the whole run, sent as X-Request-ID on every call, so the hub's and engine's logs tie the three
# steps of one smoke run together.
RUN_ID = uuid.uuid4().hex


def read_env(path):
    out = {}
    if not path or not os.path.exists(path):
        return out
    for line in open(path, encoding="utf-8"):
        line = line.strip().replace("\r", "")
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def post(url, body, headers=None):
    """(status, parsed JSON or {"raw": text})."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers=dict({"content-type": "application/json", "x-request-id": RUN_ID,
                                               "user-agent": "rokct-signin-smoke"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return 0, {"error": "unreachable: %s" % getattr(e, "reason", e)}
    try:
        parsed = json.loads(raw or b"{}")
        return status, parsed if isinstance(parsed, dict) else {"raw": str(parsed)[:200]}
    except ValueError:
        return status, {"raw": raw[:200].decode("utf-8", "replace")}


def unwrap(body):
    for k in ("message", "data"):
        if isinstance(body.get(k), dict):
            return body[k]
    return body


def reason(body):
    for k in ("error", "message", "exc", "raw"):
        if isinstance(body.get(k), str) and body[k].strip():
            return body[k].strip()[:200]
    return "no reason in the reply"


class Failed(Exception):
    def __init__(self, step, status, why):
        super().__init__("%s: HTTP %s: %s" % (step, status, why))
        self.step, self.status, self.why = step, status, why


def run_business_mode(hub, site, engine, post):
    """The checks for one site for every business: never a real sign-in. Raises Failed at the first broken step."""
    if not SITE.match(site):
        raise Failed("hub_address", 200, "the hub gave an address that is not one")
    for name, base in (("platform_login", hub), ("sticks_platforms_login", site)):
        status, body = post(base + "/api/method/login",
                            {"usr": "signin-check-%s@example.com" % RUN_ID[:8], "pwd": uuid.uuid4().hex})
        if status != 401:
            raise Failed(name, status, "a stranger was not refused as one: " + reason(body))
    status, body = post(engine + "/internal/pulsar/sign-in", {}, {"origin": "rakazo://"})
    if status != 401:
        raise Failed("engine_sign_in", status, reason(body))
    return "business mode: both addresses and the engine answer sign-ins (no real sign-in made)"


def run(hub, email, password, engine=None, post=post):
    """Returns a short pass note; raises Failed at the first broken step."""
    hub = hub.rstrip("/")
    engine = (engine or hub + "/sticks-engine").rstrip("/")
    # Which mode? Before the switch the hub does not know this method (404); after it, it names Sticks Platforms' address.
    status, body = post(hub + "/api/method/api.platform.hub", {})
    site = unwrap(body).get("site") if status == 200 else None
    if site:
        return run_business_mode(hub, str(site), engine, post)
    if status == 0 or status >= 500:
        raise Failed("hub", status, reason(body))
    status, body = post(hub + "/api/method/login", {"usr": email, "pwd": password})
    if status != 200:
        raise Failed("login", status, reason(body))
    login = unwrap(body)
    if login.get("tmp_id") is not None or login.get("verification") is not None:
        return "login answered with a two-factor challenge; stopped there"
    token = login.get("token")
    if not token:
        raise Failed("login", status, "no session token in the reply")
    status, body = post(hub + "/api/v1/method/rokct.platform.api", {"cmd": "api.sticks.engine_token", "payload": {}},
                        {"authorization": "Bearer " + token})
    engine_token = unwrap(body).get("token") if status == 200 else None
    if not engine_token:
        raise Failed("engine_token", status, reason(body))
    status, body = post(engine + "/internal/pulsar/sign-in", {},
                        {"authorization": "Bearer " + engine_token, "origin": "rakazo://"})
    if not 200 <= status < 300:
        raise Failed("engine_sign_in", status, reason(body))
    return "signed in: login, engine token and engine session all OK"


def report(hub, failure, post=post):
    """Best effort: a row in the hub's Error Log (the hub's error watch emails the admin about new kinds)."""
    post(hub.rstrip("/") + "/api/method/api.errors.report_app",
         {"app": "signin-smoke", "platform": "ci", "kind": "platform", "where": failure.step,
          "error_type": "SignInBroken", "message": failure.why, "status": failure.status or None})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--env-file", default=os.environ.get("ENV_FILE", "overrides/occultation/.env/production.env"))
    p.add_argument("--hub", default=None)
    a = p.parse_args(argv)
    env = read_env(a.env_file)
    email, password = env.get("ADMIN_EMAIL", ""), env.get("ADMIN_PASSWORD", "")
    hub = a.hub or ("https://" + env["PLATFORM_DOMAIN"] if env.get("PLATFORM_DOMAIN") else "")
    if hub and email and not password.strip():  # the hub keeps the one it has (admin_password.sh), so nothing is broken
        print("::warning title=Sign-in smoke::ADMIN_PASSWORD is empty in the settings, so signing in was not checked")
        return 0
    if not (hub and email and password):
        print("::error title=Sign-in smoke::ADMIN_EMAIL, ADMIN_PASSWORD or PLATFORM_DOMAIN missing from %s"
              % a.env_file)
        return 1
    try:
        note = run(hub, email, password)
    except Failed as f:
        print("::error title=Sticks sign-in is broken::step %s answered HTTP %s: %s" % (f.step, f.status, f.why))
        try:
            report(hub, f)
        except Exception as e:  # noqa: BLE001  (the ::error above already fails the job)
            print("could not file the Error Log row: %s" % e)
        return 1
    print("Sign-in smoke: " + note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
