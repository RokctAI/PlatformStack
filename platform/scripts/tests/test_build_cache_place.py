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


# The layers of our images and the finished engine are kept beside the images, in their own packages, and nowhere else.
import re
import unittest
from pathlib import Path

import yaml

WORKFLOWS = sorted((Path(__file__).resolve().parents[3] / ".github" / "workflows").glob("*.yml"))
PRIVATE = "ghcr.io/rokctai/occultation/"
# What may stand in the Actions cache: the public half of the server's ssh key, nothing of ours.
CACHE_OK = {".vps-known-hosts"}


def steps(path):
    for job in ((yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}).get("jobs") or {}).values():
        yield from job.get("steps") or []


class BuildCachePlace(unittest.TestCase):
    def test_no_image_layer_goes_to_the_actions_cache(self):
        for path in WORKFLOWS:
            self.assertIsNone(re.search(r"type=gha", path.read_text(encoding="utf-8")), path.name)

    def test_every_layer_cache_is_the_images_own_package(self):
        seen = 0
        for path in WORKFLOWS:
            for step in steps(path):
                with_ = step.get("with") or {}
                if "cache-to" not in with_:
                    continue
                seen += 1
                package = re.match(re.escape(PRIVATE) + r"([\w-]+):latest", with_["tags"].strip()).group(1)
                ref = f"type=registry,ref={PRIVATE}{package}:buildcache"
                self.assertEqual(with_["cache-from"], ref, step["name"])
                self.assertTrue(with_["cache-to"].startswith(ref + ",mode=max"), step["name"])
        self.assertGreaterEqual(seen, 6)

    def test_the_actions_cache_and_build_files_hold_nothing_of_ours(self):
        for path in WORKFLOWS:
            for step in steps(path):
                uses = str(step.get("uses", ""))
                self.assertNotIn("upload-artifact", uses, f"{path.name}: {step.get('name')}")
                if uses.startswith("actions/cache"):
                    self.assertLessEqual(set(step["with"]["path"].split()), CACHE_OK, f"{path.name}: {step.get('name')}")

    def test_the_kept_engine_is_in_a_package(self):
        text = next(p for p in WORKFLOWS if p.name == "build.yml").read_text(encoding="utf-8")
        for image in re.findall(r"kept=(\S+)", text):
            self.assertTrue(image.startswith(PRIVATE), image)

    def test_the_release_and_its_check_build_the_same_engine(self):
        """A merge once left the older version in the one of them that goes live, with no clash to see."""
        pins = {p.name: set(re.findall(r"STICKS_SERVER_REF: ([0-9a-f]{40})", p.read_text(encoding="utf-8"))) for p in WORKFLOWS}
        self.assertEqual(len(pins["build.yml"]), 1)
        self.assertEqual(pins["build.yml"], pins["pulsar-images-check.yml"])


if __name__ == "__main__":
    unittest.main()
