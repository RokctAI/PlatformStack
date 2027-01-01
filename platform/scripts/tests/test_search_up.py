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
"""The Sticks' own web search (scripts/search_up.sh, agent queue item 302): the engine is told to use it only once it
answers, a search that won't start never holds up a deploy, and nobody outside the engine's own network reaches it.
With ROKCT_SEARCH_DRILL=1 (search-check.yml) the real container is started and asked as well."""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

import yaml

PLATFORM = pathlib.Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((PLATFORM / "docker-compose.sticks-engine.yml").read_text())
SEARCH = COMPOSE["services"]["search"]
DEPLOY = (PLATFORM / "scripts/deploy_master_control_plane.sh").read_text()
WORD = "zebrafinchwarehouse"  # a word of a search, looked for afterwards

FAKE_DOCKER = r"""#!/bin/sh
echo "$*" >>"$FAKE/calls"
case "$*" in
  *" up "*) exit "$(cat "$FAKE/up" 2>/dev/null || echo 0)" ;;
  inspect*) cat "$FAKE/health" 2>/dev/null || echo healthy ;;
  exec*) cat "$FAKE/found" 2>/dev/null || echo 10; exit "$(cat "$FAKE/exec" 2>/dev/null || echo 0)" ;;
esac
"""


class Script(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.platform, self.fake = self.tmp / "platform", self.tmp / "fake"
        (self.platform / "scripts").mkdir(parents=True)
        self.fake.mkdir()
        shutil.copy(PLATFORM / "scripts/search_up.sh", self.platform / "scripts")
        (self.platform / "sticks-engine.env").write_text("STICKS_DB_PASSWORD=x\n")
        docker = self.tmp / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)

    def run_it(self):
        env = dict(os.environ, PATH=f"{self.tmp}:{os.environ['PATH']}", FAKE=str(self.fake), SEARCH_WAIT="1")
        done = subprocess.run(["bash", "scripts/search_up.sh"], cwd=self.platform, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.out = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, self.out)
        return (self.platform / "search.env").read_text()

    def test_the_engine_is_told_once_it_answers(self):
        self.assertEqual(self.run_it(), "WEB_PROVIDER=searxng,keyless\nWEB_SEARCH_URL=http://search:8080/search\n")
        secret = (self.platform / "sticks-engine.env").read_text()
        self.assertRegex(secret, r"STICKS_SEARCH_SECRET=[0-9a-f]{64}\n")
        self.assertNotIn(secret.split("SECRET=")[1].strip(), self.out)
        self.run_it()
        self.assertEqual((self.platform / "sticks-engine.env").read_text(), secret)
        # It never touches another service.
        for call in (self.fake / "calls").read_text().splitlines():
            if call.startswith("compose"):
                self.assertTrue(call.endswith(" search"), call)

    def test_a_search_that_fails_leaves_the_engine_as_it_was(self):
        for what, value in (("up", "1"), ("health", "unhealthy\n"), ("exec", "1"), ("found", "nonsense\n")):
            with self.subTest(fails=what):
                self.run_it()
                (self.fake / what).write_text(value)
                self.assertEqual(self.run_it(), "")
                self.assertIn("::warning title=Search::", self.out)
                (self.fake / what).unlink()

    def test_sources_that_give_nothing_for_a_moment_are_only_mentioned(self):
        (self.fake / "found").write_text("0\n")
        self.assertIn("WEB_PROVIDER=searxng", self.run_it())
        self.assertIn("::warning title=Search::", self.out)


class Settings(unittest.TestCase):
    def test_only_the_engine_reaches_it_and_it_keeps_nothing(self):
        self.assertNotIn("ports", SEARCH)
        self.assertEqual(SEARCH["networks"], ["default"])
        on_default = [n for n, s in COMPOSE["services"].items() if "default" in (s.get("networks") or ["default"])]
        self.assertEqual(sorted(on_default), ["model-gateway", "postgres", "search", "sticks-engine"])
        self.assertRegex(SEARCH["image"], r"^searxng/searxng@sha256:[0-9a-f]{64}$")
        self.assertEqual(SEARCH["logging"], {"driver": "none"})
        self.assertEqual(SEARCH["deploy"]["resources"]["limits"], {"memory": "288M", "cpus": "0.5", "pids": 128})
        self.assertEqual(SEARCH["volumes"], ["./scripts/search/settings.yml:/etc/searxng/settings.yml:ro"])

    def test_it_never_holds_up_the_engine(self):
        # Behind a profile: engine_switch.sh pulls and starts everything that has none.
        self.assertEqual(SEARCH["profiles"], ["search"])
        self.assertNotIn("depends_on", COMPOSE["services"]["sticks-engine"])
        self.assertIn({"path": "search.env", "required": False}, COMPOSE["services"]["sticks-engine"]["env_file"])
        line = next(x for x in DEPLOY.splitlines() if "bash scripts/search_up.sh" in x)
        self.assertIn("|| echo", line)
        self.assertLess(DEPLOY.index("bash scripts/engine_db_move.sh"), DEPLOY.index("bash scripts/search_up.sh"))
        self.assertLess(DEPLOY.index("bash scripts/search_up.sh"), DEPLOY.index("bash scripts/engine_switch.sh"))

    def test_its_settings(self):
        conf = yaml.safe_load((PLATFORM / "scripts/search/settings.yml").read_text())
        self.assertIn("json", conf["search"]["formats"])
        self.assertFalse(conf["general"]["debug"])
        self.assertNotIn("secret_key", conf["server"])


@unittest.skipUnless(os.environ.get("ROKCT_SEARCH_DRILL") == "1", "only on a throwaway machine with docker")
class RealContainer(unittest.TestCase):
    NET = "sticks-engine_default"

    @classmethod
    def setUpClass(cls):
        cls.tmp = pathlib.Path(tempfile.mkdtemp())
        shutil.copytree(PLATFORM / "scripts", cls.tmp / "scripts")
        shutil.copy(PLATFORM / "docker-compose.sticks-engine.yml", cls.tmp)
        (cls.tmp / "sticks-engine.env").write_text("STICKS_DB_PASSWORD=x\nSTICKS_GATEWAY_KEY=x\n")
        done = subprocess.run(["bash", "scripts/search_up.sh"], cwd=cls.tmp, capture_output=True, text=True, timeout=600)
        cls.out = done.stdout + done.stderr
        print(cls.out)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["docker", "rm", "-f", "rokct-search"], capture_output=True)

    @staticmethod
    def docker(*args, ok=True):
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)
        if ok and done.returncode:
            raise AssertionError(done.stdout + done.stderr)
        return done.stdout + done.stderr

    def ask(self, net, words):
        code = ("import json,sys,urllib.parse,urllib.request;"
                "d=json.load(urllib.request.urlopen('http://search:8080/search?'+urllib.parse.urlencode({'q':sys.argv[1],'format':'json'}),timeout=30));"
                "print(json.dumps([len(d['results']),[r['url'] for r in d['results'][:3]],d['unresponsive_engines']]))")
        return self.docker("run", "--rm", "--network", net, "--entrypoint", "python3", SEARCH["image"], "-c", code, words, ok=False)

    def test_1_it_starts_and_the_engine_is_told(self):
        self.assertEqual((self.tmp / "search.env").read_text(), "WEB_PROVIDER=searxng,keyless\nWEB_SEARCH_URL=http://search:8080/search\n", self.out)

    def test_2_it_answers_on_the_engines_network_only(self):
        for words in ("how to register on the Central Supplier Database South Africa", "South African Reserve Bank repo rate", "weather Polokwane"):
            found = json.loads(self.ask(self.NET, words).strip().splitlines()[-1])
            print("results:", found)
            if found[0]:
                break
        self.assertGreater(found[0], 0)
        self.assertEqual(self.docker("port", "rokct-search").strip(), "")
        self.docker("network", "create", "rokct_elsewhere")
        try:
            self.assertIn("Error", self.ask("rokct_elsewhere", "x"))
        finally:
            self.docker("network", "rm", "rokct_elsewhere")

    def test_3_no_search_words_are_kept(self):
        self.ask(self.NET, WORD)
        self.assertNotIn(WORD, self.docker("logs", "rokct-search", ok=False))
        kept = self.docker("exec", "rokct-search", "sh", "-c", f"grep -rl {WORD} /etc/searxng /var /tmp /usr/local/searxng 2>/dev/null; true")
        self.assertEqual(kept.strip(), "")

    def test_4_its_limits_hold(self):
        host = json.loads(self.docker("inspect", "rokct-search"))[0]["HostConfig"]
        self.assertEqual((host["Memory"], host["MemorySwap"], host["PidsLimit"], host["NanoCpus"]), (288 * 2**20, 288 * 2**20, 128, 500_000_000))
        self.assertEqual((host["CapDrop"], host["OomScoreAdj"], host["LogConfig"]["Type"]), (["ALL"], 1000, "none"))
        print("memory:", self.docker("stats", "--no-stream", "--format", "{{.MemUsage}}", "rokct-search").strip())

    def test_5_the_engine_file_leaves_it_alone(self):
        listed = subprocess.run(["docker", "compose", "-f", "docker-compose.sticks-engine.yml", "--env-file", "sticks-engine.env", "config", "--services"],
                                cwd=self.tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(sorted(listed.stdout.split()), ["model-gateway", "sticks-engine"], listed.stderr)


if __name__ == "__main__":
    unittest.main()
