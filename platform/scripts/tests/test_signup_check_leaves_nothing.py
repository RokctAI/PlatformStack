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
"""The "Sign-up check" on the live hub leaves no made-up customer behind (agent queue item 575)."""
import http.server
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "pulsar_deploy_run.sh"


class LeavesNothing(unittest.TestCase):
    def test_it_asks_for_a_sign_up_only_without_a_plan(self):
        code = re.search(r"^signup-diag\)$.*?<<'PY'[^\n]*\n(.*?)^PY$", SCRIPT.read_text(), re.S | re.M).group(1)
        asked = []

        class Hub(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                out = b'{"message": {"alert": {"title": "Invalid Choice"}}}'
                self.send_response(417)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *args):
                pass

        hub = http.server.HTTPServer(("127.0.0.1", 0), Hub)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        self.addCleanup(hub.server_close)
        self.addCleanup(hub.shutdown)
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60,
                             env=dict(os.environ, PULSAR_PORT=str(hub.server_port), IGNITION_SIGNUP_TOKEN="made:up")).stdout
        self.assertIn("probe empty: HTTP 417 Invalid Choice", out)
        self.assertEqual([a["payload"] for a in asked if a.get("cmd") == "control:provision_new_tenant"], [{"plan": ""}])


if __name__ == "__main__":
    unittest.main()
