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
"""The whole nightly backup and the weekly restore test, start to end, on temp folders: a stand-in `docker` whose volumes
are folders, a stand-in `curl` for GitHub's answer that the repo is private, and a bare git repo in place of GitHub.
The archives, the encryption, the manifest, the push and the restore test's own checks are the real scripts."""
import io
import os
import pathlib
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
BACKUP = ROOT / "platform/backup"

DOCKER = r"""#!/usr/bin/env bash
set -euo pipefail
cmd=$1; shift
case "$cmd" in
info | rm) ;;
volume) echo "$VOLUMES/${*: -1}" ;;
ps) echo platform-app-1 ;;
inspect)
  case "$*" in
  *Running*platform-db-1*) echo true ;;
  *Running*) exit 1 ;;
  *.Image*rokct-sticks-engine*) echo enginepg ;;
  *Config.Image*) echo pg ;;
  *platform-app-1*) echo hubvol ;;
  *rokct-sticks-engine*) [ -z "${NO_ENGINE:-}" ] && echo enginevol ;;
  esac ;;
exec)
  case "$*" in
  *"psql"*"select datname"*) printf 'p_platform_x\nsticks_shared\n' ;;
  *"pg_database_size"*) echo 100 ;;
  *pg_dump*) echo "dump of ${*: -1}" ;;
  *psql*"information_schema.tables where"* | *psql*"from pg_class"*) printf 'a\nb\nc\n' ;;
  *psql*"from space_keys"*) echo '["s1", 1, "env", "x"]' ;;
  *psql*"count(*) from"*) echo 5 ;;
  *pg_restore*) cat >/dev/null ;;
  *psql*) cat >/dev/null; echo "row" ;;
  esac ;;
run)
  vol= args=()
  while [ $# -gt 0 ]; do
    case "$1" in
    -d) exit 0 ;;
    --rm) ;;
    --network | --name | --memory | --cap-drop) shift ;;
    --entrypoint) cat >/dev/null; echo "1 of 1"; exit 0 ;; # the keys: test_backup_opens.py has the real ones
    -v) shift; vol=${1%%:*} ;;
    alpine*) shift; args=("$@"); break ;;
    esac
    shift
  done
  exec "${args[@]//\/v/$VOLUMES/$vol}" ;;
*) echo "stand-in docker: $cmd not handled" >&2; exit 1 ;;
esac
"""
CURL = r"""#!/usr/bin/env bash
while [ $# -gt 0 ]; do [ "$1" = -o ] && { shift; echo '{"private": true}' >"$1"; }; shift; done
printf 200
"""


class MadeUpServer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.put("bin/docker", DOCKER, 0o755)
        self.put("bin/curl", CURL, 0o755)
        self.put("backup.env", "BACKUP_PASSPHRASE=a long pass phrase\nMONOREPO_PAT=x\n")
        self.put("volumes/hubvol/sites/site_config.json", "{}")
        self.put("volumes/enginevol/secrets/content_key", "the-content-key\n")
        self.put("volumes/enginevol/home/sticks/s1/report.txt", "what the Stick wrote")
        self.put("volumes/enginevol/home/sticks/s1/secrets/own.txt", "a folder of the Stick's own by that name")
        self.put("volumes/enginevol/home/sticks/s1/node_modules/x/index.js", "big")
        self.put("volumes/enginevol/home/sticks/s1/.browser/Default/Cache/f", "big")
        self.put("volumes/enginevol/home/sticks/s1/.browser/Default/Cookies", "signed in")
        self.repo = self.tmp / "github/RokctAI/platform-backups.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.repo)], check=True)
        self.put("gitconfig", '[url "%s/github/"]\n\tinsteadOf = https://github.com/\n' % self.tmp)
        self.env = dict(os.environ, PATH=f"{self.tmp}/bin:{os.environ['PATH']}", VOLUMES=str(self.tmp / "volumes"),
                        ROKCT_BACKUP_ENV=str(self.tmp / "backup.env"), ROKCT_BACKUP_KIT=str(BACKUP / "backupkit.py"),
                        ROKCT_BACKUP_WORK=str(self.tmp / "work"), ROKCT_BACKUP_STATE=str(self.tmp / "state"),
                        ROKCT_BACKUP_LOCAL=str(self.tmp / "nightly"),
                        ROKCT_DEPLOY_LOCK=str(self.tmp / "deploy.lock"), ROKCT_TURNS=str(self.tmp / "turns"),
                        GIT_CONFIG_GLOBAL=str(self.tmp / "gitconfig"))

    def put(self, name, text, mode=0o644):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def run_script(self, name, **env):
        return subprocess.run(["bash", str(BACKUP / name)], env=dict(self.env, **env), capture_output=True, text=True)

    def backup(self, **env):
        done = self.run_script("backup.sh", **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout


class WholeBackup(MadeUpServer):
    def names(self, piece):
        """The files inside one encrypted piece of the pushed set."""
        listing = subprocess.run(["git", "-C", str(self.repo), "ls-tree", "-r", "--name-only", "main"], check=True,
                                 capture_output=True, text=True).stdout.split()
        path = next(p for p in listing if p.endswith("/" + piece))
        sealed = subprocess.run(["git", "-C", str(self.repo), "show", "main:" + path], check=True, capture_output=True).stdout
        self.assertNotIn(b"content-key", sealed)
        plain = subprocess.run("openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:P".split(), input=sealed, check=True,
                               capture_output=True, env=dict(self.env, P="a long pass phrase")).stdout
        with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
            return {os.path.normpath(m.name) for m in tar if m.isfile()}

    def test_the_set_holds_what_opens_the_engine_database_and_the_sticks_files(self):
        self.backup()
        self.assertEqual(self.names("engine-secrets.tar.enc"), {"secrets/content_key"})
        self.assertEqual(self.names("engine-files.tar.enc"),
                         {"home/sticks/s1/report.txt", "home/sticks/s1/secrets/own.txt",
                          "home/sticks/s1/.browser/Default/Cookies"})
        self.assertEqual(self.names("hub-files.tar.enc"), {"sites/site_config.json"})

    def test_the_restore_test_passes_and_asks_for_the_key(self):
        self.backup()
        done = self.run_script("restore_test.sh")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("engine secrets: present", done.stdout)

    def test_the_restore_test_fails_on_an_empty_key(self):
        self.put("volumes/enginevol/secrets/content_key", "")
        self.backup()
        done = self.run_script("restore_test.sh")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("don't hold the content key", done.stderr)

    # ---- an empty password (Ray 2026-12-23): the backup stays on the server until there is one
    def test_without_a_password_it_stays_here_and_opens_again(self):
        for token in ("x", ""):
            self.put("backup.env", "BACKUP_PASSPHRASE=\nMONOREPO_PAT=%s\n" % token)
            (self.tmp / "state/last-fingerprint-local").unlink(missing_ok=True)
            said = self.backup()
            self.assertIn("nothing left it", said)
        day, = (self.tmp / "nightly").iterdir()
        self.assertEqual((self.tmp / "nightly").stat().st_mode & 0o077, 0)
        self.assertEqual({p.name for p in day.iterdir()}, {
            "MANIFEST.json", "engine-files.tar", "engine-secrets.tar", "hub-db-p_platform_x.pgdump",
            "hub-db-sticks_shared.pgdump", "hub-files.tar"})
        for path in day.iterdir():
            self.assertEqual(path.stat().st_mode & 0o077, 0, path.name)
        refs = subprocess.run(["git", "-C", str(self.repo), "for-each-ref"], check=True, capture_output=True).stdout
        self.assertEqual(refs, b"")
        done = self.run_script("restore_test.sh")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("engine secrets: present", done.stdout)
        self.assertTrue(day.exists())

    def test_old_ones_here_are_cleared(self):
        self.put("backup.env", "BACKUP_PASSPHRASE=\nMONOREPO_PAT=x\n")
        for day in "12345":
            self.put(f"nightly/2020-01-0{day}/hub-files.tar", "old")
        self.backup()
        self.assertEqual(len(list((self.tmp / "nightly").iterdir())), 3)
        self.assertFalse((self.tmp / "nightly/2020-01-03").exists())

    def test_the_first_night_with_a_password_sends_a_locked_copy(self):
        self.put("backup.env", "BACKUP_PASSPHRASE=\nMONOREPO_PAT=x\n")
        self.backup()
        self.put("backup.env", "BACKUP_PASSPHRASE=a long pass phrase\nMONOREPO_PAT=x\n")
        self.assertIn("pushed to", self.backup())
        self.assertEqual(self.names("engine-secrets.tar.enc"), {"secrets/content_key"})

    def test_no_engine_no_silent_half_backup(self):
        done = self.run_script("backup.sh", NO_ENGINE="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("does not mount /data", done.stderr)

    def test_a_changed_stick_file_makes_a_new_backup(self):
        script = f'. "{BACKUP}/lib.sh"; fingerprint_engine_volume enginevol alpine:3.20'
        def look():
            return subprocess.run(["bash", "-c", script], env=self.env, check=True, capture_output=True, text=True).stdout
        before = look()
        self.assertIn("report.txt", before)
        self.assertEqual(before, look())
        self.put("volumes/enginevol/home/sticks/s1/node_modules/x/more.js", "x")
        self.assertEqual(before, look())
        self.put("volumes/enginevol/home/sticks/s1/new.txt", "x")
        self.assertNotEqual(before, look())


if __name__ == "__main__":
    unittest.main()
