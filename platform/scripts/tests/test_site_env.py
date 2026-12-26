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
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import site_env  # noqa: E402

ENV = (
    "STICKS_NAME=Sticks\r\nSTICKS_IOS_PACKAGE_NAME=work.sticks.app\r\n"
    "SUPACHARGE_APP_NAME=Supacharge\r\nGOOGLE_MAPS_API_KEY=k\r\n"
    "##########END_FLUTTER##########\r\n"
    "# WebApp Native Public Endpoints\r\n"
    "NEXT_PUBLIC_DYNAMIC_LINK_IOS_BUNDLE_ID=${APP_IOS_PACKAGE_NAME}\r\n"
    "NEXT_PUBLIC_SITE_NAME=${APP_NAME}\r\n"
    "NEXT_PUBLIC_MAP_API_KEY=${GOOGLE_MAPS_API_KEY}\r\n"
    "NEXT_PUBLIC_WEBSITE_URL=${APP_SITE_URL}\r\n"
    "NEXT_PUBLIC_EMPTY=\r\n"
    "NEXT_PUBLIC_LEAK=${DB_ROOT_PASSWORD}\r\n"
    "##########END_NEXTJS##########\r\n"
    "DB_ROOT_PASSWORD=secret\r\n"
)


class SiteEnvTest(unittest.TestCase):
    def setUp(self):
        self.values, self.block = site_env.parse(ENV)

    def test_app_placeholders_follow_the_site(self):
        out = site_env.render({"name": "sticks", "app": "STICKS", "domains": ["usesticks.com"]}, self.values, self.block)
        self.assertIn("NEXT_PUBLIC_DYNAMIC_LINK_IOS_BUNDLE_ID=work.sticks.app\n", out)
        self.assertIn("NEXT_PUBLIC_SITE_NAME=Sticks\n", out)
        self.assertIn("NEXT_PUBLIC_WEBSITE_URL=https://usesticks.com\n", out)
        self.assertIn("NEXT_PUBLIC_MAP_API_KEY=k\n", out)

    def test_app_name_falls_back_to_app_app_name(self):
        out = site_env.render({"name": "supacharge", "app": "SUPACHARGE", "domains": ["supacharge.school"]}, self.values, self.block)
        self.assertIn("NEXT_PUBLIC_SITE_NAME=Supacharge\n", out)

    def test_empty_values_and_other_sections_are_left_out(self):
        out = site_env.render({"name": "hosting", "domains": ["cortexagency.co"]}, self.values, self.block)
        self.assertNotIn("DYNAMIC_LINK", out)
        self.assertNotIn("NEXT_PUBLIC_EMPTY", out)
        self.assertNotIn("DB_ROOT_PASSWORD", out)
        self.assertNotIn("NEXT_PUBLIC_LEAK", out)
        self.assertIn("NEXT_PUBLIC_WEBSITE_URL=https://cortexagency.co\n", out)

    def test_auth_base_url_is_set_per_site(self):
        out = site_env.render({"name": "hosting", "domains": ["cortexagency.co", "www.cortexagency.co"]}, self.values, self.block)
        self.assertIn("AUTH_URL=https://cortexagency.co\n", out)
        self.assertIn("NEXTAUTH_URL=https://cortexagency.co\n", out)
        self.assertNotIn("localhost", out)

    def test_auth_base_url_from_the_block_wins(self):
        block = self.block + [("AUTH_URL", "https://custom.example")]
        out = site_env.render({"name": "rokctai", "domains": ["rokct.ai"]}, self.values, block)
        self.assertEqual([l for l in out.splitlines() if l.startswith("AUTH_URL=")], ["AUTH_URL=https://custom.example"])
        self.assertIn("AUTH_URL=https://custom.example\n", out)
        self.assertIn("NEXTAUTH_URL=https://rokct.ai\n", out)


SWITCH_LINE = "  filled in: emails {}, card payments {}, bank account to pay into {}, PayShap {}, Capitec QR code {}"
ALL_FILLED = [
    "SMTP_USER=made-up-smtp-user-1",
    "SMTP_PASS=made-up-smtp-pass-1",
    "PAYFAST_MERCHANT_ID=made-up-merchant-1",
    "PAYFAST_MERCHANT_KEY=made-up-merchant-key-1",
    "STUDIO_BANK_ACCOUNT=made-up-bank-1",
    "STUDIO_PAYSHAP_ID=made-up-payshap-1",
    "STUDIO_CAPITEC_QR_URL=https://made-up.example/qr-1",
]


def production(block=(), flutter=()):
    lines = [*flutter, "##########END_FLUTTER##########", "# WebApp Native Public Endpoints", *block,
             "##########END_NEXTJS##########", "DB_ROOT_PASSWORD=made-up-db-pass-1"]
    return ("\r\n".join(lines) + "\r\n").encode()


def site(name, **extra):
    return {"name": name, "domains": [name + ".example"], **extra}


class SwitchesTest(unittest.TestCase):
    def run_main(self, sites, text):
        """Run site_env.main on a made-up production.env; return (printed text, {file name: file text})."""
        with tempfile.TemporaryDirectory() as tmp:
            prod = Path(tmp) / "production.env"
            prod.write_bytes(text)
            out = Path(tmp) / "out"
            buf = io.StringIO()
            with mock.patch.object(site_env.sites_mod, "load", return_value=sites), contextlib.redirect_stdout(buf):
                site_env.main(["site_env.py", str(prod), str(out)])
            files = {p.name: p.read_text() for p in out.iterdir()}
            return buf.getvalue(), files

    def test_all_switches_filled_in(self):
        out, _ = self.run_main([site("made-up-site-1", app="MADEUP")], production(ALL_FILLED))
        self.assertIn(SWITCH_LINE.format("yes", "yes", "yes", "yes", "yes") + "\n", out)

    def test_nothing_filled_in(self):
        block = [line.split("=")[0] + "=" for line in ALL_FILLED]
        out, _ = self.run_main([site("made-up-site-2")], production(block))
        self.assertIn(SWITCH_LINE.format("no", "no", "no", "no", "no") + "\n", out)

    def test_half_a_card_pair_is_no(self):
        halves = {
            "merchant id without key": ["PAYFAST_MERCHANT_ID=made-up-merchant-1"],
            "key without merchant id": ["PAYFAST_MERCHANT_KEY=made-up-merchant-key-1"],
            "merchant id and empty key": ["PAYFAST_MERCHANT_ID=made-up-merchant-1", "PAYFAST_MERCHANT_KEY="],
            "merchant id and key of spaces": ["PAYFAST_MERCHANT_ID=made-up-merchant-1", "PAYFAST_MERCHANT_KEY=   "],
        }
        for label, block in halves.items():
            with self.subTest(label):
                out, _ = self.run_main([site("made-up-site-3")], production(block))
                self.assertIn("card payments no,", out)
                self.assertNotIn("card payments yes", out)

    def test_mail_site_says_emails_yes_and_the_next_does_not(self):
        sites = [site("made-up-mail-1", mail=True), site("made-up-plain-1")]
        out, files = self.run_main(sites, production())
        filled = [l for l in out.splitlines() if "filled in" in l]
        self.assertEqual(len(filled), 2)
        self.assertTrue(filled[0].startswith("  filled in: emails yes, card payments no,"), filled[0])
        self.assertTrue(filled[1].startswith("  filled in: emails no, card payments no,"), filled[1])
        self.assertNotIn("SMTP_USER", files["made-up-mail-1.env"])

    def test_no_value_is_printed(self):
        flutter = ["GOOGLE_MAPS_API_KEY=made-up-maps-key-1", "MADEUP_NAME=made-up-name-1"]
        block = ALL_FILLED + ["NEXT_PUBLIC_MAP_API_KEY=${GOOGLE_MAPS_API_KEY}", "NEXT_PUBLIC_SITE_NAME=${APP_NAME}"]
        values = ["made-up-smtp-user-1", "made-up-smtp-pass-1", "made-up-merchant-1", "made-up-merchant-key-1",
                  "made-up-bank-1", "made-up-payshap-1", "https://made-up.example/qr-1", "made-up-maps-key-1",
                  "made-up-name-1", "made-up-db-pass-1"]
        out, files = self.run_main([site("made-up-site-5", app="MADEUP")], production(block, flutter))
        for v in values:
            self.assertNotIn(v, out)
        env = files["made-up-site-5.env"]
        self.assertIn("SMTP_PASS=made-up-smtp-pass-1\n", env)
        self.assertIn("NEXT_PUBLIC_MAP_API_KEY=made-up-maps-key-1\n", env)
        self.assertIn("NEXT_PUBLIC_SITE_NAME=made-up-name-1\n", env)

    def test_static_site_has_no_filled_in_line_but_still_gets_its_env_file(self):
        out, files = self.run_main([site("made-up-static-1", static=True)],
                                   production(["NEXT_PUBLIC_NOTE=made-up-static-value-1"]))
        self.assertNotIn("filled in", out)
        self.assertIn("made-up-static-1: ", out)
        self.assertIn("NEXT_PUBLIC_NOTE=made-up-static-value-1\n", files["made-up-static-1.env"])


if __name__ == "__main__":
    unittest.main()
