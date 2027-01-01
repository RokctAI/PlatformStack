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
"""One update at a time on the server (agent queue item 707).

On 2026-12-23 a website's update and the hub's replaced the same container at the same moment, and one of them failed.
Runs the real pulsar_deploy_run.sh on a made-up server (its paths moved to a temporary folder, a stand-in `docker` that
fails like Docker does when two work on the same container), and the same with real Docker where there is one.
"""
import io
import os
import pathlib
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "platform/scripts"
WRAPPER = (SCRIPTS / "pulsar_deploy_run.sh").read_text()
DEPLOY = (SCRIPTS / "deploy_master_control_plane.sh").read_text()

# Every `up` takes a moment; another `up` meanwhile gets Docker's own answer to a name that is taken.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$(date +%s.%N) $*" >>"$FAKE/calls.log"
case "$*" in
*"config --services"*) printf 'app\nsite-one\nsite-two\n' ;;
"ps -aq" | "inspect -f {{.Image}} app") echo app ;; # one container, for the clean-up: with none it removes no image
*" up "*)
  if [ -e "$FAKE/hang" ]; then
    rm "$FAKE/hang"
    (trap '' TERM; for _ in $(seq 600); do sleep 0.1; done) &
    echo $! >"$FAKE/straggler"
    sleep 60
  fi
  mkdir "$FAKE/busy" 2>/dev/null || {
    echo 'Error response from daemon: Conflict. The container name is already in use' >&2
    exit 1
  }
  sleep "$(cat "$FAKE/takes")"
  rmdir "$FAKE/busy"
  echo "${@: -1}" >>"$FAKE/up.log"
  ;;
esac
exit 0
"""
CONTROL_PLANE = 'echo "hub starts"; docker compose up -d app && echo "hub done"\n'


def tgz(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


class Server(unittest.TestCase):
    """A made-up server in a temporary folder."""

    control_plane = CONTROL_PLANE

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.fake, self.bin, self.root = self.tmp / "fake", self.tmp / "bin", self.tmp / "platform"
        for d in (self.fake, self.bin, self.root / "sites"):
            d.mkdir(parents=True)
        (self.fake / "takes").write_text("1")
        self.lock, self.turns, self.log = self.tmp / "deploy.lock", self.tmp / "turns", self.tmp / "updates.log"
        (self.tmp / "control-plane.sh").write_text(self.control_plane)
        text = WRAPPER
        for name, value in {
            "export PATH": f"{self.bin}:{os.environ['PATH']}", "WRAPPER": self.tmp / "run",
            "CONTROL_PLANE": self.tmp / "control-plane.sh", "ROOT_DIR": self.root, "LOCK": self.lock,
            "TURNS": self.turns, "UPDATE_LOG": self.log, "SWITCH_STATE": self.tmp / "switch-state"}.items():
            text, n = re.subn(rf"^{name}=\S+", f"{name}={value}", text, count=1, flags=re.M)
            self.assertEqual(n, 1, name)
        self.run_sh = self.tmp / "run"
        self.run_sh.write_text(text.replace("  sleep 8\n", ""))  # the wait before the page cache is emptied
        self.put("docker", FAKE_DOCKER)
        self.put("id", "#!/bin/sh\necho 0\n")
        self.run_sh.chmod(0o755)
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.tmp), "FAKE": str(self.fake), "ROKCT_WAIT_SAYS": "1"}

    def put(self, name, text):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def start(self, *args, stdin=b"\n", **env):
        p = subprocess.Popen([str(self.run_sh), *args], env={**self.env, **env}, cwd=self.tmp, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        p.stdin.write(stdin)
        p.stdin.close()
        self.addCleanup(self.end, p)
        return p

    @staticmethod
    def end(p):
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        p.stdout.close()

    def finish(self, p, timeout=60):
        with p.stdout:
            out = p.stdout.read().decode()
        return p.wait(timeout), out

    def do(self, *args, **kw):
        return self.finish(self.start(*args, **kw))

    def ups(self):
        f = self.fake / "up.log"
        return f.read_text().split() if f.exists() else []

    def until(self, check, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            if check():
                return
            time.sleep(0.05)
        self.fail("it did not happen in time")


# These start, replace or remove no container and write no file that an update reads, so they never wait. The firewall's
# have a safety catch that must never wait; backup-now's backup takes its turn itself; the one-site switch takes the lock itself.
NEVER_WAIT = {"version", "prepare-static", "is-new", "signup-diag", "test-customers-count", "own-businesses-look", "coupon-ends-look", "own-teams-look", "night-summaries-look", "hub-check", "write-ghcr-env",
              "mail-diag", "mail-dkim",
              "one-site-rehearsal", "one-site-rehearsal-clean", "one-site-check", "one-site-status", "one-site-switch",
              "one-site-back", "server-check", "backup-check", "room-check", "backup-now", "firewall-on", "firewall-keep", "firewall-start", "firewall-refresh",
              "firewall-off", "doors-state", "guess-block-look", "guess-block-on", "guess-block-off",
              "fresh-look", "fresh-start", "fresh-settle", "fresh-back", "fresh-clear-old",  # fresh_start.sh holds the lock itself
              "rest-look", "server-rest", "server-wake"}  # and so does backup/rest.sh


class EveryAction(unittest.TestCase):
    def test_every_action_takes_its_turn_or_is_known_to_change_nothing(self):
        body = WRAPPER[WRAPPER.index('\ncase "$action" in\n', WRAPPER.index("purge_site_cache() {")):]
        actions = {a for line in re.findall(r"^([a-z][a-z0-9 |-]*)\)$", body, re.M) for a in line.split(" | ")}
        turns = WRAPPER[WRAPPER.index("turn_of() {"):WRAPPER.index("whose_turn() {")]
        waits = {a for line in re.findall(r"^  ([a-z][a-z0-9 |-]*)\) who=", turns, re.M) for a in line.split(" | ")}
        self.assertIn("control-plane", actions & waits)
        self.assertEqual(waits - actions, set())
        self.assertEqual(actions - waits - NEVER_WAIT, set(), "say in turn_of() how long a new action may take, or add it to NEVER_WAIT")

    def test_no_action_takes_the_lock_a_second_time(self):
        """take_turn holds it already, so an action that asks for it again would wait for itself."""
        self.assertEqual(WRAPPER.count("rokct-deploy.lock"), 1)

    def test_a_waiter_waits_longer_than_any_update_may_take(self):
        limits = [int(n) for n in re.findall(r"limit=(\d+)", WRAPPER)]
        self.assertGreater(int(re.search(r"ROKCT_WAIT_MAX:-(\d+)", WRAPPER)[1]), max(limits))


class TwoAtOnce(Server):
    def test_without_the_lock_they_trip_over_each_other(self):
        """What happened on 2026-12-23, so that this test can fail."""
        both = [self.start("control-plane", "me", ROKCT_TURN="held"), self.start("site-up", "one", "me", ROKCT_TURN="held")]
        ends = [self.finish(p) for p in both]
        self.assertIn("already in use", "".join(out for _, out in ends))
        self.assertNotEqual([rc for rc, _ in ends], [0, 0])

    def test_a_website_and_the_hub_both_end_well(self):
        for first, second in (("control-plane", "site-up"), ("site-up", "control-plane")):
            args = {"control-plane": ("control-plane", "me"), "site-up": ("site-up", "one", "me")}
            both = [self.start(*args[first]), self.start(*args[second])]
            ends = [self.finish(p) for p in both]
            self.assertEqual([rc for rc, _ in ends], [0, 0], ends)
            waited = [out for _, out in ends if "waits for" in out]
            self.assertEqual(len(waited), 1, ends)
            self.assertRegex(waited[0], r"One update at a time: the (hub update waits for the update of website one|"
                                        r"update of website one waits for the hub update), at work for 0 minutes")
            self.assertRegex(waited[0], r"has its turn after \d+ seconds")
        self.assertEqual(sorted(self.ups()), ["app", "app", "site-one", "site-one"])

    def test_every_website_at_once(self):
        (self.fake / "takes").write_text("0.2")
        names = ["one", "two", "three", "four", "five", "six", "seven", "eight"]
        ends = [self.finish(p) for p in [self.start("site-up", n, "me") for n in names]]
        self.assertEqual([rc for rc, _ in ends], [0] * 8, ends)
        self.assertEqual(sorted(self.ups()), sorted(f"site-{n}" for n in names))
        self.assertEqual(self.log.read_text().count(": done after "), 8)

    def test_alone_it_says_nothing_about_waiting(self):
        rc, out = self.do("control-plane", "me")
        self.assertEqual((rc, out), (0, "hub starts\nhub done\n"))

    def test_looking_never_waits(self):
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        before = time.time()
        rc, out = self.do("version")
        self.assertEqual((rc, len(out.strip())), (0, 64))
        self.assertLess(time.time() - before, 0.9)
        self.assertEqual(self.finish(hub)[0], 0)


class WhatGoesWrong(Server):
    def test_how_it_ended_and_what_it_said_come_back(self):
        (self.tmp / "control-plane.sh").write_text('echo out; echo "::error::err" >&2; exit 7\n')
        self.assertEqual(self.do("control-plane", "me"), (7, "out\n::error::err\n"))
        self.assertIn("the hub update: failed (7)", self.log.read_text())
        self.assertEqual(self.do("site-up", "one", "me")[0], 0)  # and the next one goes

    def test_one_that_hangs_is_stopped_and_the_next_one_goes(self):
        (self.fake / "hang").touch()
        text = self.run_sh.read_text()
        self.run_sh.write_text(text.replace("i < 60", "i < 1"))
        hub = self.start("control-plane", "me", ROKCT_TURN_LIMIT="2")
        self.until(lambda: (self.fake / "straggler").exists())
        site = self.start("site-up", "one", "me")
        rc, out = self.finish(hub)
        self.assertEqual(rc, 124, out)
        self.assertIn("::error title=Update stopped::the hub update took longer than", out)
        self.assertEqual(self.finish(site)[0], 0)
        self.assertEqual(self.ups(), ["site-one"])
        straggler = int((self.fake / "straggler").read_text())
        self.until(lambda: not alive(straggler))

    def test_a_cancelled_run_leaves_a_finished_update(self):
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        hub.stdout.close()  # the connection from GitHub is gone
        os.killpg(hub.pid, signal.SIGKILL)
        hub.wait()
        rc, out = self.do("site-up", "one", "me")
        self.assertEqual(rc, 0, out)
        self.assertIn("waits for the hub update", out)
        self.assertEqual(self.ups(), ["app", "site-one"])
        self.assertIn("the hub update: done", self.log.read_text())

    def test_a_closed_connection_alone_does_not_stop_it_either(self):
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        hub.stdout.close()
        hub.wait(20)
        self.until(lambda: self.ups() == ["app"])

    def test_a_run_cancelled_while_it_waits_gives_up_its_place(self):
        (self.fake / "takes").write_text("4")
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        site = self.start("site-up", "one", "me", stdin=b"secret-token\n")
        self.assertIn(b"waits for", site.stdout.readline())
        site.stdout.close()
        site.wait(10)
        self.assertEqual(self.finish(hub)[0], 0)
        time.sleep(1)
        self.assertEqual(self.ups(), ["app"])
        self.assertEqual([p.name for p in self.turns.iterdir()], [])  # nor its token

    def test_waiting_ends(self):
        (self.fake / "takes").write_text("5")
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        rc, out = self.do("site-up", "one", "me", ROKCT_WAIT_MAX="1")
        self.assertEqual(rc, 2)
        self.assertIn("nothing changed. Run it again.", out)
        self.assertEqual(self.finish(hub)[0], 0)
        self.assertEqual(self.ups(), ["app"])

    def test_no_token_is_left_behind(self):
        (self.fake / "takes").write_text("1")
        hub = self.start("control-plane", "me", stdin=b"secret-token\n")
        self.until(lambda: (self.fake / "busy").exists())
        self.assertEqual(subprocess.run(["grep", "-r", "secret-token", str(self.turns)], capture_output=True).stdout, b"")
        self.assertEqual(self.finish(hub)[0], 0)
        self.assertEqual(list(self.turns.iterdir()), [])


class TheOneSiteSwitch(Server):
    def test_an_update_waits_for_a_running_switch_and_says_so(self):
        self.turns.mkdir()
        (self.turns / "now").write_text(f"the one-site switch|{int(time.time())}|3600\n")
        (self.tmp / "switch-state").write_text("phase=running\n")
        switch = subprocess.Popen(["flock", str(self.lock), "sleep", "3"], start_new_session=True)
        self.addCleanup(switch.wait)
        time.sleep(0.5)
        hub = self.start("control-plane", "actor")
        switch.wait()
        (self.tmp / "switch-state").write_text("phase=switched\n")
        code, out = self.finish(hub)
        self.assertEqual(code, 0, out)
        self.assertIn("the hub update waits for the one-site switch", out)

    def test_after_half_a_switch_only_its_way_back_may_touch_the_server(self):
        for phase in ("running", "stuck"):
            (self.tmp / "switch-state").write_text(f"phase={phase}\n")
            for args in (("control-plane", "actor"), ("site-up", "a", "actor"), ("merge-hub-env",)):
                code, out = self.do(*args)
                self.assertNotEqual(code, 0, (phase, args, out))
                self.assertIn("run its way back first", out)
        self.assertEqual(self.ups(), [])


class TheHubsFiles(Server):
    """The hub update sends its files first and then restarts the hub: several actions of one update."""

    def test_no_website_starts_between_the_files_and_the_hub(self):
        rc, out = self.do("extract-platform", stdin=tgz({"docker-compose.yml": "new"}))
        self.assertEqual(rc, 0, out)
        site = self.start("site-up", "one", "me")
        self.assertIn(b"the hub update, which has sent its files", site.stdout.readline())
        self.assertEqual(self.do("control-plane", "me")[0], 0)
        self.assertEqual(self.finish(site)[0], 0)
        self.assertEqual(self.ups(), ["app", "site-one"])

    def test_a_hub_update_that_never_comes_holds_a_website_only_for_a_while(self):
        self.assertEqual(self.do("extract-platform", stdin=tgz({"a": "b"}))[0], 0)
        rc, out = self.do("site-up", "one", "me", ROKCT_HUB_FOLLOWS="3")
        self.assertEqual(rc, 0, out)
        self.assertIn("which has sent its files", out)

    def test_half_an_archive_changes_nothing(self):
        whole = tgz({"docker-compose.yml": "new" * 9000, "sites/routes.list": "x"})
        (self.root / "docker-compose.yml").write_text("old")
        rc, out = self.do("extract-platform", stdin=whole[:len(whole) // 2])
        self.assertEqual(rc, 2)
        self.assertIn("did not arrive whole; nothing changed", out)
        self.assertEqual((self.root / "docker-compose.yml").read_text(), "old")

    def test_a_website_keeps_its_secrets_when_the_deploy_is_cut_off_after_its_files(self):
        sites = self.root / "sites"
        self.assertEqual(self.do("extract-sites-env", stdin=tgz({"one.env": "A=1\n", "two.env": "B=1\n"}))[0], 0)
        self.assertEqual(self.do("auth-secrets")[0], 0)
        self.env["PATH"] = os.environ["PATH"]
        rc, out = self.do("signup-token", "one")  # calls merge-hub-env itself, in the same turn
        self.assertEqual(rc, 0, out)
        before = (sites / "one.env").read_text()
        self.assertRegex(before, r"^A=1\nAUTH_SECRET=\S+\nROKCT_ADMIN_API_KEY=signup\S+\nROKCT_ADMIN_API_SECRET=\S+\n$")
        self.assertEqual(self.do("extract-sites-env", stdin=tgz({"one.env": "A=2\n", "two.env": "B=2\n"}))[0], 0)
        self.assertEqual((sites / "one.env").read_text(), before.replace("A=1", "A=2"))
        self.assertRegex((sites / "two.env").read_text(), r"^B=2\nAUTH_SECRET=\S+\n$")
        self.assertEqual([p.name for p in sites.iterdir() if p.name.startswith(".new")], [])
        # the steps that follow leave one of each
        self.assertEqual((self.do("auth-secrets")[0], self.do("signup-token", "one")[0]), (0, 0))
        self.assertEqual((sites / "one.env").read_text(), before.replace("A=1", "A=2"))

    def setUp(self):
        super().setUp()
        text = self.run_sh.read_text()
        self.run_sh.write_text(text.replace("/home/frappe/PlatformStack/platform/.env", str(self.root / ".env")))


class TheNight(Server):
    """The nightly backup and the daily clean-up take their turn too."""

    def backup(self, body, **env):
        lib = ROOT / "platform/backup/lib.sh"
        return subprocess.Popen(["bash", "-c", f'set -Eeuo pipefail; . {lib}; trap turn_end EXIT; {body}'],
                                env={**self.env, "ROKCT_DEPLOY_LOCK": str(self.lock), "ROKCT_TURNS": str(self.turns), **env},
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def test_an_update_waits_for_the_copy_and_not_for_the_upload(self):
        mark = self.tmp / "copied"
        p = self.backup(f'turn_take "the nightly backup"; sleep 2; touch {mark}; turn_end; sleep 5')
        self.until(lambda: (self.turns / "now").exists())
        rc, out = self.do("control-plane", "me")
        self.assertEqual(rc, 0, out)
        self.assertIn("the hub update waits for the nightly backup, at work for 0 minutes (stopped after 45)", out)
        self.assertTrue(mark.exists())
        self.assertIsNone(p.poll())  # still "uploading"
        self.assertEqual(self.finish(p), (0, ""))

    def test_the_copy_waits_for_an_update(self):
        (self.fake / "takes").write_text("4")
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        rc, out = self.finish(self.backup(f'turn_take "the nightly backup"; test ! -e {self.fake}/busy; echo copy'))
        self.assertEqual((rc, out), (0, "rokct-backup: waiting for an update that is running\ncopy\n"))
        self.assertEqual(self.finish(hub)[0], 0)

    def test_a_backup_that_hangs_does_not_hold_an_update(self):
        p = self.backup('turn_take "the nightly backup"; sleep 30 >/dev/null 2>&1', ROKCT_BACKUP_HOLDS="2")
        self.until(lambda: (self.turns / "now").exists())
        self.assertEqual(self.do("control-plane", "me")[0], 0)
        self.assertIsNone(p.poll())
        p.kill()
        self.finish(p)

    def test_no_night_without_a_copy(self):
        (self.fake / "takes").write_text("4")
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        rc, out = self.finish(self.backup('turn_take "the nightly backup"; echo copy; turn_end', ROKCT_BACKUP_WAITS="1"))
        self.assertEqual(rc, 0, out)
        self.assertIn("the backup goes ahead beside it\ncopy\n", out)
        self.assertEqual(self.finish(hub)[0], 0)

    def test_a_backup_that_fails_gives_its_turn_back(self):
        self.assertEqual(self.finish(self.backup('turn_take "the nightly backup"; die broken'))[0], 1)
        before = time.time()
        self.assertEqual(self.do("control-plane", "me")[0], 0)
        self.assertLess(time.time() - before, 4)

    def test_the_backup_script_ends_its_turn_before_the_upload(self):
        text = (ROOT / "platform/backup/backup.sh").read_text()
        order = [text.index(s) for s in ('turn_take "the nightly backup"', "HUB_APP=$(docker ps", "hub-files.tar\"\n", "\nturn_end\n", "ensure_private_repo")]
        self.assertEqual(order, sorted(order))

    def clean(self, **env):
        return subprocess.run(["sh", str(self.tidy)], capture_output=True, text=True, timeout=30, env={
            **self.env, "ROKCT_DEPLOY_LOCK": str(self.lock), "ROKCT_TURNS": str(self.turns), "ROKCT_CLEAN_LOG": str(self.tmp / "clean.log"), **env})

    def test_the_clean_up_never_removes_what_an_update_just_pulled(self):
        self.tidy = self.bin / "tidy"
        shutil.copy(SCRIPTS / "daily_clean.sh", self.tidy)
        self.tidy.chmod(0o755)
        self.tidy.write_text(self.tidy.read_text().replace("/var/lib/docker/containers", str(self.tmp)))
        self.put("journalctl", "#!/bin/sh\n")
        (self.fake / "takes").write_text("4")
        hub = self.start("control-plane", "me")
        self.until(lambda: (self.fake / "busy").exists())
        self.assertEqual(self.clean(ROKCT_CLEAN_WAIT="1").returncode, 0)
        self.assertNotIn("images -q", (self.fake / "calls.log").read_text())
        self.assertIn("not cleaned today: an update was running", (self.tmp / "clean.log").read_text())
        self.assertEqual(self.clean().returncode, 0)  # waits, then cleans
        self.assertEqual(self.ups(), ["app"])
        self.assertIn("images -q", (self.fake / "calls.log").read_text())
        self.assertEqual(self.finish(hub)[0], 0)
        self.assertFalse((self.turns / "now").exists())


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return "\nState:\tZ" not in pathlib.Path(f"/proc/{pid}/status").read_text()


def docker_works():
    return shutil.which("docker") and subprocess.run(["docker", "compose", "ls"], capture_output=True).returncode == 0


LIVE_COMPOSE = """name: {name}
services:
  app:
    image: busybox:latest
    command: ["sh", "-c", "touch /up && exec sleep 600"]
    init: true
    environment: ["ROUND=${{ROUND:-0}}"]
    healthcheck: {{test: ["CMD", "test", "-e", "/up"], interval: 1s, start_period: 1s}}
  site-one: &site
    image: busybox:latest
    profiles: ["sites"]
    command: ["sleep", "600"]
    init: true
    environment: ["ROUND=${{ROUND:-0}}"]
  site-two: *site
"""


@unittest.skipUnless(docker_works(), "no Docker here")
class WithRealDocker(Server):
    """The hub's own switch (start the new one beside the old, wait, remove the old) and the websites' updates."""

    def setUp(self):
        a, b = DEPLOY.index("  # An update that was cut off can leave two hubs"), DEPLOY.index("  # VPS backup timers")
        self.control_plane = "proj=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"name\"])') &&\n" + \
            DEPLOY[a:b].rstrip().removesuffix("&&") + "\n"
        super().setUp()
        (self.bin / "docker").unlink()
        self.name = "rokct-turns-" + self.tmp.name.replace("_", "").lower()
        self.compose = self.root / "docker-compose.yml"
        self.compose.write_text(LIVE_COMPOSE.format(name=self.name))
        self.addCleanup(self.dc, "--profile", "sites", "down", "-t", "1")
        self.set_round(0)
        self.assertEqual(self.dc("--profile", "sites", "up", "-d").returncode, 0)

    def dc(self, *args):
        return subprocess.run(["docker", "compose", *args], cwd=self.root, env={**os.environ}, capture_output=True, text=True)

    def set_round(self, n):
        (self.root / ".env").write_text(f"ROUND={n}\n")

    def rounds(self):
        ids = self.dc("--profile", "sites", "ps", "-q").stdout.split()
        out = subprocess.run(["docker", "inspect", "-f", "{{.Name}} {{.Config.Env}}", *ids], capture_output=True, text=True).stdout
        return sorted((line.split()[0].removeprefix(f"/{self.name}-").rsplit("-", 1)[0], line.split("ROUND=")[1].split()[0].strip("]")) for line in out.splitlines())

    def test_all_at_once_again_and_again(self):
        for n in range(1, 4):
            self.set_round(n)
            started = [self.start("sites-up", "me"), self.start("site-up", "one", "me"), self.start("control-plane", "me"),
                       self.start("site-up", "two", "me"), self.start("site-up", "one", "me")]
            ends = [self.finish(p, 240) for p in started]
            self.assertEqual([rc for rc, _ in ends], [0] * 5, ends)
            self.assertNotIn("failed to pull or start", "".join(out for _, out in ends))
            self.assertEqual(self.rounds(), [("app", str(n)), ("site-one", str(n)), ("site-two", str(n))])

    def test_the_next_update_mends_two_hubs_that_a_cut_off_one_left(self):
        served = self.dc("ps", "-q", "app").stdout.strip()
        self.set_round(1)
        self.assertEqual(self.dc("up", "-d", "--no-deps", "--no-recreate", "--scale", "app=2", "app").returncode, 0)
        self.assertEqual(len(self.dc("ps", "-q", "app").stdout.split()), 2)
        self.until(lambda: subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", served], capture_output=True, text=True).stdout.strip() == "healthy")
        self.set_round(2)
        rc, out = self.do("control-plane", "me")
        self.assertEqual(rc, 0, out)
        self.assertIn("Two hubs left by an update that was cut off: keeping the one that served", out)
        self.assertEqual(self.rounds(), [("app", "2"), ("site-one", "0"), ("site-two", "0")])


if __name__ == "__main__":
    unittest.main()
