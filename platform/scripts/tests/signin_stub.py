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

"""Stand-in hub and engine for the ingress sign-in check (ingress_signin_check.sh).

ROLE=hub answers the app's two hub calls; ROLE=engine answers only /internal/pulsar/sign-in, so a request the
ingress sends to the wrong place, or with the wrong path, gets 404 and the sign-in smoke fails at that step.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

ROLE = os.environ.get("ROLE", "hub")
REPLIES = {
    "hub": {"/api/method/login": {"data": {"token": "pulsar-session"}},
            "/api/v1/method/rokct.platform.api": {"message": {"token": "engine-token"}}},
    "engine": {"/internal/pulsar/sign-in": {"token": "engine-session"}},
}[ROLE]


class Stub(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("content-length") or 0))
        reply = REPLIES.get(self.path)
        body = json.dumps(reply if reply is not None else {"error": "%s has no %s" % (ROLE, self.path)}).encode()
        self.send_response(200 if reply is not None else 404)
        self.send_header("content-type", "application/json")
        self.send_header("x-request-id", self.headers.get("x-request-id") or "")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST  # noqa: N815


HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8000"))), Stub).serve_forever()
