#!/usr/bin/env python3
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
"""Write one env file per Next.js site from Occultation production.env.

Occultation keeps ONE website block, from "# WebApp Native Public Endpoints" to
"##########END_NEXTJS##########" (Ray, 2026-11-27). Values that differ per site are
placeholders:

  ${APP_<KEY>}  -> <APP>_<KEY> from the env file, where <APP> is the site's "app" in
                   sites.json (STICKS, SUPACHARGE, ...). ${APP_NAME} also tries
                   <APP>_APP_NAME. A site without "app" gets an empty value.
  ${APP_SITE_URL} -> https://<first domain of the site>
                   AUTH_URL and NEXTAUTH_URL default to the same address when the block leaves them out.
  ${OTHER}      -> OTHER from the env file (shared value).

Placeholders read only the Flutter section (above ##########END_FLUTTER##########),
which is public anyway; nothing below it can reach a site.

A line whose value ends up empty is left out, so the site's own default applies.
Values are never printed. For each website the log says which switches of a short list (SWITCHES)
are filled in, yes or no only: this repo and its logs are public. (agent queue item 817)

  python3 platform/scripts/site_env.py <production.env> <out dir>
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sites as sites_mod  # noqa: E402

START = "# WebApp Native Public Endpoints"
END = "##########END_NEXTJS##########"
FLUTTER_END = "##########END_FLUTTER##########"
REF = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
LINE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")
AUTH_BASE_KEYS = ("AUTH_URL", "NEXTAUTH_URL")
# What a website can do only once these are filled in (all of them), as RokctAI/hardware hosting/nextjs reads them.
SWITCHES = (
    ("emails", ("SMTP_USER", "SMTP_PASS")),
    ("card payments", ("PAYFAST_MERCHANT_ID", "PAYFAST_MERCHANT_KEY")),
    ("bank account to pay into", ("STUDIO_BANK_ACCOUNT",)),
    ("PayShap", ("STUDIO_PAYSHAP_ID",)),
    ("Capitec QR code", ("STUDIO_CAPITEC_QR_URL",)),
)


def parse(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    values, block, inside, public = {}, [], False, True
    for l in lines:
        if l.strip() == FLUTTER_END:
            public = False
            continue
        if l.strip() == START:
            inside = True
            continue
        if l.strip() == END:
            inside = False
            continue
        m = LINE.match(l)
        if not m:
            continue
        if inside:
            block.append((m.group(1), m.group(2)))
        elif public:
            # Only the Flutter section (public, shipped in every app) feeds placeholders,
            # so a site can never pull a server secret from below it (Ray, 2026-11-27).
            values.setdefault(m.group(1), m.group(2))
    return values, block


def render(site, values, block):
    app = site.get("app")
    local = {"APP_SITE_URL": "https://" + site["domains"][0]}

    def look(name):
        if name in local:
            return local[name]
        if name.startswith("APP_"):
            if not app:
                return ""
            key = name[4:]
            got = values.get(f"{app}_{key}", "")
            if not got and key == "NAME":
                got = values.get(f"{app}_APP_NAME", "")
            return got
        return values.get(name, "")

    out = []
    for key, raw in block:
        val = REF.sub(lambda m: look(m.group(1)), raw).strip()
        if val:
            out.append(f"{key}={val}")
    # Auth.js builds its callback URLs from its base URL. Without it the sign-in cookie falls back to
    # localhost, so every site gets its own public address unless the block already sets one.
    set_keys = {line.split("=", 1)[0] for line in out}
    for key in AUTH_BASE_KEYS:
        if key not in set_keys:
            out.append(f"{key}={local['APP_SITE_URL']}")
    return "\n".join(out) + ("\n" if out else "")


def switches(site, env):
    """"emails yes, card payments no, ..." for one website, from its env file's text. Never a value."""
    filled = {k for k, _, v in (line.partition("=") for line in env.splitlines()) if v.strip()}
    if site.get("mail"):  # "mail": true: the server adds a login of its own after this (pulsar_deploy_run.sh site-mail)
        filled |= {"SMTP_USER", "SMTP_PASS"}
    return ", ".join(f"{what} {'yes' if filled.issuperset(keys) else 'no'}" for what, keys in SWITCHES)


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__)
    values, block = parse(Path(argv[1]).read_text())
    out = Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for s in sites_mod.load():
        p = out / f"{s['name']}.env"
        env = render(s, values, block)
        p.write_text(env)
        p.chmod(0o600)
        print(f"{s['name']}: {env.count(chr(10))} key(s)")
        if not s.get("static"):  # a static website runs no server that could read them
            print(f"  filled in: {switches(s, env)}")


if __name__ == "__main__":
    main(sys.argv)
