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
"""Putting the nightly backup back on a new server (agent queue item 681): backup/bring_back.sh, its two actions in
pulsar_deploy_run.sh and the workflow. A made-up server with a real Postgres is copied by backup.sh itself, lost, and put
back. Needs root and Docker, and a computer without a hub: elsewhere those tests are skipped.
    sudo python3 -W ignore platform/scripts/tests/test_bring_back.py"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import time
import unittest

import yaml

from test_backup_whole import BACKUP, CURL, ROOT, MadeUpServer

WRAPPER = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text(encoding="utf-8")
BUILD = (ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8")
BACK = (ROOT / ".github/workflows/bring-back.yml").read_text(encoding="utf-8")
STEPS = (ROOT / "platform/backup/BRING-BACK.md").read_text(encoding="utf-8")
PG = "postgres:17-alpine"
VOLUMES = ("platform_control-db-data", "platform_pulsar-hub-data", "sticks-engine_sticks-engine-data")
COMPOSE = """name: platform
services:
  db:
    image: %s
    environment: {POSTGRES_PASSWORD: "${DB_PASSWORD:?}"}
    volumes: [control-db-data:/var/lib/postgresql/data]
    networks: {default: {}, rokct_db: {aliases: [platform-db]}}
volumes: {control-db-data: }
networks: {rokct_db: {external: true}}
""" % PG
# What our databases have that a dump doesn't make by itself: a hub login of its own, an owner without a login, rules per
# business that name a role, rights on the database itself, names that need quotes, and a business's own database from
# before there was one site for all.
MAKE = """
CREATE ROLE p_platform_x LOGIN PASSWORD 'it''s "made" up';
CREATE ROLE rakazo_app NOLOGIN;
CREATE ROLE "Odd-Name" NOLOGIN;
CREATE DATABASE p_platform_x OWNER p_platform_x;
CREATE ROLE p_sp_x LOGIN PASSWORD 'older';
CREATE DATABASE p_sp_x OWNER p_sp_x;
CREATE DATABASE sticks_shared;
GRANT CONNECT ON DATABASE sticks_shared TO rakazo_app;
\\c p_platform_x p_platform_x
CREATE TABLE "tabPulsar Document" (tenant text, name text);
INSERT INTO "tabPulsar Document" SELECT 'bakery', 'customer ' || g FROM generate_series(1, 500) g;
ALTER TABLE "tabPulsar Document" ENABLE ROW LEVEL SECURITY;
CREATE POLICY mine ON "tabPulsar Document" USING (tenant = current_setting('x.t', true)) WITH CHECK (true);
\\c sticks_shared postgres
CREATE TABLE messages (id int, blocks text);
INSERT INTO messages VALUES (1, 'sealed');
GRANT SELECT, INSERT ON messages TO rakazo_app;
ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
CREATE POLICY seen ON messages FOR SELECT TO rakazo_app, "Odd-Name" USING (true);
CREATE TABLE odd (id int);
ALTER TABLE odd OWNER TO "Odd-Name";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO rakazo_app;
"""


def sh(*args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def can_try():
    if os.geteuid() != 0 or not shutil.which("docker") or sh("docker", "info").returncode:
        return "needs root and Docker"
    if sh("docker", "ps", "-aq", "--filter", "name=^platform-").stdout or \
            any(sh("docker", "volume", "inspect", v).returncode == 0 for v in VOLUMES):
        return "this computer has a hub"
    return ""


def clear():
    ids = sh("docker", "ps", "-aq", "--filter", "name=^platform-", "--filter", "name=^rokct-sticks-engine$").stdout.split()
    if ids:
        sh("docker", "rm", "-f", *ids)
    sh("docker", "volume", "rm", "-f", *VOLUMES)
    sh("docker", "network", "rm", "platform_default", "rokct_db", "rokct_tenants", "rokct_models", "rokct_cold")


class BringBack(MadeUpServer):
    """Everything that is asked before a server is touched, with a real copy and the real password."""

    def setUp(self):
        why = can_try()
        if why:
            self.skipTest(why)
        super().setUp()
        self.addCleanup(clear)
        os.remove(self.tmp / "bin/docker")  # the real one from here on
        self.put("bin/curl", CURL, 0o755)
        self.lost_server()
        self.platform = self.tmp / "new/platform"
        self.settings()
        self.put("new/platform/docker-compose.yml", COMPOSE)
        self.env.update(ROKCT_BRING_BACK_STATE=str(self.tmp / "etc/bring-back"), ROKCT_BRING_BACK_LOG=str(self.tmp / "log"))
        self.env.pop("ROKCT_BACKUP_ENV")

    def lost_server(self):
        """A server with data, copied by our own nightly backup, and then gone."""
        for v in VOLUMES:
            sh("docker", "volume", "create", v)
        sh("docker", "run", "-d", "--name", "platform-db-1", "-e", "POSTGRES_PASSWORD=old", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
           "-v", VOLUMES[0] + ":/var/lib/postgresql/data", PG)
        self.wait_db()
        made = sh("docker", "exec", "-i", "platform-db-1", "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "postgres", input=MAKE)
        self.assertEqual(made.returncode, 0, made.stderr)
        files = r"""mkdir -p /h/sites/platform.x.test /h/files /e/secrets /e/home/sticks/s1
            printf '{"db_name": "p_platform_x", "db_password": "it'"'"'s \\"made\\" up"}' >/h/sites/platform.x.test/site_config.json
            mkdir /h/sites/sp.x.test; echo '{"db_name": "p_sp_x", "db_password": "older"}' >/h/sites/sp.x.test/site_config.json
            echo contract >/h/files/contract.txt; chown -R 999:999 /h
            echo key >/e/secrets/content_key; echo report >/e/home/sticks/s1/report.txt
            chown -R 200001:200001 /e/home/sticks/s1; chmod 700 /e/home/sticks/s1"""
        sh("docker", "run", "--rm", "-v", VOLUMES[1] + ":/h", "-v", VOLUMES[2] + ":/e", "alpine:3.20", "sh", "-c", files, check=True)
        sh("docker", "run", "-d", "--name", "platform-app-1", "-v", VOLUMES[1] + ":/srv/pulsar", "alpine:3.20", "sleep", "600", check=True)
        sh("docker", "run", "-d", "--name", "rokct-sticks-engine", "-v", VOLUMES[2] + ":/data", "alpine:3.20", "sleep", "600", check=True)
        self.backup()
        clear()

    def wait_db(self):
        for _ in range(60):
            if sh("docker", "exec", "platform-db-1", "pg_isready", "-h", "127.0.0.1", "-U", "postgres").returncode == 0:
                return
            time.sleep(1)
        self.fail("no Postgres")

    def settings(self, password="a long pass phrase", site="platform.x.test"):
        self.put("new/platform/.env", f"DB_PASSWORD=new\nSITE_NAME={site}\nTENANT_DOMAIN=x.test\nBACKUP_PASSPHRASE={password}\nMONOREPO_PAT=x\n")

    def bring(self, *args):
        done = sh("bash", str(BACKUP / "bring_back.sh"), *args, env=self.env, cwd=self.platform)
        for secret in ("a long pass phrase", '"made"', "p_platform_x", "content_key"):
            self.assertNotIn(secret, done.stdout + done.stderr)  # the log is public
        return done

    def untouched(self):
        self.assertEqual(sh("docker", "ps", "-aq", "--filter", "name=^platform-").stdout, "")
        for v in VOLUMES:
            self.assertNotEqual(sh("docker", "volume", "inspect", v).returncode, 0, v)

    def sql(self, db, query, *more):
        return sh("docker", "exec", *more, "platform-db-1", "psql", "-X", "-At", "-h", "127.0.0.1", "-U",
                  "p_platform_x" if more else "postgres", "-d", db, "-c", query).stdout.strip()

    def test_all_of_it(self):
        # refused, with nothing touched
        self.settings(password="another one")
        done = self.bring("put-back")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("does not open the copy", done.stderr)
        self.settings(site="platform.y.test")
        self.assertIn("another address", self.bring("put-back").stderr)
        self.settings()
        self.assertIn("there is no copy of 2020-01-01", self.bring("look", "2020-01-01").stderr)
        self.untouched()
        look = self.bring("look")
        self.assertEqual(look.returncode, 0, look.stdout + look.stderr)
        self.assertIn("3 databases", look.stdout)
        self.assertIn("nothing was changed", look.stdout)
        self.untouched()

        # an earlier try that was cut off halfway starts over, and only then may what it left behind go
        for v in VOLUMES:
            sh("docker", "volume", "create", v)
        self.assertIn("data of a hub", self.bring("put-back").stderr)
        self.put("etc/bring-back", "phase=working\n")
        self.put("work/bring-back.old/open/x.pgdump", "opened")
        done = self.bring("put-back")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("starts over", done.stdout)
        self.assertEqual(list((self.tmp / "work").iterdir()), [], "an opened copy was left lying about")

        # the databases, their owners, rights and rules
        self.assertEqual(self.sql("p_platform_x", 'SELECT count(*) FROM "tabPulsar Document"'), "500")
        self.assertEqual(self.sql("sticks_shared", "SELECT blocks FROM messages"), "sealed")
        self.assertEqual(self.sql("postgres", "SELECT string_agg(rolname || ' ' || rolcanlogin || rolsuper || rolbypassrls, ',' ORDER BY rolname) "
                                  "FROM pg_roles WHERE rolname !~ '^(pg_|postgres$)'"),
                         "Odd-Name falsefalsefalse,p_platform_x truefalsefalse,p_sp_x truefalsefalse,rakazo_app falsefalsefalse")
        self.assertEqual(self.sql("postgres", "SELECT has_database_privilege('rakazo_app', 'sticks_shared', 'CONNECT')"), "t")
        self.assertEqual(self.sql("sticks_shared", "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'odd'"), "Odd-Name")
        self.assertEqual(self.sql("sticks_shared", "SELECT roles::text FROM pg_policies"), '{Odd-Name,rakazo_app}')
        # the hub signs in with the password of its own files, and still sees only the business it asks for
        me = ("-e", "PGPASSWORD=it's \"made\" up")
        ip = sh("docker", "inspect", "-f", "{{.NetworkSettings.Networks.platform_default.IPAddress}}", "platform-db-1").stdout.strip()
        seen = sh("docker", "exec", *me, "platform-db-1", "psql", "-X", "-At", "-h", ip, "-U", "p_platform_x", "-d", "p_platform_x", "-c",
                  'SELECT count(*) FROM "tabPulsar Document"')
        self.assertEqual((seen.returncode, seen.stdout.strip()), (0, "500"), seen.stderr)
        older = sh("docker", "exec", "-e", "PGPASSWORD=older", "platform-db-1", "psql", "-X", "-At", "-h", ip, "-U", "p_sp_x", "-c", "SELECT 1")
        self.assertEqual(older.stdout.strip(), "1", older.stderr)

        # the files, with their owners
        files = sh("docker", "run", "--rm", "-v", VOLUMES[1] + ":/h", "-v", VOLUMES[2] + ":/e", "alpine:3.20", "sh", "-c",
                   "cat /h/files/contract.txt /e/secrets/content_key /e/home/sticks/s1/report.txt; "
                   "stat -c '%u %a' /h/files/contract.txt /e/home/sticks/s1 /e/home/sticks/s1/report.txt").stdout.split("\n")
        self.assertEqual(files[:6], ["contract", "key", "report", "999 644", "200001 700", "200001 644"])
        labels = json.loads(sh("docker", "volume", "inspect", VOLUMES[1]).stdout)[0]["Labels"]
        self.assertEqual(labels["com.docker.compose.project"], "platform")

        # the settings that stood only on the lost server; the others stay
        env = (self.platform / ".env").read_text()
        for line in ("PULSAR_MULTI_TENANT=1", "PULSAR_TENANT_BASE_DOMAIN=x.test", "BUSINESS_BASE_DOMAIN=x.test", "DB_PASSWORD=new"):
            self.assertIn(line + "\n", env)
        self.assertEqual((self.platform / ".env").stat().st_mode & 0o077, 0)
        self.assertEqual((self.platform / "sites/routes/businesses.list").read_text(), "sp.x.test\n")

        # never twice, and never beside a hub
        self.assertIn("already on this server", self.bring("put-back").stderr)
        (self.tmp / "etc/bring-back").write_text("phase=working\n")
        sh("docker", "run", "-d", "--name", "platform-app-1", "alpine:3.20", "sleep", "60")
        self.assertIn("has a hub or an engine already", self.bring("put-back").stderr)
        self.assertEqual(self.sql("p_platform_x", 'SELECT count(*) FROM "tabPulsar Document"'), "500")


class FirstNight(MadeUpServer):
    """The new server's own nightly backup never takes the place of the copy it was made from."""

    def today(self):
        return sh("git", "-C", str(self.repo), "log", "-1", "--format=%H", "main").stdout

    def test_todays_copy_of_the_lost_server_stays(self):
        self.backup()
        before = self.today()
        shutil.rmtree(self.tmp / "state")  # another server
        self.put("volumes/hubvol/sites/site_config.json", '{"empty": "hub"}')
        self.assertIn("another server's: it stays", self.backup())
        self.assertEqual(self.today(), before)
        self.assertEqual((self.tmp / "state/backup-last").read_text(), "later\n")
        self.assertFalse((self.tmp / "state/backup-at").exists())
        self.assertFalse((self.tmp / "state/backup-good").exists())

    def test_the_same_server_replaces_its_own(self):
        self.backup()
        before = self.today()
        self.put("volumes/hubvol/more.txt", "x")
        self.assertIn("pushed to", self.backup())
        self.assertNotEqual(self.today(), before)


class TheWay(unittest.TestCase):
    def test_a_server_with_a_hub_is_refused_before_anything_is_sent(self):
        run = [line.strip() for line in BACK.split("run: |")[1].split("- name:")[0].splitlines()]
        self.assertLess(run.index(". platform/scripts/vps_ssh.sh"), run.index("RUN is-new"))
        first = next(i for i, line in enumerate(run) if re.search(r"\bRUN (?!is-new)", line) and not line.startswith("#"))
        self.assertGreater(first, run.index("RUN is-new"))
        self.assertIn("set -eo pipefail", run)

    def test_the_tools_suit_our_files(self):
        """Ubuntu's own packages, on an empty Ubuntu: is their Docker new enough for our compose files? On GitHub only."""
        line = WRAPPER.split("# tools of a new server")[1].split("\n")[1].split("||")[0].split("export DEBIAN_FRONTEND=noninteractive && ")[1]
        self.assertIn("apt-get install -y -qq docker.io docker-compose-v2", line)
        if os.environ.get("GITHUB_ACTIONS") != "true":
            self.skipTest("on GitHub only")
        check = line + ("&& cd /p && for v in DB_PASSWORD ADMIN_PASSWORD STICKS_DB_PASSWORD STICKS_GATEWAY_KEY; do export $v=x; done && "
                        "docker compose config -q && docker compose -f docker-compose.sticks-engine.yml config -q && echo suits")
        done = sh("docker", "run", "--rm", "-v", f"{ROOT}/platform:/p:ro", "-e", "DEBIAN_FRONTEND=noninteractive", "ubuntu:24.04", "bash", "-c", check)
        self.assertIn("suits", done.stdout, done.stderr[-2000:])

    def test_only_by_hand(self):
        self.assertEqual(list(yaml.safe_load(BACK)[True]), ["workflow_dispatch"])

    def test_it_sends_the_same_files_as_the_update(self):
        files = re.compile(r"tar -C platform -cz (.*?)\| RUN extract-platform", re.S)
        self.assertEqual(files.search(BACK)[1].split(), files.search(BUILD)[1].split())

    def test_the_names_are_the_compose_files_own(self):
        script = (BACKUP / "bring_back.sh").read_text()
        hub = yaml.safe_load((ROOT / "platform/docker-compose.yml").read_text())
        self.assertIn("pulsar-hub-data:/srv/pulsar", hub["services"]["app"]["volumes"])
        self.assertIn("control-db-data:/var/lib/postgresql/data", hub["services"]["db"]["volumes"])
        engine = hub["volumes"]["sticks-engine-data"]["name"]
        for name in ("platform_control-db-data", "platform_pulsar-hub-data", engine):
            self.assertIn("=" + name + "\n", script)
        for setting in ("PULSAR_MULTI_TENANT", "PULSAR_TENANT_BASE_DOMAIN", "BUSINESS_BASE_DOMAIN"):
            self.assertIn(setting, (ROOT / "platform/scripts/one_site_switch.sh").read_text().split("OUR_KEYS=")[1].split("\n")[0])
            self.assertIn(setting + "=", script)

    def test_an_update_waits_until_it_is_through(self):
        update = WRAPPER.split("\ncontrol-plane)\n")[1].split(";;")[0]
        self.assertLess(update.index("not_on_half_a_copy"), update.index("CONTROL_PLANE"))
        self.assertIn("/etc/rokct/bring-back", WRAPPER.split("not_on_half_a_copy() {")[1].split("\n}")[0])
        self.assertIn("ROKCT_BRING_BACK_STATE:-/etc/rokct/bring-back}", (BACKUP / "bring_back.sh").read_text())

    def test_the_steps_name_buttons_that_are_there(self):
        names = {yaml.safe_load(p.read_text(encoding="utf-8"))["name"] for p in (ROOT / ".github/workflows").glob("*.yml")}
        asked = set(re.findall(r'\*\*Actions, "([^"]+)"\*\*', STEPS))
        self.assertIn("Bring the server back", asked)
        self.assertLessEqual(asked, names)


del MadeUpServer  # its own tests run in their own file

if __name__ == "__main__":
    unittest.main()
