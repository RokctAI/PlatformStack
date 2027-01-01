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

"""The clean start (scripts/fresh_start.sh) on a made-up server: the real hub image and a real Postgres, moved to one site
for every business, with three businesses, a customer, a project, a coupon, a chat and files. It must refuse without a fresh
copy, with other counts and with money on the books; empty everything; keep the settings and the engine's secrets; bring our
own businesses back with the job that is there for it; put everything back when a step fails; and go back afterwards.

    FRESH_HUB_IMAGE=pulsar-hub:check sudo -E python3 -W ignore platform/scripts/tests/test_fresh_start.py
FRESH_ENGINE_IMAGE names a real engine image; without it a small stand-in answers the engine's inner calls. Needs root and
Docker, and a computer without a hub: elsewhere the tests that need them are skipped."""
import datetime
import io
import json
import os
import pathlib
import re
import subprocess
import tarfile
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "platform/scripts/fresh_start.sh"
WRAPPER = (ROOT / "platform/scripts/pulsar_deploy_run.sh").read_text(encoding="utf-8")
HUB, REAL_ENGINE = os.environ.get("FRESH_HUB_IMAGE", ""), os.environ.get("FRESH_ENGINE_IMAGE", "")
PG = os.environ.get("FRESH_DB_IMAGE") or "postgres:16"
ENGINE = "rokct-sticks-engine"
VOLUMES = ("platform_control-db-data", "platform_pulsar-hub-data", "sticks-engine_sticks-engine-data")
NETWORKS = ("rokct_tenants", "rokct_db")
SITE, DB_WORD, ADMIN_WORD = "platform.x.test", "db-word-not-for-logs", "admin-word-not-for-logs"

COMPOSE = """name: platform
services:
  db:
    image: %(pg)s
    environment: {POSTGRES_PASSWORD: "${DB_PASSWORD:?}"}
    volumes: [control-db-data:/var/lib/postgresql/data]
    networks: {default: {}, rokct_db: {aliases: [platform-db]}}
  app:
    image: %(hub)s
    command: ["serve"]
    environment:
      IGNITION_DB_HOST: db
      IGNITION_DB_PORT: "5432"
      IGNITION_DB_ROOT_USER: postgres
      IGNITION_DB_ROOT_PASSWORD: ${DB_PASSWORD:?}
      IGNITION_ADMIN_PASSWORD: ${ADMIN_PASSWORD:?}
      IGNITION_ADMIN_EMAIL: ${ADMIN_EMAIL:-}
      STICKS_TENANT: hub
      STICKS_PULSAR_ADVERTISE: http://hub-app:8001
      STICKS_TENANT_COMPANY: Sticks Platforms
      HUB_COMPANY_NAME: Sticks Platforms
      HUB_COMPANY_ABBR: SP
      HUB_COMPANY_CURRENCY: ZAR
      HUB_COMPANY_COUNTRY: South Africa
      PULSAR_SITE: platform.x.test
      PULSAR_MULTI_TENANT: ${PULSAR_MULTI_TENANT:-}
      PULSAR_TENANT_BASE_DOMAIN: ${PULSAR_TENANT_BASE_DOMAIN:-}
    volumes: [pulsar-hub-data:/srv/pulsar, sticks-engine-data:/sticks-engine:ro]
    networks: {default: {}, rokct_tenants: {aliases: [hub-app]}}
volumes:
  control-db-data:
  pulsar-hub-data:
  sticks-engine-data: {external: true, name: sticks-engine_sticks-engine-data}
networks: {rokct_db: {external: true}, rokct_tenants: {external: true}}
"""
ENGINE_COMPOSE = """name: sticks-engine
services:
  sticks-engine:
    container_name: rokct-sticks-engine
    image: %(image)s
    %(stand_in)s
    environment:
      STICKS_DB_HOST: platform-db
      STICKS_DB_PASSWORD: ${STICKS_DB_PASSWORD:?}
      STICKS_ENGINE_URL: https://platform.x.test/sticks-engine
      STICKS_PULSAR_URL: http://hub-app:8000
      STICKS_GATEWAY_URL: http://127.0.0.1:9/gateway
      STICKS_GATEWAY_KEY: made-up
      STICKS_HUB_TEAM_SPACE: "1"
    volumes: [sticks-engine-data:/data%(more)s]
    networks: {rokct_db: {}, rokct_tenants: {aliases: [sticks-engine]}}
volumes: {sticks-engine-data: {external: true, name: sticks-engine_sticks-engine-data}}
networks: {rokct_db: {external: true}, rokct_tenants: {external: true}}
"""
STAND_IN = r"""
import json, os, pathlib, secrets, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import psycopg
word = pathlib.Path("/data/secrets/engine_secret")
word.parent.mkdir(parents=True, exist_ok=True)
for name in ("engine_secret", "content_key"):
    if not (word.parent / name).exists():
        (word.parent / name).write_text(secrets.token_hex(8))
        os.chmod(word.parent / name, 0o644)
def ask(db, sql, *a):
    with psycopg.connect(host="platform-db", user="postgres", password=os.environ["STICKS_DB_PASSWORD"], dbname=db, autocommit=True) as c:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else []
while True:
    try:
        if not ask("postgres", "SELECT 1 FROM pg_database WHERE datname = 'sticks_shared'"):
            ask("postgres", "CREATE DATABASE sticks_shared")
        break
    except psycopg.OperationalError:
        time.sleep(1)
ask("sticks_shared", "CREATE TABLE IF NOT EXISTS sticks_tenants (tenant text PRIMARY KEY, site text, org_id text)")
ask("sticks_shared", "CREATE TABLE IF NOT EXISTS bots (id text)")
ask("sticks_shared", "CREATE TABLE IF NOT EXISTS messages (id text, words text)")
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self): self.say(200, {"ok": True})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.headers.get("Authorization") != "Bearer " + word.read_text().strip(): return self.say(401, {})
        if self.path == "/internal/drain": return self.say(200, {"active_runs": 0})
        if self.path == "/internal/tenants":
            ask("sticks_shared", "INSERT INTO sticks_tenants VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", body["tenant"], body["site"], secrets.token_hex(4))
            return self.say(200, {"tenant": body["tenant"], "organization": ask("sticks_shared", "SELECT org_id FROM sticks_tenants WHERE tenant = %s", body["tenant"])[0][0]})
        self.say(200, {"ok": True})
    def say(self, code, body):
        text = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(text))); self.end_headers(); self.wfile.write(text)
ThreadingHTTPServer(("0.0.0.0", 3100), H).serve_forever()
"""
FAKE_CURL = r"""#!/usr/local/bin/python3
import sys, urllib.request
a = sys.argv[1:]
req = urllib.request.Request(a[-1], method=a[a.index("-X") + 1], data=b"")
req.add_header(*[x.strip() for x in a[a.index("-H") + 1].split(":", 1)])
print(urllib.request.urlopen(req, timeout=15).read().decode())
"""
# What pulsar-deploy-run own-businesses-add runs inside the hub.
OWN = WRAPPER.split("own-businesses-look | own-businesses-add | coupon-ends-look | coupon-ends-set)")[1].split("<<'PY' 2>/dev/null\n")[1].split("\nPY\n")[0]
DATA = """
INSERT INTO "tabPulsar Document" (tenant, doctype, name, data) VALUES
 ('cortex', 'Customer', 'Naledi Bakery', '{"name": "Naledi Bakery", "customer_name": "Naledi Bakery"}'),
 ('cortex', 'Project', 'PROJ-1', '{"name": "PROJ-1", "project_name": "A tender"}'),
 ('cortex', 'Pulsar User', 'naledi@x.test', '{"name": "naledi@x.test", "enabled": 1}'),
 ('cortex', 'Pulsar User', 'liam@x.test', '{"name": "liam@x.test", "enabled": 1, "is_stick": 1}');
"""


def sh(*args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def why_not():
    if os.geteuid() != 0 or sh("docker", "info").returncode:
        return "needs root and Docker"
    if not HUB:
        return "FRESH_HUB_IMAGE names no hub image"
    if sh("docker", "ps", "-aq", "--filter", "name=^platform-", "--filter", "name=^%s$" % ENGINE).stdout or \
            any(sh("docker", "volume", "inspect", v).returncode == 0 for v in VOLUMES):
        return "this computer has a hub"
    return ""


def clear():
    ids = sh("docker", "ps", "-aq", "--filter", "name=^platform-", "--filter", "name=^%s$" % ENGINE).stdout.split()
    if ids:
        sh("docker", "rm", "-f", *ids)
    sh("docker", "volume", "rm", "-f", *VOLUMES)
    sh("docker", "network", "rm", "platform_default", *NETWORKS)


class FreshStart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        why = why_not()
        if why and HUB:  # an image was named, so a skip would look like a pass
            raise RuntimeError("can't be tried: " + why)
        if why:
            raise unittest.SkipTest(why)
        cls.addClassCleanup(clear)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = pathlib.Path(tmp.name)
        os.chmod(cls.tmp, 0o755)
        cls.dir = cls.tmp / "platform"
        cls.put("platform/docker-compose.yml", COMPOSE % {"pg": PG, "hub": HUB})
        cls.put("engine/engine.py", STAND_IN)
        cls.put("engine/curl", FAKE_CURL, 0o755)
        own = 'entrypoint: ["python", "-u", "/stand-in/engine.py"]\n    healthcheck: {test: ["CMD", "python", "-c", ' \
              '"import urllib.request as u; u.urlopen(\'http://127.0.0.1:3100/health\')"], interval: 2s, retries: 60}'
        more = ", %s:/stand-in:ro, %s:/usr/local/bin/curl:ro" % (cls.tmp / "engine", cls.tmp / "engine/curl")
        cls.put("platform/docker-compose.sticks-engine.yml", ENGINE_COMPOSE % {
            "image": REAL_ENGINE or HUB, "stand_in": "" if REAL_ENGINE else own, "more": "" if REAL_ENGINE else more})
        cls.put("platform/sticks-engine.env", "STICKS_DB_PASSWORD=%s\n" % DB_WORD)
        cls.put("platform/.env", "DB_PASSWORD=%s\nADMIN_PASSWORD=%s\nADMIN_EMAIL=ray@x.test\nSITE_NAME=%s\nTENANT_DOMAIN=x.test\n"
                % (DB_WORD, ADMIN_WORD, SITE))
        cls.put("backup.env", "BACKUP_PASSPHRASE=made up\n")
        cls.env = dict(os.environ, FRESH_BACKUPS=str(cls.tmp / "backups"), FRESH_STATE_DIR=str(cls.tmp / "state"),
                       FRESH_LOCK=str(cls.tmp / "lock"), FRESH_WORK_BASE=str(cls.tmp), ROKCT_BACKUP_STATE=str(cls.tmp / "copy"),
                       ROKCT_BACKUP_ENV=str(cls.tmp / "backup.env"))
        cls.old_server()

    @classmethod
    def put(cls, name, text, mode=0o644):
        path = cls.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.chmod(path, mode)

    @classmethod
    def compose(cls, *args, **kw):
        done = sh("docker", "compose", *args, cwd=cls.dir, **kw)
        if done.returncode:
            raise AssertionError("%s\n%s\n%s" % (args[:3], done.stdout[-1500:], done.stderr[-3000:]))
        return done.stdout

    @classmethod
    def in_hub(cls, *args, multi=True, **kw):
        more = ["-e", "PULSAR_MULTI_TENANT=1", "-e", "PULSAR_TENANT_BASE_DOMAIN=x.test"] if multi else []
        return cls.compose("run", "--rm", "--no-deps", "-T", "--user", "999:999", "--entrypoint", "python", *more, "-e",
                           "IGNITION_SITE=" + SITE, "-e", "PULSAR_SITE_CONFIG=/srv/pulsar/sites/%s/site_config.json" % SITE,
                           "app", *args, **kw)

    @classmethod
    def own_businesses(cls):  # as pulsar-deploy-run does, inside the running hub
        out = cls.compose("exec", "-T", "-u", "pulsar", "-e", "STICKS_ENGINE_URL=http://sticks-engine:3100", "-e",
                          "STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret", "-e", "STICKS_PULSAR_LISTEN=0.0.0.0:8001",
                          "-e", "PULSAR_SITE_CONFIG=/srv/pulsar/sites/%s/site_config.json" % SITE,
                          "app", "python", "-", "own-businesses-add", input=OWN)
        if "made now: supacharge, cortex, polaris" not in out:
            raise AssertionError(out)

    @classmethod
    def healthy(cls, name):
        for _ in range(240):
            if sh("docker", "inspect", "-f", "{{.State.Health.Status}}", name).stdout.strip() == "healthy":
                return
            time.sleep(1)
        raise AssertionError("%s is not healthy: %s" % (name, sh("docker", "logs", "--tail", "40", name).stderr[-3000:]))

    @classmethod
    def old_server(cls):
        for v in VOLUMES[2:]:
            sh("docker", "volume", "create", v)
        for n in NETWORKS:
            sh("docker", "network", "create", n)
        cls.compose("up", "-d", "db")
        for _ in range(60):
            if sh("docker", "exec", "platform-db-1", "pg_isready", "-h", "127.0.0.1", "-U", "postgres").returncode == 0:
                break
            time.sleep(1)
        cls.compose("-f", "docker-compose.sticks-engine.yml", "--env-file", "sticks-engine.env", "up", "-d")
        cls.compose("run", "--rm", "--no-deps", "-T", "--entrypoint", "sh", "app", "-c",
                    "mkdir -p /srv/pulsar/sites /srv/pulsar/logs; echo '{\"db_type\": \"postgres\"}' >/srv/pulsar/sites/common_site_config.json; "
                    ": >/srv/pulsar/sites/apps.txt; chown -R 999:999 /srv/pulsar")
        ign = ("-m", "pulsar.ignition", "--root", "/srv/pulsar")
        cls.in_hub(*ign, "new-site", SITE, "--persona", "control", "--engine", "pulsar", multi=False)
        cls.in_hub("-c", "import json; p='/srv/pulsar/sites/%s/site_config.json'; c=json.load(open(p)); c.update(app_role='control', "
                   "tenant_domain='x.test', tenant_engine='pulsar', by_hand='kept'); json.dump(c, open(p, 'w')); import os; "
                   "os.makedirs('/srv/pulsar/files/tenants/cortex'); open('/srv/pulsar/files/tenants/cortex/contract.txt', 'w').write('old')" % SITE)
        cls.in_hub("-m", "pulsar.business_mode_move", "--apply", "--files", multi=False)
        cls.in_hub(*ign, "migrate", SITE, "--engine", "pulsar")
        cls.in_hub("-m", "pulsar.engine_spaces", "platform", "--no-engine")
        cls.in_hub("-m", "pulsar.engine_spaces", "platform-admin")
        with open(cls.dir / ".env", "a") as f:
            f.write("PULSAR_MULTI_TENANT=1\nPULSAR_TENANT_BASE_DOMAIN=x.test\n")
        cls.healthy(ENGINE)
        cls.compose("up", "-d", "app")
        cls.healthy("platform-app-1")
        cls.own_businesses()
        cls.hub_db = cls.sql("postgres", "SELECT datname FROM pg_database WHERE datname LIKE 'p\\_%'")
        cls.sql(cls.hub_db, DATA)
        if not REAL_ENGINE:
            cls.sql("sticks_shared", "INSERT INTO messages VALUES ('1', 'an old chat'); INSERT INTO bots VALUES ('ethan')")
        sh("docker", "exec", "-u", "0", ENGINE, "sh", "-c", "mkdir -p /data/home/sticks/s1 && echo old >/data/home/sticks/s1/report.txt")

    @classmethod
    def sql(cls, db, query):
        done = sh("docker", "exec", "-i", "platform-db-1", "psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", db, input=query)
        if done.returncode:
            raise AssertionError(done.stderr)
        return done.stdout.strip()

    def go(self, *args, **more):
        done = sh("bash", str(SCRIPT), *args, cwd=self.dir, env=dict(self.env, **more))
        text = done.stdout + done.stderr
        for word in (DB_WORD, ADMIN_WORD, "@", "Naledi", self.hub_db, "made up"):
            self.assertNotIn(word, text)  # the log is public
        return done.returncode, text

    def copied(self, ago=60):
        self.put("copy/last-fingerprint", "x")
        self.put("copy/backup-last", "yes\n")
        self.put("copy/backup-good", "%d\n" % (time.time() - ago))

    def words(self, businesses=4, people=6):
        return "fresh start %s with %d businesses and %d people" % (datetime.datetime.now(datetime.timezone.utc).date(), businesses, people)

    def there(self):
        q = "SELECT count(*) FROM \"tabPulsar Document\" WHERE doctype = '%s'"
        return [self.sql(self.hub_db, q % d) for d in ("Customer", "Project", "Business", "Subscription Voucher")]

    def files(self):
        return sh("docker", "run", "--rm", "-v", VOLUMES[1] + ":/h:ro", "-v", VOLUMES[2] + ":/e:ro", "--entrypoint", "sh", HUB, "-c",
                  "ls /h/files/tenants/cortex /e/home/sticks/s1; sha256sum /e/secrets/content_key /e/secrets/engine_secret").stdout

    def test_all_of_it(self):
        before, files = self.there(), self.files()
        self.assertEqual(before, ["4", "1", "4", "1"])
        self.assertIn("contract.txt", files)
        self.assertIn("report.txt", files)

        # refused, with nothing touched: no copy, an old copy, no words, other counts, money, beside an update
        for ago in (None, 4 * 3600):
            if ago:
                self.copied(ago)
            code, text = self.go("look")
            self.assertNotEqual(code, 0)
            self.assertIn("run the nightly backup first", text)
        self.copied()
        code, text = self.go("look")
        self.assertEqual(code, 0, text)
        self.assertIn(self.words(), text)
        for words in ("", "yes", self.words().replace("20", "19", 1)):
            self.assertIn("nothing done", self.go("start", words)[1])
        self.assertIn("not what was counted", self.go("start", self.words(people=5))[1])
        self.sql(self.hub_db, "INSERT INTO \"tabPulsar Document\" (tenant, doctype, name, data) VALUES ('sticks-platforms', 'Plan Payment', 'x', '{}')")
        self.assertIn("records of real money", self.go("start", self.words())[1])
        self.sql(self.hub_db, "DELETE FROM \"tabPulsar Document\" WHERE doctype = 'Plan Payment'")
        held = subprocess.Popen(["flock", str(self.tmp / "lock"), "sleep", "30"])
        time.sleep(1)
        self.assertIn("an update or a backup is running", self.go("start", self.words())[1])
        held.kill()
        subprocess.run(["pkill", "-f", "^sleep 30$"])
        self.assertIn("no clean start to go back from", self.go("back", "go back %s and lose what came after" % self.words()[12:22])[1])
        self.assertEqual((self.there(), self.files()), (before, files))

        # a step that fails halfway puts everything back
        self.put("platform/docker-compose.override.yml", "services: {app: {environment: {IGNITION_ADMIN_EMAIL: 'nobody'}}}\n")
        code, text = self.go("start", self.words())
        os.remove(self.dir / "docker-compose.override.yml")
        self.assertNotEqual(code, 0, text)
        self.assertIn("everything is as it was", text)
        self.assertEqual((self.there(), self.files()), (before, files))
        self.compose("up", "-d", "app")
        self.healthy("platform-app-1")

        # the clean start
        self.copied()
        code, text = self.go("start", self.words())
        self.assertEqual(code, 0, text + "".join(p.read_text()[-3000:] for p in (self.tmp / "backups").glob("*.log")))
        print(text)
        self.assertEqual(self.there(), ["0", "0", "1", "0"])
        self.assertEqual(self.sql("sticks_shared", "SELECT count(*) FROM sticks_tenants"), "1")
        if not REAL_ENGINE:
            self.assertEqual(self.sql("sticks_shared", "SELECT (SELECT count(*) FROM messages) + (SELECT count(*) FROM bots)"), "0")
        now = self.files()
        self.assertNotIn("contract.txt", now)
        self.assertNotIn("report.txt", now)
        self.assertEqual(re.findall(r"[0-9a-f]{64}", now), re.findall(r"[0-9a-f]{64}", files))  # the engine's secrets stay
        conf = json.loads(self.in_hub("-c", "print(open('/srv/pulsar/sites/%s/site_config.json').read())" % SITE))
        self.assertEqual((conf["by_hand"], conf["app_role"], conf["tenant_domain"]), ("kept", "control", "x.test"))
        # nothing of before lies beside the new databases, where the nightly backup would copy it
        self.assertEqual(self.sql("postgres", "SELECT string_agg(datname, ' ' ORDER BY datname) FROM pg_database WHERE NOT datistemplate"),
                         "%s postgres sticks_shared" % self.hub_db)
        self.assertEqual(self.sql(self.hub_db, "SELECT data::jsonb ->> 'cost' || ' ' || (data::jsonb ->> 'credits_per_cycle') FROM \"tabPulsar Document\" "
                                               "WHERE doctype = 'Subscription Plan' AND name = 'Pro (Monthly)'"), "25.0 750")

        # our own businesses come back with their job, and once more nothing is missing
        self.own_businesses()
        code, text = self.go("settle")
        self.assertEqual(code, 0, text)
        self.assertIn("businesses: 4, people: 5", text)
        self.assertEqual(self.there(), ["3", "0", "4", "1"])
        self.assertEqual(self.sql("sticks_shared", "SELECT count(*) FROM sticks_tenants"), "4")

        # the copy stays a week, and it brings everything back
        today = self.words()[12:22]
        self.assertIn("less than 7 days old", self.go("clear-old", "clear old " + today)[1])
        code, text = self.go("back", "go back %s and lose what came after" % today)
        self.assertEqual(code, 0, text)
        self.assertEqual((self.there(), self.files()), (before, files))
        self.healthy("platform-app-1")

    def test_z_the_old_copy_goes_a_week_later(self):
        old = self.tmp / "backups/fresh-start-20270101T000000Z"
        self.put("backups/fresh-start-20270101T000000Z/whole", "x")
        self.put("state/state", "phase=done\ncopy=%s\nat=%d\n" % (old, time.time() - 8 * 86400))
        later = self.tmp / "backups/later.pgdump"
        time.sleep(1.1)
        later.write_text("x")
        self.sql("postgres", "CREATE DATABASE rakazo_archive")
        self.sql("postgres", "CREATE DATABASE p_x_moved_20261219t000000z")
        sh("docker", "volume", "create", "fresh-test-old")
        for name, label in (("fresh-test-old", "com.docker.compose.project=rakazo"), ("fresh-test-runs", "com.docker.compose.project=rakazo")):
            sh("docker", "run", "-d", "--name", name, "--label", label, "-v", name + ":/old", "--entrypoint", "sleep", HUB, "600", check=True)
            self.addCleanup(sh, "docker", "rm", "-f", name)
            self.addCleanup(sh, "docker", "volume", "rm", "-f", name)
        sh("docker", "stop", "-t", "1", "fresh-test-old")
        code, text = self.go("clear-old", "clear old " + self.words()[12:22])
        self.assertEqual(code, 0, text)
        self.assertEqual([p.name for p in (self.tmp / "backups").iterdir()], ["later.pgdump"])
        self.assertIn("1 containers, 2 databases", text)
        self.assertIn("still runs", text)
        self.assertNotEqual(sh("docker", "volume", "inspect", "fresh-test-old").returncode, 0)
        self.assertEqual(sh("docker", "volume", "inspect", "fresh-test-runs").returncode, 0)
        self.assertEqual(self.sql("postgres", "SELECT count(*) FROM pg_database WHERE NOT datistemplate"), "3")


class SetUp(unittest.TestCase):
    """fresh-setup, cut out of the real wrapper: it brings the one script and nothing else. No Docker needed."""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        (self.root / "scripts").mkdir()
        (self.root / "scripts/one_site_lib.sh").write_text("# the platform\n")
        self.folder = pathlib.Path(__file__).resolve().parents[1]

    def action(self, sent):
        wrapper = (self.folder / "pulsar_deploy_run.sh").read_text()
        block = wrapper[wrapper.index("\nfresh-setup)\n") + 1:]
        block = block[:block.index("\n  ;;\n") + 5]
        script = 'die() { echo "$*" >&2; exit 2; }\nROOT_DIR="%s"\ncase fresh-setup in\n%s\nesac\n' % (self.root, block)
        done = subprocess.run(["bash", "-c", script], input=sent, capture_output=True)
        return done.returncode, (done.stdout + done.stderr).decode()

    def packed(self, text, *extra):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            for name in ("fresh_start.sh", *extra):
                info = tarfile.TarInfo(name)
                info.size = len(text)
                tar.addfile(info, io.BytesIO(text))
        return out.getvalue()

    def there(self):
        return {str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file()}

    def test_it_brings_the_one_script(self):
        real = (self.folder / "fresh_start.sh").read_bytes()
        code, said = self.action(self.packed(real, "scripts/evil.sh", "docker-compose.yml"))
        self.assertEqual(code, 0, said)
        self.assertEqual(self.there(), {"scripts/one_site_lib.sh", "scripts/fresh_start.sh"})
        self.assertEqual((self.root / "scripts/fresh_start.sh").read_bytes(), real)

    def test_half_of_it_changes_nothing(self):
        real = (self.folder / "fresh_start.sh").read_bytes()
        for sent in (b"", self.packed(real)[:300], self.packed(b""), self.packed(b"if true; then\n")):
            code, said = self.action(sent)
            self.assertEqual(code, 2, said)
            self.assertIn("nothing changed", said)
        (self.root / "scripts/one_site_lib.sh").unlink()
        self.assertEqual(self.action(self.packed(real))[0], 2)
        self.assertEqual(self.there(), set())


if __name__ == "__main__":
    unittest.main()
