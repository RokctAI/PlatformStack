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
"""Memory on the Master server (7.75 GB): every container has a limit, the services that must stay up fit in the
machine even at their limits, and when the whole server runs out the kernel stops websites and OCR before the hub,
the engine and Postgres (memory fit, 19 Dec). No YAML library: CI's python has none."""
import re
import unittest
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[2]
HOST_MIB = 7936  # 7.75 GiB on the Master server (stability check 12 Dec)
HOST_RESERVE_MIB = 1024  # kernel, dockerd, sshd, the server agent and some page cache for Postgres
KEPT = ("db", "app", "app-worker", "app-scheduler", "ingress", "hub-mail", "sticks-engine", "model-gateway")
FIRST_TO_GO = ("redis", "juvo-shell", "ocr")


def services(name):
    """{service: {"memory": MiB or None, "oom": int or None, "profiles": str}} of one compose file."""
    out, cur, in_services = {}, None, False
    for line in (PLATFORM / name).read_text().splitlines():
        if re.match(r"^\S", line):
            in_services = line.startswith("services:")
            cur = None
            continue
        if not in_services:
            continue
        m = re.match(r"^  ([a-z0-9-]+):\s*$", line)
        if m:
            cur = out.setdefault(m.group(1), {"memory": None, "oom": None, "profiles": ""})
            continue
        if cur is None:
            continue
        m = re.match(r"^\s+memory:\s*(\d+)([mMgG])", line)
        if m and cur["memory"] is None:
            cur["memory"] = int(m.group(1)) * (1024 if m.group(2) in "gG" else 1)
        m = re.match(r"^    oom_score_adj:\s*(-?\d+)", line)
        if m:
            cur["oom"] = int(m.group(1))
        m = re.match(r"^    profiles:\s*(.*)", line)
        if m:
            cur["profiles"] = m.group(1)
    return out


def master():
    """Every container the Master server runs: the hub stack with its sites, and the engine stack (not its old-db)."""
    all_ = {**services("docker-compose.yml"), **services("docker-compose.sites.yml")}
    all_.update({k: v for k, v in services("docker-compose.sticks-engine.yml").items() if "old-db" not in v["profiles"]})
    return all_


class MemoryFit(unittest.TestCase):
    def test_every_container_has_a_memory_limit(self):
        missing = [n for n, s in master().items() if s["memory"] is None]
        self.assertEqual(missing, [])

    def test_the_services_that_must_stay_up_fit_the_machine_at_their_limits(self):
        s = master()
        for n in KEPT:
            self.assertIn(n, s)
        kept = sum(s[n]["memory"] for n in KEPT)
        self.assertLessEqual(kept, HOST_MIB - HOST_RESERVE_MIB, "kept set is %d MiB" % kept)

    def test_postgres_goes_last_then_hub_and_engine_websites_and_ocr_first(self):
        s = master()
        db = s["db"]["oom"]
        self.assertEqual(db, -900)
        for n in ("app", "app-worker", "app-scheduler", "ingress", "sticks-engine", "model-gateway"):
            self.assertIsNotNone(s[n]["oom"], n)
            self.assertLess(db, s[n]["oom"], n)
            self.assertLess(s[n]["oom"], 0, n)
        sites = [n for n in s if n.startswith("site-")]
        self.assertTrue(sites)
        for n in sites + list(FIRST_TO_GO):
            self.assertGreater(s[n]["oom"] or 0, 0, n)
            self.assertLessEqual(s[n]["oom"], 1000, n)

    def test_mail_is_left_as_it_is(self):
        # Changing hub-mail's config recreates it and takes email down (Ray 2026-12-12: such a deploy needs his yes).
        self.assertIsNone(services("docker-compose.yml")["hub-mail"]["oom"])

    def test_sites_generator_writes_the_priority(self):
        self.assertIn('"    oom_score_adj: 500"', (PLATFORM / "scripts" / "sites.py").read_text())


if __name__ == "__main__":
    unittest.main()
