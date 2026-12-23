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

"""signin_smoke.py: names the broken step and the server's reason, passes a full sign-in."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import signin_smoke as s  # noqa: E402


def fake(replies):
    calls = []

    def post(url, body, headers=None):
        calls.append(url)
        for suffix, reply in replies.items():
            if url.endswith(suffix):
                return reply
        return 404, {"error": "not found"}
    post.calls = calls
    return post


OK = {"/api/method/login": (200, {"data": {"token": "pt"}}),
      "rokct.platform.api": (200, {"message": {"token": "et"}}),
      "/internal/pulsar/sign-in": (200, {"token": "s"})}


class Smoke(unittest.TestCase):
    def test_full_sign_in_passes(self):
        post = fake(OK)
        self.assertIn("all OK", s.run("https://hub.example/", "a@x", "pw", post=post))
        self.assertEqual(post.calls[-1], "https://hub.example/sticks-engine/internal/pulsar/sign-in")

    def test_each_step_is_named_with_the_reason(self):
        for step, key, reply in (("login", "/api/method/login", (401, {"error": "invalid login"})),
                                 ("engine_token", "rokct.platform.api", (503, {"error": "not set up for Sticks"})),
                                 ("engine_sign_in", "/internal/pulsar/sign-in", (401, {"message": "bad signature"}))):
            with self.assertRaises(s.Failed) as c:
                s.run("https://hub.example", "a@x", "pw", post=fake(dict(OK, **{key: reply})))
            self.assertEqual(c.exception.step, step)
            self.assertEqual(c.exception.status, reply[0])
            self.assertNotEqual(c.exception.why, "no reason in the reply")

    def test_two_factor_challenge_stops_after_login(self):
        post = fake({"/api/method/login": (200, {"tmp_id": "x", "verification": {"method": "Email"}})})
        self.assertIn("two-factor", s.run("https://hub.example", "a@x", "pw", post=post))
        self.assertEqual(len(post.calls), 2)  # which mode, then the login

    BUSINESS = {"/api/method/api.platform.hub": (200, {"message": {"site": "https://sp.example"}}), "/api/method/login": (401, {"error": "invalid login"}),
                "/internal/pulsar/sign-in": (401, {"error": "malformed"})}

    def test_business_mode_never_signs_in_as_the_administrator(self):
        # The first right password there shows the two-factor setup key, once: it belongs to the person.
        sent = []
        answers = fake(self.BUSINESS)

        def post(url, body, headers=None):
            sent.append((url, body, headers))
            return answers(url, body, headers)
        self.assertIn("business mode", s.run("https://hub.example", "owner@example.org", "pw-1", post=post))
        self.assertNotIn("owner@example.org", str(sent))
        self.assertNotIn("pw-1", str(sent))
        self.assertEqual([u for u, _, _ in sent], ["https://hub.example/api/method/api.platform.hub", "https://hub.example/api/method/login",
                                                   "https://sp.example/api/method/login", "https://hub.example/sticks-engine/internal/pulsar/sign-in"])

    def test_business_mode_names_the_address_that_broke(self):
        for step, key, reply in (("platform_login", "https://hub.example/api/method/login", (502, {})),
                                 ("sticks_platforms_login", "https://sp.example/api/method/login", (404, {"error": "unknown site"})),
                                 ("engine_sign_in", "/internal/pulsar/sign-in", (503, {"error": "moving"})),
                                 ("hub_address", "/api/method/api.platform.hub", (200, {"message": {"site": "https://evil/path"}}))):
            with self.assertRaises(s.Failed) as c:
                s.run("https://hub.example", "a@x", "pw", post=fake({key: reply, **{k: v for k, v in self.BUSINESS.items() if k != key}}))
            self.assertEqual(c.exception.step, step)

    def test_a_hub_that_does_not_answer_is_never_signed_in_to(self):
        # It may be in business mode: a real sign-in then would use up the setup key.
        for status in (0, 502):
            post = fake({"/api/method/api.platform.hub": (status, {})})
            with self.assertRaises(s.Failed) as c:
                s.run("https://hub.example", "a@x", "pw", post=post)
            self.assertEqual(c.exception.step, "hub")
            self.assertEqual(len(post.calls), 1)

    def test_env_file_is_read_and_missing_values_fail(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            f.write('ADMIN_EMAIL="a@x"\r\nADMIN_PASSWORD=p=w\n# c\n')
        self.addCleanup(os.unlink, f.name)
        self.assertEqual(s.read_env(f.name), {"ADMIN_EMAIL": "a@x", "ADMIN_PASSWORD": "p=w"})
        self.assertEqual(s.main(["--env-file", f.name]), 1)  # no PLATFORM_DOMAIN


if __name__ == "__main__":
    unittest.main()
