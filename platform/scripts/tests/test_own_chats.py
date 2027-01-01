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

"""Ray reads two of his own chats (scripts/own_chats.sh): it can only read, brings back his own chat with those two Sticks and
nobody else's words, takes secrets out, and only the one key opens it. The part on a database needs HUB_CHECK_PG_PORT."""
import base64
import gzip
import hashlib
import json
import os
import pathlib
import re
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "own_chats.sh"
TEXT = SCRIPT.read_text()
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
MADE_UP = os.urandom(32).hex()
DOCKER = """docker() { shift 2; while :; do case "$1" in -e) export "${2?}"; shift 2;; *) break;; esac; done; shift
  case "$1" in psql) shift; psql -h 127.0.0.1 -p "$HUB_CHECK_PG_PORT" "$@";; *) "$@";; esac; }"""
# Seals as the engine does (content-crypto.ts and content-keys.ts of its database part).
SEAL = r"""
const c = require("node:crypto"); const {key, rows} = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const seal = (k, aad, text) => { const iv = c.randomBytes(12), e = c.createCipheriv("aes-256-gcm", k, iv); e.setAAD(Buffer.from(aad));
  return Buffer.concat([iv, e.update(text), e.final(), e.getAuthTag()]).toString("base64url"); };
const master = Buffer.from(c.hkdfSync("sha256", key, "rakazo", "rakazo/content-master-key/v1", 32)), keys = {};
const keyOf = (s) => (keys[s] ??= c.randomBytes(32));
const sealed = rows.map((r) => ({...r, value: [].concat(r.value).map((v) => ({$sealed: "rkz1:k-" + r.space + ":" + seal(keyOf(r.space), ["rakazo/content/v1", r.table, r.column, r.id, r.thread, r.space].join("\0"), JSON.stringify(v))}))}));
console.log(JSON.stringify({sealed, keys: Object.entries(keys).map(([s, k]) => [s, seal(master, "rakazo/space-key/v1\0" + s + "\0" + 1, k)])}));
"""
TABLES = """
CREATE TABLE "user" (id text, email text);
CREATE TABLE sticks_tenants (tenant text, org_id text, space_id text, user_prefix text, legacy boolean DEFAULT false, platform boolean DEFAULT false);
CREATE TABLE sticks_hub_team_space (org_id text, space_id text);
CREATE TABLE bots (id text, name text, description text DEFAULT '', "spaceId" text, "userId" text, "spawnKey" text, "archivedAt" timestamp(3));
CREATE TABLE threads (id text, "spaceId" text, "botId" text, "memberBotId" text, "memberUserId" text, "userId" text, "groupId" text, "externalConversationId" text);
CREATE TABLE messages (id text, "threadId" text, seq int, role text, blocks jsonb, "authorUserId" text, "runId" text, "createdAt" timestamp(3));
CREATE TABLE runs (id text, "threadId" text, "userId" text, status text, trigger text, "modelId" text, error text, "createdAt" timestamp(3));
CREATE TABLE events (id text, "spaceId" text, "threadId" text, seq int, type text, payload jsonb, "runId" text, "createdAt" timestamp(3));
CREATE TABLE space_keys (id text, "spaceId" text, version int, "masterKeyId" text, "wrappedKey" text);
INSERT INTO "user" VALUES ('u0', 'Ray@Example.test'), ('cortex/ray@example.test', 'x1@users.sticks.invalid'), ('cortex/thandi@example.test', 'x2@users.sticks.invalid'),
  ('acme/ray@example.test', 'x3@users.sticks.invalid'), ('cortex/#1/ray@example.test', 'x4@deleted.sticks.invalid');
INSERT INTO sticks_tenants VALUES ('platform', 'o0', 's0', 'hub', false, true), ('cortex', 'o1', 's1', 'cortex', false, false), ('acme', 'o2', 's2', 'acme', false, false);
INSERT INTO sticks_hub_team_space VALUES ('o0', 's9');
INSERT INTO bots VALUES ('b1', 'Ada', 'Senior', 's9', 'u0', 'sticks-hub-senior-chief-of-staff'), ('b2', 'Ben', 'Sales', 's1', 'cortex/ray@example.test', NULL),
  ('b3', 'Ben', 'Secret role', 's2', 'acme/ray@example.test', NULL), ('b4', 'Cleo', 'Other', 's1', 'cortex/ray@example.test', NULL);
INSERT INTO threads VALUES ('t1', 's9', 'b1', NULL, NULL, 'u0'), ('t2', 's1', 'b2', NULL, NULL, 'cortex/ray@example.test'), ('t3', 's2', 'b3', NULL, NULL, 'acme/ray@example.test'),
  ('t4', 's1', 'b4', NULL, NULL, 'cortex/ray@example.test'), ('t5', 's1', NULL, 'b2', 'cortex/thandi@example.test', 'cortex/thandi@example.test');
INSERT INTO runs VALUES ('r1', 't1', 'u0', 'failed', 'user', 'm', 'it broke', '2026-12-31'), ('r2', 't2', 'cortex/ray@example.test', 'completed', 'user', 'm', NULL, '2026-12-31'),
  ('r3', 't2', 'cortex/thandi@example.test', 'completed', 'user', 'm', NULL, '2026-12-31');
"""


def say(text):
    return [{"kind": "text", "text": text}]


#         id    table       space thread role    author                        run   when          value
ROWS = [("m1", "messages", "s9", "t1", "user", "u0", None, "2026-12-31", say("Tell Cortex to call the plumber; my password is hunter2!")),
        ("m2", "messages", "s9", "t1", "bot", None, "r1", "2026-12-31", say("I asked. ") + [{"kind": "ask", "text": "PIN?", "input": "secret", "answer": "9911"}, {"kind": "choice", "question": "Which?", "options": [{"id": "a", "label": "Red"}], "answerId": "a"}]),
        ("m3", "messages", "s9", "t1", "user", "u0", None, "2026-12-01", say("an old one")),
        ("m4", "messages", "s1", "t2", "user", "cortex/ray@example.test", None, "2026-12-31", say("Send the offer, card 4111 1111 1111 1111")),
        ("m5", "messages", "s1", "t2", "user", "cortex/thandi@example.test", None, "2026-12-31", say("Thandi asks")),
        ("m6", "messages", "s1", "t2", "bot", None, "r3", "2026-12-31", say("An answer to Thandi")),
        ("m7", "messages", "s1", "t2", "bot", None, "r2", "2026-12-31", say("Offer sent")),
        ("m8", "messages", "s2", "t3", "user", "acme/ray@example.test", None, "2026-12-31", say("in a customer's business")),
        ("m9", "messages", "s1", "t4", "user", "cortex/ray@example.test", None, "2026-12-31", say("to Cleo")),
        ("m10", "messages", "s1", "t5", "user", "cortex/thandi@example.test", None, "2026-12-31", say("Thandi's own chat")),
        ("e1", "events", "s9", "t1", None, None, "r1", "2026-12-31", {"name": "ask_chief", "outcome": "error", "error": "No chief, token=abc123def"}),
        ("e2", "events", "s1", "t2", None, None, "r3", "2026-12-31", {"name": "shell", "outcome": "error", "error": "Thandi's"})]


class Script(unittest.TestCase):
    def test_it_can_only_read_and_names_nobody(self):
        self.assertEqual(TEXT.count("docker exec"), 2)
        self.assertIn("-c default_transaction_read_only=on", TEXT)
        sql = TEXT[TEXT.index("<<SQL"):TEXT.index("\nSQL\n")]
        self.assertNotRegex(sql, r"(?i)\b(insert|update|delete|create|alter|drop|truncate|grant)\b")
        self.assertRegex(TEXT, r"NAMES=\"'[0-9a-f]{64}', '[0-9a-f]{64}'\"")
        self.assertEqual(subprocess.run(["bash", str(SCRIPT), "x"], capture_output=True).returncode, 2)

    def test_a_look_that_fails_shows_no_reason(self):
        r = subprocess.run(["bash", "-c", 'docker() { cat >/dev/null; echo secret; echo secret >&2; return 1; }; export -f docker; bash "$1"', "x", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", "the chats could not be read\n"))

    def test_the_workflow_keeps_them_out_of_the_log(self):
        self.assertIn('own-chats) file=own_chats.sh out=$RUNNER_TEMP/own-chats.sealed ACTION= ;;', WORKFLOW)
        self.assertRegex(WORKFLOW, r'ADMIN_RUN .*</dev/null >"\$out"\n')
        self.assertIn("retention-days: 1", WORKFLOW)


@unittest.skipUnless(os.environ.get("HUB_CHECK_PG_PORT"), "needs a Postgres")
class OnADatabase(unittest.TestCase):
    def psql(self, sql, db="sticks_shared"):
        subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", os.environ["HUB_CHECK_PG_PORT"], "-U", "postgres", "-d", db],
                       input=sql, text=True, capture_output=True, check=True, env=dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"]))

    def setUp(self):
        self.psql("DROP DATABASE IF EXISTS sticks_shared", "postgres")
        self.psql("CREATE DATABASE sticks_shared", "postgres")
        self.addCleanup(self.psql, "DROP DATABASE sticks_shared", "postgres")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        made = subprocess.run(["node", "-e", SEAL], text=True, capture_output=True, check=True, input=json.dumps({"key": MADE_UP, "rows": [
            {"id": r[0], "table": r[1], "column": "blocks" if r[1] == "messages" else "payload", "space": r[2], "thread": r[3], "value": r[8]} for r in ROWS]}))
        made = json.loads(made.stdout)
        q = lambda v: "NULL" if v is None else "'" + str(v).replace("'", "''") + "'"  # noqa: E731
        sql = [TABLES] + ["INSERT INTO space_keys VALUES (%s, %s, 1, 'env', %s);" % (q("k-" + s), q(s), q(k)) for s, k in made["keys"]]
        for n, (r, s) in enumerate(zip(ROWS, made["sealed"])):
            value = q(json.dumps(s["value"] if r[1] == "messages" else s["value"][0]))
            row = (q(r[0]), q(r[3]), n, q(r[4]), value, q(r[5]), q(r[6]), q(r[7])) if r[1] == "messages" else (q(r[0]), q(r[2]), q(r[3]), n, "'agent.tool.completed'", value, q(r[6]), q(r[7]))
            sql.append("INSERT INTO %s VALUES (%s);" % (r[1], ", ".join(map(str, row))))
        self.psql("\n".join(sql))
        (self.dir / "content_key").write_text(MADE_UP + "\n")
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(self.dir / "k.pem")], check=True, capture_output=True)

    def read(self):
        pub = subprocess.run(["openssl", "pkey", "-in", str(self.dir / "k.pem"), "-pubout", "-outform", "DER"], check=True, capture_output=True).stdout
        names = ", ".join("'%s'" % hashlib.sha256(n).hexdigest() for n in (b"ada", b"ben"))
        script = self.dir / "own_chats.sh"
        script.write_text(re.sub(r'(?m)^PUBLIC_HALF=.*$', "PUBLIC_HALF=" + base64.b64encode(pub).decode(), re.sub(r'(?m)^NAMES=.*$', 'NAMES="%s"' % names, TEXT)))
        r = subprocess.run(["bash", "-c", DOCKER + '\nexport -f docker; bash "$1"', "x", str(script)], capture_output=True, text=True,
                           env=dict(os.environ, PGPASSWORD=os.environ["HUB_CHECK_PG_PASSWORD"], CONTENT_KEY_FILE=str(self.dir / "content_key")))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        opened = subprocess.run(["node", "-e", """
          const c = require("node:crypto"), fs = require("node:fs"); const [k, iv, tag, body] = fs.readFileSync(0, "utf8").trim().split(".").map((x) => Buffer.from(x, "base64"));
          const d = c.createDecipheriv("aes-256-gcm", c.privateDecrypt({key: fs.readFileSync(process.argv[1]), oaepHash: "sha256"}, k), iv); d.setAuthTag(tag);
          process.stdout.write(Buffer.concat([d.update(body), d.final()]))""", str(self.dir / "k.pem")], input=r.stdout.encode(), capture_output=True, check=True).stdout
        return r.stdout, json.loads(gzip.decompress(opened))

    def test_only_his_own_two_chats(self):
        sealed, rows = self.read()
        self.assertNotIn("plumber", sealed)
        texts = [r["text"] for r in rows if r["t"] == "msg"]
        self.assertEqual(sorted(texts), sorted(["Tell Cortex to call the plumber; my password is [taken out]", "I asked. \n[asked] PIN?\n[asked] Which? [choices] Red [answer] Red",
                                                "Send the offer, card [number]", "Offer sent"]))
        self.assertEqual([(r["tool"], r["outcome"], r["error"]) for r in rows if r["t"] == "tool"], [("ask_chief", "error", "No chief, token=[taken out]")])
        self.assertEqual(sorted((r["run"], r["error"]) for r in rows if r["t"] == "run"), [("r1", "it broke"), ("r2", "")])
        self.assertEqual(rows[-1], {"t": "end", "not_opened": 0})

    def test_a_stick_elsewhere_is_only_counted(self):
        rows = [r for r in self.read()[1] if r["t"] == "stick"]
        self.assertEqual({(r["name"], r["business"], r["n"], r["role"]) for r in rows}, {("Ada", "the hub's team", 1, "Senior"), ("Ben", "cortex", 1, "Sales"), ("Ben", None, 1, None)})

    def test_with_two_people_who_could_be_him_nothing_comes(self):
        self.psql("""INSERT INTO "user" VALUES ('u9', 'other@example.test'); INSERT INTO bots VALUES ('b9', 'X', '', 's9', 'u9', 'sticks-hub-senior-chief-of-staff');""")
        self.assertEqual([r for r in self.read()[1] if r["t"] in ("msg", "tool", "run")], [])


if __name__ == "__main__":
    unittest.main()
