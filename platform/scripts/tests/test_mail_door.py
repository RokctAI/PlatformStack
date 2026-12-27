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
"""The mail server sees every sender's own address: its doors are open over IPv4 only, and the Mail check counts who came
in without one (agent queue item 555). The real thing is tried by platform/mail/tests/test_mail_door_live.py."""
import pathlib
import sys
import unittest

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_one_update_at_a_time import ROOT, Server  # noqa: E402

FAKE_DOCKER = r"""#!/usr/bin/env bash
case "$*" in
"compose ps -aq hub-mail") echo mail123 ;;
*Gateway*) echo "172.18.0.1 " ;;
*State.Running*) echo true ;;
"exec mail123 sh -c cat /var/log"*) cat "$FAKE/mainlog" ;;
esac
"""
LOG = """\
2026-12-27 01:00:01 1a-1-1 <= a@one.test H=one.test [203.0.113.7] P=esmtps S=900
2026-12-27 01:00:02 1a-1-2 <= b@two.test H=two.test [172.18.0.1] P=esmtps S=900
2026-12-27 01:00:03 1a-1-3 <= hello@juvo.app H=(hub) [172.18.0.9] P=esmtpsa A=plain_server:hello@juvo.app S=900
2026-12-27 01:00:04 1a-1-4 <= c@two.test H=two.test [172.18.0.10] P=esmtps S=900
2026-12-27 01:00:05 plain_server authenticator failed for (x) [172.18.0.1]: 535 Incorrect authentication data (set_id=secret-name)
2026-12-27 01:00:06 login_server authenticator failed for (x) [172.18.0.1]: 535 Incorrect authentication data (set_id=secret-name)
2026-12-27 01:00:07 plain_server authenticator failed for (x) [203.0.113.7]: 535 Incorrect authentication data (set_id=secret-name)
"""


class Doors(unittest.TestCase):
    def test_the_mail_servers_doors_are_open_over_ipv4_only(self):
        mail = yaml.safe_load((ROOT / "platform/docker-compose.yml").read_text())["services"]["hub-mail"]
        self.assertEqual(mail["ports"], ["0.0.0.0:25:25", "0.0.0.0:587:587"])


class MailCheck(Server):
    def test_it_counts_who_came_in_without_an_address_and_names_nobody(self):
        self.put("docker", FAKE_DOCKER)
        (self.fake / "mainlog").write_text(LOG)
        rc, out = self.do("mail-diag")
        self.assertEqual(rc, 0, out)
        self.assertIn("came in without an address of their own: mails=1 failed sign-ins=2\n", out)
        for name in ("secret-name", "two.test", "172.18.0", "203.0.113"):
            self.assertNotIn(name, out)


del Server  # its own tests run in their own file


if __name__ == "__main__":
    unittest.main()
