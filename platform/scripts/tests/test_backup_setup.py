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
"""Where a backup stopped, and the backup without a hub update (agent queue item 1165): the real scripts on the made-up
server of test_backup_whole.py, with a token that GitHub refuses in each way, a disk that is full, and the two actions of
pulsar_deploy_run.sh that bring the backup's folder and make one backup."""
import http.server
import io
import os
import pathlib
import re
import subprocess
import tarfile
import threading
import unittest

from test_backup_look import SYSTEMCTL
from test_backup_whole import BACKUP, DOCKER, ROOT, MadeUpServer

WRAPPER = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text(encoding="utf-8")
PASSWORD, TOKEN, CUSTOMER = "a long pass phrase", "ghp_madeuptoken123", "customer Thandi Example"
FILES = ("install.sh", "lib.sh", "backup.sh", "restore_test.sh", "look.sh", "rest.sh", "backupkit.py")


class Refuses(http.server.BaseHTTPRequestHandler):
    """GitHub, as git meets it with a token that may not write (403) or for a copy that is too big (413)."""
    code = 403

    def do_GET(self):
        self.send_response(self.code)
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *args):
        pass


class Where(MadeUpServer):
    def setUp(self):
        super().setUp()
        self.put("bin/systemctl", SYSTEMCTL, 0o755)
        self.put("backup.env", f"BACKUP_PASSPHRASE={PASSWORD}\nMONOREPO_PAT={TOKEN}\n")
        self.put("volumes/hubvol/customers.txt", CUSTOMER)
        self.env.update(CHANGED=str(self.tmp / "changed"))

    def curl(self, code, body="{}"):
        self.put("bin/curl", "#!/usr/bin/env bash\nwhile [ $# -gt 0 ]; do [ \"$1\" = -o ] && { shift; echo '%s' >\"$1\"; }; "
                 "shift; done\nprintf %s\n" % (body, code), 0o755)

    def push_to(self, code):
        """Reading the repo works, sending to it is answered with this code."""
        web = http.server.HTTPServer(("127.0.0.1", 0), type("R", (Refuses,), {"code": code}))
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        self.put("gitconfig", '[url "%s/github/"]\n\tinsteadOf = https://github.com/\n'
                 '[remote "origin"]\n\tpushurl = http://127.0.0.1:%d/x.git\n' % (self.tmp, web.server_port))

    def look(self):
        done = subprocess.run(["bash", str(BACKUP / "look.sh")], env=self.env, capture_output=True, text=True)
        for secret in (PASSWORD, TOKEN, CUSTOMER, "ghp_", str(self.tmp)):
            self.assertNotIn(secret, done.stdout + done.stderr)
        return done

    def stops(self, words, **env):
        done = self.run_script("backup.sh", **env)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        for secret in (PASSWORD, TOKEN, CUSTOMER):  # the server's own journal holds none either
            self.assertNotIn(secret, done.stdout + done.stderr)
        said = self.look()
        self.assertEqual(said.returncode, 1)
        self.assertIn("last nightly run ended well: no\nwhere it stopped: %s\n" % words, said.stdout)
        self.assertEqual(list((self.tmp / "work").glob("run.*")), [])

    def test_a_token_that_may_not_write(self):
        self.push_to(403)
        self.stops("the copy was ready, but the token may not write to the backups' repo")

    def test_a_copy_that_github_finds_too_big(self):
        self.push_to(413)
        self.stops("the copy was ready, but GitHub found it too big")

    def test_a_push_that_fails_in_another_way(self):
        self.push_to(500)
        self.stops("the copy was ready, but sending it to GitHub failed")

    def test_the_real_curl_brings_the_token_to_github(self):
        """The stand-in curl hid it: the token was gone before curl could read it, so no copy ever left the server."""
        (self.tmp / "bin/curl").unlink()
        met = []

        class Asked(Refuses):
            def do_GET(self):
                met.append((self.command, self.headers.get("Authorization"),
                            self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"private": true}')

            do_POST = do_GET

        web = http.server.HTTPServer(("127.0.0.1", 0), Asked)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        for ask, got in (("GET %s", ""), ("POST %s '{\"name\":\"x\"}'", '{"name":"x"}')):
            script = ('set -Eeuo pipefail\n. "%s/lib.sh"\nload_secrets\ngh_api %s\necho "$GH_STATUS $GH_BODY"\n'
                      % (BACKUP, ask % ("http://127.0.0.1:%d/" % web.server_port)))
            done = subprocess.run(["bash", "-c", script], env=dict(self.env, NO_PROXY="*", no_proxy="*"), capture_output=True, text=True)
            self.assertEqual((done.stdout, done.stderr), ('200 {"private": true}\n', ""))
            self.assertEqual(met.pop(), (ask.split()[0], "token " + TOKEN, got))

    def test_a_token_that_github_does_not_know_or_that_cannot_see_the_repo(self):
        self.curl(401)
        self.stops("the copy was ready, but GitHub doesn't accept the token")
        self.curl(404)
        self.stops("the copy was ready, but the token can't see the backups' repo")
        self.curl("000")
        self.stops("the copy was ready, but GitHub didn't answer")

    def test_a_repo_that_everybody_can_read_gets_nothing(self):
        self.curl(200, '{"private": false}')
        self.stops("the copy was ready, but the backups' repo is not private, so nothing was sent")
        refs = subprocess.run(["git", "-C", str(self.repo), "for-each-ref"], check=True, capture_output=True).stdout
        self.assertEqual(refs, b"")

    def test_too_little_room_for_a_copy(self):
        self.put("bin/df", "#!/bin/sh\necho Avail; echo 1050000\n", 0o755)
        self.put("bin/docker", DOCKER.replace("echo 100 ;;", "echo 1000000 ;;"), 0o755)
        self.stops("because the server has too little free disk for a copy")

    @unittest.skipUnless(os.geteuid() == 0, "needs root for a small disk")
    def test_a_disk_that_is_really_full(self):
        small = self.tmp / "work"
        small.mkdir()
        if subprocess.run(["mount", "-t", "tmpfs", "-o", "size=2m", "none", str(small)], capture_output=True).returncode:
            self.skipTest("no small disk can be made here")
        self.addCleanup(subprocess.run, ["umount", str(small)], check=True)
        # the database says that it is small, and turns out bigger than the disk
        self.put("bin/docker", DOCKER.replace('*pg_dump*) echo "dump of ${*: -1}"', "*pg_dump*) head -c 9000000 /dev/zero"), 0o755)
        self.stops("because the server's disk was full")

    def test_what_is_missing_on_the_server(self):
        self.stops("while it looked for the hub, the Sticks and their files", NO_ENGINE="1")
        self.stops("before it began: its password or its GitHub token is not on the server", ROKCT_BACKUP_ENV="/nowhere")
        self.put("bin/docker", DOCKER.replace("*pg_dump*) echo", "*pg_dump*) exit 1; echo"), 0o755)
        self.stops("while it copied the databases")

    def test_a_run_that_was_killed_leaves_its_step(self):
        self.put("state/backup-at", "stick-files\n")
        self.put("state/backup-last", "yes\n")
        said = self.look().stdout
        self.assertIn("ended well: no, it was cut off\nwhere it stopped: while it copied the Sticks' files\n", said)
        self.env["NIGHT_RUN"] = "activating"  # still at work: not cut off
        self.assertIn("last nightly run ended well: yes\n", self.look().stdout)
        del self.env["NIGHT_RUN"]
        for odd in ("$(touch x)\n", "", f"{TOKEN}\n"):  # only words of the list are ever shown
            self.put("state/backup-at", odd)
            self.assertIn("where it stopped: not known\n", self.look().stdout)

    def test_a_good_run_leaves_no_step_and_mends_the_last_one(self):
        self.push_to(403)
        self.stops("the copy was ready, but the token may not write to the backups' repo")
        self.put("gitconfig", '[url "%s/github/"]\n\tinsteadOf = https://github.com/\n' % self.tmp)
        self.assertIn("pushed to", self.backup())
        self.assertFalse((self.tmp / "state/backup-at").exists())
        said = self.look().stdout
        self.assertIn("last nightly run ended well: yes\ncopies go to GitHub, locked: yes\n", said)

    def test_each_step_has_its_words(self):
        text = "".join((BACKUP / f).read_text() for f in ("backup.sh", "lib.sh"))
        used = set(re.findall(r"^\s*(?:\[.*\|\| )?at ([a-z-]+)$", text, re.M))
        listed = set(re.findall(r'^  \["?([a-z-]+)"?\]="', text, re.M))
        self.assertEqual(used, listed)
        self.assertGreater(len(used), 15)


class WithoutAnUpdate(MadeUpServer):
    """backup-setup and backup-now, cut out of the real script and run on the made-up server."""

    def setUp(self):
        super().setUp()
        self.put("bin/systemctl", """#!/usr/bin/env bash
echo "$*" >>"$CALLS"
case "$*" in
"start --no-block rokct-backup.service") [ -z "${NO_START:-}" ] || exit 1; bash "$LIB/backup.sh" >/dev/null 2>"$CALLS.journal"; exit 0 ;;
"is-active rokct-backup.service") n=$(cat "$CALLS.n" 2>/dev/null || echo 0); echo $((n + 1)) >"$CALLS.n"
  [ "$n" -lt "${BUSY:-0}" ] && echo activating || echo inactive ;;
is-active*) echo active ;;
esac
""", 0o755)
        self.put("platform/.env", f"SITE=x\nBACKUP_PASSPHRASE={PASSWORD}\nMONOREPO_PAT={TOKEN}\n")
        for d in ("units", "etc"):
            (self.tmp / d).mkdir()
        self.lib = self.tmp / "lib"
        self.env.update(CALLS=str(self.tmp / "calls"), LIB=str(self.lib), ROKCT_BACKUP_LOOKS="0",
                        ROKCT_BACKUP_ENV=str(self.tmp / "etc/backup.env"))

    def action(self, name, stdin=b"", **env):
        block = WRAPPER[WRAPPER.index(f"\n{name})\n") + 1:]
        block = block[:block.index("\n  ;;\n") + 5]
        script = ('die() { echo "$*" >&2; exit 2; }\nROOT_DIR="%s/platform"\nBACKUP_LOOK="$LIB/look.sh"\ncase %s in\n%s\nesac\n'
                  % (self.tmp, name, block))
        done = subprocess.run(["bash", "-c", script], input=stdin, env=dict(self.env, **env), capture_output=True)
        said = (done.stdout + done.stderr).decode()
        for secret in (PASSWORD, TOKEN):
            self.assertNotIn(secret, said)
        return done.returncode, said

    def folder(self, without=None, extra=()):
        """platform/backup as the workflow sends it, with the server's own places moved into the made-up server."""
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            for f in FILES:
                if f == without:
                    continue
                text = (BACKUP / f).read_text()
                if f == "install.sh":
                    for real, here in (("/etc/rokct", "etc"), ("/etc/systemd/system", "units"), ("/usr/local/lib/rokct-backup", "lib")):
                        text = text.replace(real, str(self.tmp / here))
                info = tarfile.TarInfo("backup/" + f)
                info.size, info.mode = len(text.encode()), 0o755
                tar.addfile(info, io.BytesIO(text.encode()))
            for name in extra:
                tar.addfile(tarfile.TarInfo(name), io.BytesIO())
        return out.getvalue()

    def calls(self):
        p = self.tmp / "calls"
        return p.read_text().splitlines() if p.exists() else []

    def test_it_brings_the_backup_alone_and_makes_one_copy(self):
        self.put("nightly/2026-12-24/hub-files.tar", "a copy from before the password")
        code, said = self.action("backup-setup", self.folder(extra=["scripts/evil.sh", "docker-compose.yml"]))
        self.assertEqual(code, 0, said)
        self.assertEqual({p.name for p in self.lib.iterdir()}, set(FILES) - {"install.sh"})
        self.assertEqual([p.name for p in (self.tmp / "platform").iterdir()], [".env"])  # nothing else is brought
        self.assertEqual(self.calls(), ["daemon-reload", "enable --now rokct-backup.timer rokct-backup-restore-test.timer "
                                        "rokct-backup-look.timer"])  # no backup yet, and nothing restarted
        code, said = self.action("backup-now", BUSY="7")
        self.assertEqual(code, 0, said)
        self.assertIn("a backup is started\nstill at work\n", said)
        self.assertIn("last nightly run ended well: yes\ncopies go to GitHub, locked: yes\n", said)
        self.assertEqual(sum(c.startswith("start") for c in self.calls()), 1)
        self.assertFalse([c for c in self.calls() if re.search(r"\b(restart|stop|disable|reload)\b", c.replace("daemon-reload", ""))])
        self.assertTrue((self.tmp / "nightly/2026-12-24/hub-files.tar").exists())
        sent = subprocess.run(["git", "-C", str(self.repo), "ls-tree", "-r", "--name-only", "main"], check=True,
                              capture_output=True, text=True).stdout.split()
        self.assertTrue(all(p.endswith((".enc", "MANIFEST.json")) for p in sent), sent)

    def test_one_that_fails_says_where(self):
        self.action("backup-setup", self.folder())
        self.put("bin/curl", "#!/bin/sh\nprintf 401\n", 0o755)
        code, said = self.action("backup-now")
        self.assertEqual(code, 1)
        self.assertIn("where it stopped: the copy was ready, but GitHub doesn't accept the token\n", said)

    def test_files_that_did_not_arrive_change_nothing(self):
        for sent in (b"", self.folder()[:200], self.folder(without="look.sh")):
            code, said = self.action("backup-setup", sent)
            self.assertEqual(code, 2, said)
            self.assertIn("nothing changed", said)
        (self.tmp / "platform/.env").unlink()
        self.assertEqual(self.action("backup-setup", self.folder())[0], 2)
        self.assertEqual((self.calls(), self.lib.exists()), ([], False))

    def test_a_backup_that_cannot_start_or_takes_long(self):
        self.assertEqual(self.action("backup-now")[0], 2)  # not set up
        self.action("backup-setup", self.folder())
        self.assertIn("could not be started", self.action("backup-now", NO_START="1")[1])
        code, said = self.action("backup-now", BUSY="100000")
        self.assertEqual(code, 0)
        self.assertIn("goes on by itself", said)

    def test_the_button_brings_nothing_else(self):
        flow = (ROOT / ".github/workflows/nightly-backup.yml").read_text()
        self.assertEqual(re.findall(r"RUN ([a-z-]+)", flow), ["backup-check", "backup-setup", "backup-now"])
        self.assertIn("tar -C platform -cz backup | RUN backup-setup\n", flow)
        self.assertNotIn("pull_request", flow)


if __name__ == "__main__":
    unittest.main()
