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
"""Does the Sunday restore test open everything in the nightly backup (agent queue item 1143)? The real backup.sh and
restore_test.sh with a real Postgres and node behind a stand-in `docker`: a made-up hub, and a made-up database of the
Sticks with row rules for a role and keys locked with the content key. Then copies that can't be opened again."""
import glob
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

from test_backup_whole import BACKUP, MadeUpServer

sys.path.insert(0, str(BACKUP))
import backupkit  # noqa: E402

BINS = sorted(glob.glob("/usr/lib/postgresql/*/bin"))
DOCKER = r"""#!/usr/bin/env bash
set -euo pipefail
cmd=$1; shift
throwaway() { "$PGBIN/pg_ctl" -s -w -D "$TMP/new" -l "$TMP/new.log" -o "-p $NEW_PORT -k $SOCK -c listen_addresses='' -c fsync=off" "$1"; }
case "$cmd" in
info) ;;
rm) [ ! -d "$TMP/new" ] || { throwaway stop; rm -rf "$TMP/new"; } ;;
volume) echo "$VOLUMES/${*: -1}" ;;
ps) echo platform-app-1 ;;
inspect)
  case "$*" in
  *Running*platform-db-1*) echo true ;;
  *Running*) exit 1 ;;
  *Image*) echo an-image ;;
  *platform-app-1*) echo hubvol ;;
  *rokct-sticks-engine*) echo enginevol ;;
  esac ;;
exec)
  while [ "${1#-}" != "$1" ]; do
    [ "$1" != -e ] || { shift; export "$1"; }
    shift
  done
  port=$NEW_PORT
  [ "$1" != platform-db-1 ] || port=$LIVE_PORT
  shift
  PATH="$PGBIN:$PATH" PGHOST="$SOCK" PGPORT=$port exec "$@" ;;
run)
  vol= args=()
  while [ $# -gt 0 ]; do
    case "$1" in
    -d) cp -a "$TMP/empty" "$TMP/new"; throwaway start >/dev/null; exit 0 ;;
    --network | --name | --memory | --cap-drop) shift ;;
    --entrypoint) tool=$2; shift 3; while [ "$1" != -e ]; do shift; done; exec "$tool" "$@" ;;
    -v) shift; vol=${1%%:*} ;;
    alpine*) shift; args=("$@"); break ;;
    esac
    shift
  done
  exec "${args[@]//\/v/$VOLUMES/$vol}" ;;
*) echo "stand-in docker: $cmd not handled" >&2; exit 1 ;;
esac
"""
# Locks a space's key as the engine does (sticks-server content-rewrap.ts wrapDataKey), written on its own here.
LOCK = r"""
const c = require("node:crypto");
const [key, ...spaces] = process.argv.slice(1);
const master = Buffer.from(c.hkdfSync("sha256", Buffer.from(key), Buffer.from("rakazo"), "rakazo/content-master-key/v1", 32));
for (const s of spaces) {
  const iv = c.randomBytes(12), e = c.createCipheriv("aes-256-gcm", master, iv);
  e.setAAD(Buffer.from("rakazo/space-key/v1\0" + s + "\0" + 1));
  const locked = Buffer.concat([e.update(c.randomBytes(32)), e.final()]);
  console.log(Buffer.concat([iv, locked, e.getAuthTag()]).toString("base64url"));
}
"""
HUB = """
create table "tabUser" (name text); insert into "tabUser" values ('a');
create table "tabDocType" (name text); insert into "tabDocType" values ('a');
create table "tabItem" (name text); insert into "tabItem" values ('a');
"""
STICKS = """
create table spaces (id text primary key); insert into spaces values ('s1'), ('s2');
create table messages (id serial primary key, "spaceId" text references spaces, words text);
insert into messages ("spaceId", words) select 's1', repeat('x', 200) from generate_series(1, 500);
create table space_keys (id text primary key, "spaceId" text, version int, "masterKeyId" text, "wrappedKey" text);
create table bots (id text); insert into bots values ('b1');
create table never_used (id int);
alter table messages enable row level security;
alter table messages force row level security;
create policy "own space, TO read" on messages as restrictive for select to rakazo_app, "Odd ""role"
  using ("spaceId" = current_setting('app.space', true));
create policy anybody on spaces using (true);
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return str(s.getsockname()[1])


@unittest.skipUnless(BINS and shutil.which("node"), "no local Postgres or node")
@unittest.skipIf(os.geteuid() == 0, "Postgres does not run as root")
class Opens(MadeUpServer):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.pg = pathlib.Path(tmp.name)
        (cls.pg / "s").mkdir()
        cls.port = free_port()
        subprocess.run([f"{BINS[-1]}/initdb", "--no-sync", "-U", "postgres", "-A", "trust", "-D", str(cls.pg / "empty")],
                       check=True, stdout=subprocess.DEVNULL)
        shutil.copytree(cls.pg / "empty", cls.pg / "live")
        ctl = [f"{BINS[-1]}/pg_ctl", "-s", "-w", "-D", str(cls.pg / "live"), "-l", str(cls.pg / "live.log")]
        subprocess.run([*ctl, "-o", f"-p {cls.port} -k {cls.pg / 's'} -c listen_addresses='' -c fsync=off", "start"], check=True)
        cls.addClassCleanup(subprocess.run, [*ctl, "-m", "immediate", "stop"])
        cls.sql('create role rakazo_app nologin; create role "Odd ""role" nologin')

    @classmethod
    def sql(cls, text, db="postgres"):
        for statement in ([text] if db != "postgres" else text.split(";")):
            subprocess.run([f"{BINS[-1]}/psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", str(cls.pg / "s"), "-p", cls.port,
                            "-U", "postgres", "-d", db], input=statement, text=True, check=True)

    def setUp(self):
        super().setUp()
        self.put("bin/docker", DOCKER, 0o755)
        self.put("bin/sleep", "#!/bin/sh\n[ \"$1\" -gt 3 ] && exec /bin/sleep \"$1\"\nexit 0\n", 0o755)
        self.put("backup.env", "BACKUP_PASSPHRASE=\nMONOREPO_PAT=x\n")
        self.env.update(PGBIN=BINS[-1], TMP=str(self.tmp), SOCK=str(self.pg / "s"), LIVE_PORT=self.port, NEW_PORT=free_port())
        shutil.copytree(self.pg / "empty", self.tmp / "empty")
        self.addCleanup(subprocess.run, [str(self.tmp / "bin/docker"), "rm"], env=self.env)
        self.sql("create database p_platform_x; create database sticks_shared")
        self.addCleanup(self.sql, "drop database p_platform_x; drop database sticks_shared")
        self.sql(HUB, "p_platform_x")

    def sticks(self, sql=STICKS, key="the-content-key"):
        self.sql(sql, "sticks_shared")
        locked = subprocess.run(["node", "-e", LOCK, key, "s1", "s2"], check=True, capture_output=True, text=True).stdout.split()
        self.sql("".join(f"insert into space_keys values ('{s}', '{s}', 1, 'env', '{k}');" for s, k in zip(("s1", "s2"), locked)),
                 "sticks_shared")

    def the_set(self):
        self.backup()
        day, = (self.tmp / "nightly").iterdir()
        return day

    def written_again(self, day):
        """The list of sizes and checksums fits what is there: what was wrong was wrong when the copy was made."""
        (day / "MANIFEST.json").unlink()
        backupkit.write_manifest(str(day), day.name)

    def opens(self):
        done = self.run_script("restore_test.sh")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.tmp / "state/restore-last").read_text(), "yes\n")
        return done.stdout

    def fails(self, words):
        done = self.run_script("restore_test.sh")
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn(words, done.stderr)
        self.assertEqual((self.tmp / "state/restore-last").read_text(), "no\n")
        self.assertFalse((self.tmp / "new").exists())
        self.assertEqual(list((self.tmp / "work").glob("restore.*")), [])
        return done

    def test_both_databases_the_keys_and_the_archives_open(self):
        self.sticks()
        self.the_set()
        said = self.opens()
        for line in ("opening database p_platform_x", "table tabUser: 1 rows", "opening database sticks_shared",
                     "table messages: 500 rows", "chats: 2 of 2 open", "files of the hub: 1,", "files of the Sticks: 3,"):
            self.assertIn(line, said)
        self.assertNotIn("the-content-key", said)
        self.assertFalse((self.tmp / "new").exists())

    def test_a_locked_copy_in_parts_opens_too(self):
        self.put("backup.env", "BACKUP_PASSPHRASE=a long pass phrase\nMONOREPO_PAT=x\n")
        self.sticks()
        self.backup()
        clone = self.tmp / "clone"
        git = ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "clone", "-q", str(self.repo), str(clone)], check=True)
        day, = (p for p in clone.iterdir() if p.name != ".git")
        for name in ("hub-db-sticks_shared.pgdump.enc", "hub-db-p_platform_x.pgdump.enc", "engine-files.tar.enc"):
            self.assertGreater(len(backupkit.split_file(str(day / name), 1000)), 1, name)
        self.written_again(day)
        for args in (["add", "-A"], ["commit", "-qm", "x"], ["push", "-q"]):
            subprocess.run(git + args, check=True)
        self.assertIn("chats: 2 of 2 open", self.opens())

    def test_a_database_of_the_sticks_that_does_not_open(self):
        self.sticks()
        day = self.the_set()
        dump = day / "hub-db-sticks_shared.pgdump"
        dump.write_bytes(dump.read_bytes()[:-600])
        self.written_again(day)
        self.fails("sticks_shared")

    def test_a_database_of_the_sticks_that_is_not_there_or_empty(self):
        self.the_set()
        self.fails("restored database has no tables")
        self.sticks()
        day = self.the_set()
        (day / "hub-db-sticks_shared.pgdump").unlink()
        self.written_again(day)
        self.fails("no database of the Sticks")

    def test_a_content_key_that_is_not_the_one_the_chats_are_locked_with(self):
        self.sticks(key="another key")
        self.the_set()
        self.assertNotIn("another key", self.fails("opens 0 of 2 of the keys").stderr)

    def test_chats_whose_keys_are_lost(self):
        self.sticks()
        self.sql("delete from space_keys", "sticks_shared")
        self.the_set()
        self.fails("opens 0 of 0 of the keys")

    def test_an_archive_that_stops_halfway(self):
        self.sticks()
        for name in ("hub-files.tar", "engine-files.tar"):
            shutil.rmtree(self.tmp / "nightly", ignore_errors=True)
            (self.tmp / "state/last-fingerprint-local").unlink(missing_ok=True)
            self.put("volumes/hubvol/sites/big.txt", "x" * 5000)
            self.put("volumes/enginevol/home/sticks/s1/big.txt", "x" * 5000)
            day = self.the_set()
            whole = (day / name).read_bytes()
            (day / name).write_bytes(whole[: whole.index(b"x" * 600) + 700])
            self.written_again(day)
            self.fails(name + " in set")

    def test_a_disk_that_has_no_room_for_it(self):
        self.sticks()
        self.the_set()
        self.put("bin/df", "#!/bin/sh\necho Avail\necho 2147483700\n", 0o755)
        self.fails("not enough free disk")


class Roles(unittest.TestCase):
    def test_the_roles_that_row_rules_name(self):
        rules = ["CREATE POLICY a ON public.t TO rakazo_app USING ((x = 'TO nobody'::text));",
                 'CREATE POLICY "b, TO c" ON "S".t AS RESTRICTIVE FOR SELECT TO "Odd ""role", rakazo_app USING (true);',
                 "CREATE POLICY everybody ON public.t USING ((a = 'x'::text)); -- TO nobody", "  TO nobody"]
        self.assertEqual(backupkit.policy_roles(rules), ['"Odd ""role"', "rakazo_app"])


if __name__ == "__main__":
    unittest.main()
