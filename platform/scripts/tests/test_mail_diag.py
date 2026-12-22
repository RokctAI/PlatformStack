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
"""mail_diag.py: counts our own mail apart from mail we pass on, names Gmail's reason, and prints nothing private."""
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mail_diag  # noqa: E402

OFF = ("%s 1tA%s == %s R=dnslookup T=remote_smtp_dkim defer (-46) H=gmail-smtp-in.l.google.com [142.250.1.27]: SMTP error "
       "from remote mail server after end of data: 421-4.7.28 Gmail has detected an unusual rate of unsolicited mail\\n"
       "421-4.7.28 originating from your %s. To protect our users\\n421 4.7.28 from spam x-20 - gsmtp")
LOG = """2026-12-22 10:00:01 1tAaaa-000000001-AAAA unable to open file for reading: /etc/exim4/dkim/juvo.app/mail.private
2026-12-22 10:30:01 1tAaaa-000000001-AAAA unable to open file for reading: /etc/exim4/dkim/juvo.app/mail.private
2026-12-22 10:00:00 1tAaaa-000000001-AAAA <= hello@juvo.app H=(hub) [172.18.0.5] P=esmtpsa X=TLS A=plain_server:hello@juvo.app S=900 id=a
{own_off}
2026-12-22 10:32:10 1tAaaa-000000001-AAAA => secret.person@gmail.com R=dnslookup T=remote_smtp_dkim H=gmail-smtp-in.l.google.com [142.250.1.27] C="250 ok"
2026-12-22 10:32:10 1tAaaa-000000001-AAAA Completed
2026-12-22 11:00:00 1tAbbb-000000001-AAAA <= hello@juvo.app H=(hub) [172.18.0.5] P=esmtpsa A=plain_server:hello@juvo.app S=900
2026-12-22 11:00:02 1tAbbb-000000001-AAAA => boss@company.example R=dnslookup T=remote_smtp_dkim H=aspmx.l.google.com [142.250.1.27] C="250 ok"
2026-12-22 11:00:02 1tAbbb-000000001-AAAA Completed
2026-12-22 11:10:00 1tAccc-000000001-AAAA <= junk@spammy.example H=x [203.0.113.9] P=esmtp S=5000
{fwd_off}
{fwd_off2}
2026-12-22 11:20:00 1tAddd-000000001-AAAA == me@gmail.com <x@juvo.app> R=dnslookup T=remote_smtp_dkim defer (-54): retry time not reached for any host for 'gmail.com'
2026-12-22 11:30:00 1tAeee-000000001-AAAA <= hello@juvo.app H=(hub) [172.18.0.5] P=esmtpsa A=plain_server:hello@juvo.app S=900
2026-12-22 11:30:01 1tAeee-000000001-AAAA => somebody@outlook.example R=dnslookup T=remote_smtp_dkim H=mx.outlook.example [198.51.100.1]
""".format(own_off=OFF % ("2026-12-22 10:00:01", "aaa-000000001-AAAA", "secret.person@gmail.com", "IP address [57.129.12.232 19]"),
           fwd_off=OFF % ("2026-12-22 11:10:01", "ccc-000000001-AAAA", "me@gmail.com <x@juvo.app>", "SPF domain [juvo.app 36]"),
           fwd_off2=OFF % ("2026-12-22 11:40:01", "ccc-000000001-AAAA", "me@gmail.com <x@juvo.app>", "SPF domain [juvo.app 36]"))


class MailDiag(unittest.TestCase):
    def setUp(self):
        self.out = subprocess.run([sys.executable, str(ROOT / "mail_diag.py")], input=LOG, capture_output=True, text=True,
                                  check=True).stdout

    def test_own_mail_is_counted_apart(self):
        self.assertIn("our own mail to Gmail: 2 mails, 2 delivered, 1 put off at least once, 1 tries put off, 0 refused, 0 waiting", self.out)
        self.assertIn("our own mail, how long it took: 1 within a minute, 0 within 15 minutes, 1 later; middle 966 s, longest 1930 s", self.out)
        self.assertIn("our own mail, Gmail's reason: our server's address, 1 times", self.out)

    def test_mail_we_pass_on(self):
        self.assertIn("mail we pass on to Gmail: 1 mails, 0 delivered, 1 put off at least once, 2 tries put off, 0 refused, 1 waiting", self.out)
        self.assertIn("mail we pass on, Gmail's reason: our domain, SPF juvo.app, 2 times", self.out)

    def test_unsigned_mails_are_counted_once_each(self):
        self.assertIn("mails sent without our signature, key not readable: 1\n", self.out)

    def test_nothing_private_is_printed(self):
        for word in ("@", "secret", "company", "spammy", "57.129", "google.com", "1tA"):
            self.assertNotIn(word, self.out)

    def test_reasons(self):
        for text, want in (("421-4.7.28 unsolicited mail originating\\n421-4.7.28 from your DKIM domain [usesticks.com 36]", "our domain, DKIM usesticks.com"),
                           ("DKIM domain [somebody.example 36]", "our domain, DKIM"),
                           ("550-5.7.26 Your email has been blocked because the sender is\\n550-5.7.26 unauthenticated", "no proof of the sender"),
                           ("450 something new", "other")):
            self.assertEqual(mail_diag.reason(text), want)


if __name__ == "__main__":
    unittest.main()
