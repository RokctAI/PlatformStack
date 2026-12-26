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
"""A changed AI key goes into the model gateway alone (scripts/load_ai_key.sh).

Runs the real script beside stand-ins for docker, curl and journalctl. `bad` in the state folder says which step fails:
provider (the new key is refused), up (the gateway never gets healthy with the new key), call (the call through it fails)."""
import os
import pathlib
import signal
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "load_ai_key.sh"
OLD, NEW = "old-key-0123456789abcdef", "new-key-0123456789abcdef"

DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >>"$FAKE/calls"
bad=$(cat "$FAKE/bad" 2>/dev/null)
live=$(cat "$FAKE/live")
case "$1" in
compose)
  case "$*" in *--dry-run*) echo " Container sticks-engine-model-gateway-1 $(cat "$FAKE/plan")"; exit 0 ;; esac
  sed -n 's/^GATEWAY_ANTHROPIC_KEY=//p' gateway.env >"$FAKE/live"; [ -e "$FAKE/also" ] && echo later >"$FAKE/hub"; true ;;
ps) echo x ;;
inspect) case "$*" in *Health*) echo healthy ;; *) printf '/hub %s\n/sticks-engine-model-gateway-1 %s\n' "$(cat "$FAKE/hub")" "$RANDOM" ;; esac ;;
exec)
  case "$*" in
  *printenv*) echo "$live" ;;
  *"command -v curl"*) [ "$bad" = tools ] || echo yes ;;
  *envsubst*) [ "$bad" = template ] || echo yes ;;
  *wget*) [ "$bad" != up ] || [ "$live" = old-key-0123456789abcdef ] ;;
  *) if [ -e "$FAKE/stop" ]; then kill -"$(cat "$FAKE/stop")" "$(cat "$FAKE/pid")"; rm "$FAKE/stop"; fi
    if [ "$bad" = call ]; then printf '{"error":{"message":"Your credit balance is too low %s"}}\n400' "$live"; else printf '{}\n200'; fi ;;
  esac ;;
esac
"""
CURL = r"""#!/usr/bin/env bash
echo "curl $*" >>"$FAKE/calls"
cat >"$FAKE/curl-stdin"
if [ "$(cat "$FAKE/bad" 2>/dev/null)" = provider ]; then printf '{"error":{}}\n401'; else printf '{}\n200'; fi
"""
JOURNAL = r"""#!/usr/bin/env bash
cat <<'L'
10.0.0.2 - - [26/Dec/2026:05:00:00 +0000] "POST /anthropic/v1/messages HTTP/1.1" 200 12 "-" "node" "-"
10.0.0.2 - - [26/Dec/2026:05:01:00 +0000] "POST /anthropic/v1/messages HTTP/1.1" 401 12 "-" "node" "-"
10.0.0.2 - - [26/Dec/2026:05:01:00 +0000] "POST /anthropic/v1/messages HTTP/1.1" 401 12 "-" "curl/8" "-"
2026/12/26 05:01:00 [warn] 30#30: *7 a request body is buffered, request: "POST /anthropic/v1/messages HTTP/1.1", host: "model-gateway:8080"
L
"""


class LoadKey(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.root = self.dir / "platform"
        self.root.mkdir()
        self.env = self.root / "gateway.env"
        self.env.write_text(f"GATEWAY_ANTHROPIC_KEY={OLD}\nGATEWAY_GROQ_KEY=groq\n")
        self.env.chmod(0o600)
        (self.dir / "live").write_text(OLD + "\n")
        (self.dir / "hub").write_text("earlier\n")
        (self.dir / "plan").write_text("Running \n")
        bin_ = self.dir / "bin"
        bin_.mkdir()
        for name, text in (("docker", DOCKER), ("curl", CURL), ("journalctl", JOURNAL)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)

    def run_it(self, mode, key=NEW, bad=""):
        (self.dir / "bad").write_text(bad)
        env = {**os.environ, "PATH": f"{self.dir}/bin:{os.environ['PATH']}", "FAKE": str(self.dir),
               "LOAD_KEY_ROOT": str(self.root), "LOAD_KEY_LOCK": str(self.dir / "lock"),
               "LOAD_KEY_SWITCH_STATE": str(self.dir / "switch"), "LOAD_KEY_WAIT": "0"}
        # Python ignores SIGPIPE and hands that on; the server's shell doesn't.
        r = subprocess.Popen(["bash", str(SCRIPT), mode], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, env=env, restore_signals=True)
        (self.dir / "pid").write_text(str(r.pid))
        out = r.communicate(key + "\n")[0]
        calls = (self.dir / "calls").read_text() if (self.dir / "calls").exists() else ""
        for secret in (OLD, NEW):
            self.assertNotIn(secret, out)
            self.assertNotIn(secret, calls)
        self.composed = "up -d --no-deps" in calls
        self.calls = calls
        return r.returncode, out

    def old_stands(self):
        self.assertIn(OLD, self.env.read_text())
        self.assertEqual((self.dir / "live").read_text().strip(), OLD)
        self.assertEqual([p.name for p in self.root.iterdir()], ["gateway.env"])

    def test_look_changes_nothing(self):
        rc, out = self.run_it("look")
        self.assertEqual(rc, 0, out)
        self.assertIn("another key than the gateway works with: yes", out)
        self.assertIn("1 worked, 1 with code 401\n", out)
        self.assertFalse(self.composed)
        self.old_stands()

    def test_load(self):
        rc, out = self.run_it("load")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.env.read_text(), f"GATEWAY_ANTHROPIC_KEY={NEW}\nGATEWAY_GROQ_KEY=groq\n")
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.dir / "live").read_text().strip(), NEW)
        self.assertEqual([p.name for p in self.root.iterdir()], ["gateway.env"])
        self.assertIn("Nothing else was restarted", out)
        self.assertIn("up -d --no-deps --pull never model-gateway\n", self.calls)

    def test_a_restart_beside_it_is_said(self):
        (self.dir / "also").touch()
        self.assertIn("another container started", self.run_it("load")[1])

    def test_a_refused_key_never_goes_in(self):
        rc, out = self.run_it("load", bad="provider")
        self.assertEqual(rc, 2, out)
        self.assertFalse(self.composed)
        self.old_stands()

    def test_the_old_key_comes_back(self):
        for bad, words in (("up", "did not come up with the new key"), ("call", "no credit on the account")):
            with self.subTest(bad):
                rc, out = self.run_it("load", bad=bad)
                self.assertEqual(rc, 1, out)
                self.assertIn(words, out)
                self.assertIn("The old key is back", out)
                self.old_stands()

    def test_the_same_key_restarts_nothing(self):
        rc, out = self.run_it("load", key=OLD)
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.composed)

    def test_a_key_the_gateway_has_not_read_yet_is_no_same_key(self):
        self.env.write_text(f"GATEWAY_ANTHROPIC_KEY={NEW}\n")  # an update that stopped after writing its settings
        rc, out = self.run_it("load")
        self.assertEqual(rc, 2, out)
        self.assertNotIn("already", out)

    def test_refused_when_more_would_change(self):
        for what in ("plan", "tools", "template", "copy"):
            with self.subTest(what):
                (self.dir / "plan").write_text("Recreate \n" if what == "plan" else "Running \n")
                copy = self.root / "gateway.env.before-key"
                if what == "copy":
                    copy.write_text("kept\n")
                self.assertEqual(self.run_it("load", bad=what if what in ("tools", "template") else "")[0], 2)
                self.assertFalse(self.composed)
                if what == "copy":
                    self.assertEqual(copy.read_text(), "kept\n")
                    copy.unlink()
                self.old_stands()

    def test_cut_off_halfway(self):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGPIPE):
            with self.subTest(sig):
                (self.dir / "stop").write_text(str(int(sig)))
                rc, out = self.run_it("load")
                self.assertNotEqual(rc, 0, out)
                self.old_stands()

    def test_never_beside_an_update(self):
        with open(self.dir / "lock", "w") as held:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX)
            rc, out = self.run_it("load")
        self.assertEqual(rc, 2)
        self.assertIn("an update is running", out)
        self.old_stands()

    def test_no_key_or_half_a_switch(self):
        self.assertEqual(self.run_it("load", key="")[0], 2)
        (self.dir / "switch").write_text("phase=running\n")
        self.assertEqual(self.run_it("load")[0], 2)
        self.old_stands()


if __name__ == "__main__":
    unittest.main()
