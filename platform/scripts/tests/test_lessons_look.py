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
"""The look at Supacharge's lessons (scripts/lessons_look.sh, own-businesses-owner.yml; agent queue item 447): it only reads, says why
when it can't, and its public log never holds the pass, a file's name or address, or an error's text. GitHub and the hub are stand-ins."""
import contextlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.error
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "lessons_look.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]
PASS, NAME = "SECRET-PASS", "SECRET-NAME"


class Answer:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


class Look(unittest.TestCase):
    def setUp(self):
        self.job = {"__name__": "job"}
        exec(compile(SOURCE, "lessons-look", "exec"), self.job)  # noqa: S102  our own script
        self.conf, self.token, self.refused, self.asked = {}, PASS, None, []
        self.repos, self.beside, self.tags = ["RokctAI/lessons"], 404, ["voice-x", "stems-" + NAME, "lesson-" + NAME]
        self.blob, self.sound, self.breaks = b"abc", b"sound", None

    def get(self, url, headers=None, timeout=None):
        self.asked.append(url)
        if self.breaks:
            raise RuntimeError(PASS + url)
        if "/installation/repositories" in url:
            return Answer(200, {"repositories": [{"full_name": n} for n in self.repos]})
        if "/releases?" in url:
            return Answer(200, [{"tag_name": t} for t in self.tags])
        return Answer(self.beside, {})

    def go(self):
        fx = types.SimpleNamespace(conf=self.conf, requests=types.SimpleNamespace(get=self.get))

        def post_engine(path, body, post=None):
            self.assertEqual((path, body), ("/internal/lessons/pass", {}))
            with contextlib.suppress(urllib.error.HTTPError):
                post(None, timeout=1)

        def urlopen(req, timeout=None):
            raise urllib.error.HTTPError("x", 403, "x", {}, io.BytesIO(self.refused.encode()))
        libs = {
            "lessons_repo": types.SimpleNamespace(token=lambda: self.token),
            "voice": types.SimpleNamespace(_fetch_tree=lambda: [{"path": NAME, "sha": "1", "size": 3}, {"path": NAME, "sha": "2", "size": 9}],
                                           download_blob=lambda sha, size: {"1": self.blob}[sha]),
            "release_pipeline": types.SimpleNamespace(
                _headers=lambda: {"Authorization": PASS}, get_release_by_tag=lambda tag: {"stems-" + NAME: {}}[tag],
                assets_by_name=lambda release: {} if release is None else {"a": {"name": NAME + ".mp3", "id": 7, "size": 5}, "b": {"name": "x.json", "id": 8, "size": 1}},
                download_asset=lambda i: {7: self.sound}[i])}
        pulsar = types.ModuleType("pulsar")
        pulsar.sdk_fx_v16, pulsar.engine_registration = fx, types.SimpleNamespace(post_engine=post_engine)
        hub = {"pulsar": pulsar}
        for sdk in ("lms", "replay"):
            hub["pulsar_sdk_cmds_agent_%s_cmds" % sdk] = types.SimpleNamespace(_lib=libs.__getitem__)
        out = io.StringIO()
        with mock.patch.dict(sys.modules, hub), mock.patch("urllib.request.urlopen", urlopen), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = self.job["main"](lambda: None, lambda reg: contextlib.nullcontext())
        for hidden in (PASS, NAME, "http"):
            self.assertNotIn(hidden, out.getvalue())  # the log is public
        return rc, out.getvalue()

    def test_it_can(self):
        rc, said = self.go()
        self.assertEqual(rc, 0, said)
        self.assertNotIn(": no", said)
        self.assertEqual(said.count(": yes"), 7)
        self.assertIn("finished lessons there for pupils: 1\n", said)

    def test_why_there_is_no_pass(self):
        self.token = None
        for text, why in (("The hub's GitHub connection does not include the lessons. The owner adds that repo on GitHub.", "the lessons repo is not ticked on GitHub"),
                          ("The hub has not connected the GitHub account that holds the lessons", "the hub has not connected RokctAI"),
                          ("The hub's GitHub connection has ended. The owner connects it again.", "has to be connected again"),
                          (PASS, "the engine refused (HTTP 403)")):
            self.refused = text
            rc, said = self.go()
            self.assertEqual(rc, 1)
            self.assertIn(why, said)
            self.assertNotIn("finished", said)
        self.assertEqual(self.asked, [])

    def test_what_is_not_right_is_a_no(self):
        for name, value, line in (("repos", ["RokctAI/lessons", "RokctAI/" + NAME], "no other repo: no"), ("beside", 200, "stays closed: no"),
                                  ("sound", b"half", "opens, whole: no"), ("blob", b"", "one voice file opens, whole: no"),
                                  ("conf", {"github_personal_access_token": PASS}, "not a key of its own: no"), ("tags", ["voice-x"], "real lesson opens, whole: no")):
            with self.subTest(name):
                was = getattr(self, name)
                setattr(self, name, value)
                rc, said = self.go()
                self.assertEqual(rc, 1)
                self.assertIn(line, said)
                setattr(self, name, was)

    def test_a_fault_shows_its_kind_only(self):
        self.breaks = True
        self.assertEqual(self.go(), (1, "stopped (RuntimeError); nothing changed\n"))


class Script(unittest.TestCase):
    def run_it(self, *args, held=False):
        with tempfile.TemporaryDirectory() as tmp:
            t = pathlib.Path(tmp)
            (t / "docker").write_text("#!/usr/bin/env bash\ncat >/dev/null\necho \"docker $*\"\n")
            (t / "docker").chmod(0o755)
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], LESSONS_ROOT=tmp, LESSONS_LOCK=tmp + "/lock")
            cmd = ["bash", str(SCRIPT), *args]
            r = subprocess.run(["flock", tmp + "/lock", *cmd] if held else cmd, capture_output=True, text=True, env=env)
            return r.returncode, r.stdout

    def test_it_runs_in_the_hub_and_takes_nothing(self):
        rc, said = self.run_it()
        self.assertEqual(rc, 0)
        self.assertIn("-u pulsar", said)
        self.assertEqual(self.run_it("x"), (2, ""))

    def test_never_beside_an_update(self):
        self.assertEqual(self.run_it(held=True), (2, ""))

    def test_it_can_only_read(self):
        self.assertIn("default_transaction_read_only%3Don", SOURCE)
        for word in ("lessons_tree(", "ensure_", "INSERT", "UPDATE", "set_value", "new_doc"):
            self.assertNotIn(word, SOURCE)

    def test_the_workflow_offers_it(self):
        self.assertIn("lessons-look) file=lessons_look.sh ACTION= ;;", WORKFLOW)
        self.assertIn("github-look, lessons-look,", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
