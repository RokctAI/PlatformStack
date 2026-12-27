/*
 * Copyright (c) 2026 ROKCT INTELLIGENCE (PTY) LTD
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published
 * by the Free Software Foundation, version 3.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program. If not, see <https://www.gnu.org/licenses/>.
 */

// Do the keys of the Sticks' chats open? (agent queue item 1143) Run by restore_test.sh in a throwaway container of the
// engine's own image, without a network. On stdin: the content key of the backup, then one line for each row of
// space_keys in the engine database of the same backup. What a chat holds is locked with its space's key, and that key
// with the content key (sticks-server content-rewrap.ts, the same format), so a copy whose keys don't open can't be read.
// Says how many open and fails when one doesn't, or when there is none; it never prints a key or a name.
const { createDecipheriv, hkdfSync } = require("node:crypto");

const [key, ...rows] = require("node:fs").readFileSync(0, "utf8").split("\n").filter(Boolean);
const master = Buffer.from(hkdfSync("sha256", Buffer.from(key.trim()), Buffer.from("rakazo"), "rakazo/content-master-key/v1", 32));
let open = 0;
for (const row of rows) {
  try {
    const [space, version, by, wrapped] = JSON.parse(row);
    if (by !== "env") continue; // locked with something that is not in the backup
    const body = Buffer.from(wrapped, "base64url");
    const d = createDecipheriv("aes-256-gcm", master, body.subarray(0, 12));
    d.setAAD(Buffer.from(`rakazo/space-key/v1\0${space}\0${version}`));
    d.setAuthTag(body.subarray(body.length - 16));
    if (Buffer.concat([d.update(body.subarray(12, body.length - 16)), d.final()]).length === 32) open++;
  } catch {}
}
console.log(`${open} of ${rows.length}`);
process.exitCode = rows.length > 0 && open === rows.length ? 0 : 1;
