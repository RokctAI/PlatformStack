#!/usr/bin/env bash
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
#
# Ray reads two of his own chats (Ray 2027-01-01: "Read Olivia and Tanya chats"). It only looks, and is taken out again after that.
#  - which: his own account's one-to-one chat with the two Sticks whose names have these fingerprints, in his own businesses and
#    the hub's team, since 30 December 2026. Never a group, never what another person wrote or was answered, never another
#    business: of a Stick of that name elsewhere it only says that there is one.
#  - how: both databases are read on a read-only connection. The engine keeps chats encrypted, so they are opened inside the
#    engine's own container with the engine's own key, which stays there. Passwords, codes, keys and card, bank and ID numbers
#    are taken out first. What comes out is locked for PUBLIC_HALF at once; whoever holds the other half opens it, nobody else.
#  - the repo, its logs and its run files are public: the sealed text is all that leaves the server, and nothing stays there.
set -uo pipefail

stop() {
  echo "$*" >&2
  exit 2
}

[ $# -eq 0 ] || stop "own_chats.sh takes nothing"
NAMES="'b2471d941bf888366cf43813752ea2ebfef08254773cf116187cdd6d0463a50a', '4ab17eebd8ab6696a0cc3ccd69e4aa2818911e5800b0ff335bf2fe6d2c11cd23'"
PUBLIC_HALF=MIICIjANBgkqhkiG9w0BAQEFAAOCAg8AMIICCgKCAgEAiZ5GaADYsQY8HAsnp7itb4O/MpMTVsvy/2ELo2qlPuQtWo0r2o3aM2hv2fLE4/GWCwwcCDtcIdyeF240PrP+UtEZyJCkyVIA2TakGe0KfWagFb03zPATOHF+fMuFKA76fdjeEwmOeiYWQz84FZje9OdlpZWHWvG72tcMmnPA7zQMWbhKb9uBMj8BXgfm8YeRVa/pTPMlfxp5nj2U7aVDLoRhLFaRu04viiOqN5/69DdutqJNfLHYIJXBz9dlSwUWBtqIPgMM6CcDLc2PcR3V0ydcsQYnAeZ8tYmRhbz5xHDbaprWY+sfMjOlukdrMs5nHQ7aFHHA2kW67iRojK64Admp+8BBgkM7kLiWiw2MGRxPN1Pn+6DKF8bGNEFXSpBYoBldD/x1ULrjxbKbOXNyjZItadIXexqgfGjX9gAfhI7E7NQqgOEW3HeKkIT4RNs+Uncqg5TZr7d3q/7WzV6CUVVTazh3qRo4eKCnAi9fqYEYvEceQUjWgSJQcdOj3TLFvPbZ/ScDKTfa6ebXZvMEA1Wdgju19nL0YeyE++/l0GEaC0fk2UKb0tq2LdFky72dqDWe8kWDPfD4FlJV7MH0YGal8586kPb2Apoj8OI/35Ybz5uKVWL6n83+DIYYZJi+hJIMsyJRfHWvE1ZdLMmSY3QoIzk7Wr+leNsG3e9kmQkCAwEAAQ==

rows() {
  docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000 -c TimeZone=UTC' "${HUB_DB_CONTAINER:-platform-db-1}" \
    psql -X -q -At -v ON_ERROR_STOP=1 -v since="2026-12-29 22:00" -U postgres -d sticks_shared 2>/dev/null <<SQL
WITH own AS (
  SELECT org_id, space_id, tenant AS name, user_prefix FROM sticks_tenants
   WHERE platform OR tenant IN ('supacharge', 'cortex', 'polaris', 'sticks-platforms') OR tenant LIKE 'helios%'
  UNION ALL SELECT org_id, space_id, 'the hub''s team', NULL FROM sticks_hub_team_space),
-- His account: the one that the hub's senior chief of staff belongs to, and the same name in his other businesses.
him AS (
  SELECT DISTINCT lower(u.email) AS email FROM bots b JOIN "user" u ON u.id = b."userId" JOIN sticks_hub_team_space h ON h.space_id = b."spaceId"
   WHERE b."spawnKey" = 'sticks-hub-senior-chief-of-staff' AND u.email NOT LIKE '%.sticks.invalid'),
mine AS (
  SELECT u.id FROM "user" u, him WHERE (SELECT count(*) FROM him) = 1 AND u.email NOT LIKE '%@deleted.sticks.invalid'
    AND (lower(u.email) = him.email OR EXISTS (SELECT 1 FROM own o WHERE lower(u.id) = lower(o.user_prefix) || '/' || him.email))),
stick AS (
  SELECT b.id, b.name, b.description, o.name AS business, b."archivedAt" IS NOT NULL AS away
  FROM bots b LEFT JOIN own o ON o.space_id = b."spaceId" WHERE encode(sha256(convert_to(lower(trim(b.name)), 'UTF8')), 'hex') IN ($NAMES)),
chat AS (
  SELECT t.id, t."spaceId", s.id AS stick, s.name, s.business
  FROM threads t JOIN stick s ON s.id = coalesce(t."botId", t."memberBotId")
  WHERE s.business IS NOT NULL AND t."groupId" IS NULL AND t."externalConversationId" IS NULL
    AND coalesce(t."memberUserId", t."userId") IN (SELECT id FROM mine)),
-- Somebody else who wrote in the chat is left out, and so is the answer they got.
said AS (
  SELECT m.*, c.name, c.business, c."spaceId" FROM messages m JOIN chat c ON c.id = m."threadId" LEFT JOIN runs r ON r.id = m."runId"
  WHERE m."createdAt" >= :'since'::timestamp
    AND CASE WHEN m.role = 'user' THEN m."authorUserId" IS NULL OR m."authorUserId" IN (SELECT id FROM mine)
             WHEN r.id IS NOT NULL THEN r."userId" IN (SELECT id FROM mine)
             ELSE NOT EXISTS (SELECT 1 FROM messages x WHERE x."threadId" = m."threadId" AND x."authorUserId" NOT IN (SELECT id FROM mine)) END),
failed AS (
  SELECT e.*, c.name, c.business FROM events e JOIN chat c ON c.id = e."threadId" JOIN runs r ON r.id = e."runId"
  WHERE e.type = 'agent.tool.completed' AND e."createdAt" >= :'since'::timestamp AND r."userId" IN (SELECT id FROM mine))
SELECT row_to_json(x) FROM (
  SELECT 'key' AS t, k.id, k."spaceId" AS space, k.version, k."masterKeyId" AS master, k."wrappedKey" AS wrapped FROM space_keys k WHERE k."spaceId" IN (SELECT "spaceId" FROM chat)) x
UNION ALL SELECT row_to_json(x) FROM (
  SELECT 'stick' AS t, name, business, count(*) AS n, bool_or(away) AS away, CASE WHEN business IS NOT NULL THEN string_agg(description, ' / ') END AS role,
         (SELECT count(*) FROM chat c WHERE c.business = stick.business AND c.name = stick.name) AS chats
  FROM stick GROUP BY name, business) x
UNION ALL SELECT row_to_json(x) FROM (
  SELECT 'msg' AS t, id, "threadId" AS owner, "spaceId" AS space, name, business, role, "createdAt" AS at, seq, "runId" AS run, blocks FROM said) x
UNION ALL SELECT row_to_json(x) FROM (
  SELECT 'tool' AS t, id, "threadId" AS owner, "spaceId" AS space, name, business, "createdAt" AS at, seq, "runId" AS run, payload FROM failed) x
UNION ALL SELECT row_to_json(x) FROM (
  SELECT 'run' AS t, r.id AS run, c.name, c.business, r."createdAt" AS at, r.status, r.trigger, r."modelId" AS model, left(r.error, 600) AS error
  FROM runs r JOIN chat c ON c.id = r."threadId"
  WHERE r."createdAt" >= :'since'::timestamp AND r."userId" IN (SELECT id FROM mine)) x;
SQL
}

open_and_lock() {
  # Single quotes on purpose: this is the program that runs in the engine's container.
  # shellcheck disable=SC2016
  docker exec -i -e CHATS_FOR="$PUBLIC_HALF" "${ENGINE_CONTAINER:-rokct-sticks-engine}" node -e '
const c = require("node:crypto"), fs = require("node:fs");
const rows = fs.readFileSync(0, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
const master = Buffer.from(c.hkdfSync("sha256", Buffer.from(fs.readFileSync(process.env.CONTENT_KEY_FILE || "/data/secrets/content_key", "utf8").trim()), "rakazo", "rakazo/content-master-key/v1", 32));
const unseal = (key, body, aad) => {
  const d = c.createDecipheriv("aes-256-gcm", key, body.subarray(0, 12));
  d.setAAD(Buffer.from(aad)); d.setAuthTag(body.subarray(-16));
  return Buffer.concat([d.update(body.subarray(12, -16)), d.final()]);
};
const keys = {};
let shut = 0;
for (const k of rows) if (k.t === "key") try { keys[k.id] = unseal(master, Buffer.from(k.wrapped, "base64url"), `rakazo/space-key/v1\0${k.space}\0${k.version}`); } catch { shut++; }
const open = (r, table, column, v) => {
  const one = (x) => {
    const s = x && x.$sealed;
    if (typeof s !== "string") return x;
    const [, id, body] = s.split(":");
    try { return JSON.parse(unseal(keys[id], Buffer.from(body, "base64url"), ["rakazo/content/v1", table, column, r.id, r.owner, r.space].join("\0"))); } catch { shut++; return { kind: "not opened" }; }
  };
  return Array.isArray(v) ? v.map(one) : one(v);
};
// Passwords, codes, keys and numbers go out here, before anything is locked. Rather too much than too little.
const SECRET = "pass[ -]?(?:words?|phrases?|codes?)|passwd|pwd|otp|pins?|cvv2?|cvc|(?:security|verification|sign-?in|log-?in|access|one[- ]time) codes?|(?:api|secret|private|access|client|recovery|license)[ _-]?(?:keys?|secrets?|tokens?|ids?)|secrets?|tokens?|bearer";
const clean = (t) => String(t ?? "")
  .replace(/-----BEGIN [A-Z ]+-----[\s\S]*?(?:-----END [A-Z ]+-----|$)/g, "[key]")
  .replace(/([a-z][a-z0-9+.-]{1,20}:\/\/)[^\s\/@]+:[^\s\/@]+@/gi, "$1[password]@")
  .replace(/(https?:\/\/[^\s?#)>\]]+)[?#][^\s)>\]]*/gi, "$1")
  .replace(new RegExp("(\\b(?:" + SECRET + ")\\b[^\\S\\n]*(?:is|was|to|[:=])[^\\S\\n]*[^\\w\\s]*)(\\S{3,})", "gi"), "$1[taken out]")
  .replace(new RegExp("(\\b(?:" + SECRET + ")\\b[^\\S\\n]+[^\\w\\s]*)((?=\\S*[\\d!@#$%^&*+=])\\S{4,})", "gi"), "$1[taken out]")
  .replace(/\b(?:sk|pk|rk|whsec|xox[abpros]|gh[pousr]|glpat|github_pat|shpat|npm|key|re|SG)[-_.][A-Za-z0-9_.-]{12,}|\b(?:AKIA|ASIA|AIza|ya29\.)[A-Za-z0-9_.-]{12,}|\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){0,2}/g, "[key]")
  .replace(/\b(\d{3}[ -]?\d{1,5})(?=\s+(?:is|as)\s+(?:your|the|my)\s+(?:\w+\s+){0,3}?(?:code|otp|pin)\b)/gi, "[code]")
  .replace(/[^\s@<>()[\]",;:]{1,64}@[^\s@<>()[\]",;:]{1,190}\.[a-z]{2,24}/gi, "[email address]")
  .replace(/\+?\d(?:[ .\-\/]?\d){8,}/g, (n) => (/^(?:19|20)\d{2}[-\/.]/.test(n) ? n : "[number]"))
  .replace(/(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{28,}/g, "[key]");
const words = (b) => {
  const label = (list, id) => (list || []).find((x) => x.id === id)?.label;
  switch (b?.kind) {
    case "text": return b.text;
    case "steps": return (b.steps || []).map((s) => `(${s.label})`).join(" ");
    case "ask": return `[asked] ${b.text ?? ""}` + (b.dismissed ? " [left open]" : b.answer && b.input !== "secret" ? ` [answer] ${label(b.actions, b.answer) || b.answer}` : "");
    case "choice": return `[asked] ${b.question ?? ""} [choices] ${(b.options || []).map((o) => o.label).join(" | ")}` + (b.answerId ? ` [answer] ${label(b.options, b.answerId) || "own words"}` : "");
    default: return `[${b?.kind || "something else"}]`;
  }
};
const out = rows.filter((r) => r.t !== "key").map((r) => {
  const { id, owner, space, blocks, payload, ...rest } = r;
  if (r.t === "msg") return { ...rest, text: clean([].concat(open(r, "messages", "blocks", blocks)).map(words).filter(Boolean).join("\n")).slice(0, 12000) };
  if (r.t === "tool") {
    const p = open(r, "events", "payload", payload) || {};
    return { ...rest, tool: p.name, outcome: p.outcome, error: p.outcome === "error" ? clean(p.error).slice(0, 600) : undefined };
  }
  return r.t === "run" ? { ...rest, error: clean(r.error) } : rest;
});
out.push({ t: "end", not_opened: shut });
const lock = c.randomBytes(32), iv = c.randomBytes(12), s = c.createCipheriv("aes-256-gcm", lock, iv);
const body = Buffer.concat([s.update(require("node:zlib").gzipSync(JSON.stringify(out))), s.final()]);
const pub = c.createPublicKey({ key: Buffer.from(process.env.CHATS_FOR, "base64"), format: "der", type: "spki" });
process.stdout.write([c.publicEncrypt({ key: pub, oaepHash: "sha256" }, lock), iv, s.getAuthTag(), body].map((x) => x.toString("base64")).join(".") + "\n");
' 2>/dev/null
}

sealed=$(rows | open_and_lock) || stop "the chats could not be read"
[[ $sealed =~ ^[A-Za-z0-9+/=]+(\.[A-Za-z0-9+/=]+){3}$ ]] || stop "the chats could not be locked"
printf '%s\n' "$sealed"
