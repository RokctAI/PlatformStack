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
"""platform/whats_new.json: what each server update brings people, which the apps show without an update of their own (Ray
2026-12-28: "a well written what's new for things that app gets without getting an update"; core pulsar/server_whats_new.py
says what the fields mean).

  whats_new_check.py                     is the list well made?
  whats_new_check.py --for 2.5.127       ... and does it end with the update that is being built? (build.yml)
  whats_new_check.py --sdks STAGE/sdk    ... and is each SDK it names in this build?

An update with nothing for people says why instead: {"update": "2.5.127", "date": "2027-01-04", "nothing": "only mends"}.
Add at the end and never take a line out or move one: an app knows a line by its update and its place.

The words are for any customer: what they can do now, and the way there. Never about the platform's owner, his businesses or
his questions (Ray 2027-01-02). shared-workflows' house rule words-for-people reads them before a merge."""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

LIST = Path(__file__).resolve().parents[1] / "whats_new.json"
WHO = ("everyone", "business", "owner", "platform")
FIELDS = {"text", "way", "who", "needs", "apps"}
LONGEST = 130  # a line on a phone, not a paragraph


def number(text):
    return tuple(int(n) for n in text.split(".")) if re.fullmatch(r"\d+(\.\d+)+", str(text)) else None


def line_faults(line, sdks):
    if not isinstance(line, dict):
        return ["a line is not {\"text\", \"way\", \"who\", \"apps\"}"]
    out = ["unknown field " + k for k in sorted(set(line) - FIELDS)]
    for field in ("text", "way"):
        words = line.get(field)
        if not isinstance(words, str) or not words.strip():
            out.append(f"no {field}" + (": say how people get there" if field == "way" else ""))
        elif len(words) > LONGEST:
            out.append(f"{field} has {len(words)} letters, at most {LONGEST}")
    if line.get("who") not in WHO:
        out.append("who is one of " + ", ".join(WHO))
    apps = line.get("apps")
    if not isinstance(apps, dict) or not apps:
        out.append('apps names each app that shows it, with its first version or "": {"sticks": ""}')
    else:
        out += [f"{app}: {v!r} is no version" for app, v in apps.items() if v != "" and number(v) is None]
    needs = line.get("needs", [])
    if not isinstance(needs, list):
        out.append("needs is a list of SDKs")
    elif sdks is not None:
        out += [f"needs {s}, which no SDK in this build is called" for s in needs if s not in sdks]
    return out


def faults(data, building=None, sdks=None):
    rows = data.get("updates") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return ['the file is {"updates": [...]}']
    out, before, day = [], (), ""
    for row in rows:
        name = row.get("update") if isinstance(row, dict) else None
        if number(name) is None:
            out.append(f"{name!r} is no update number")
            continue
        if number(name) <= before:
            out.append(f"{name} stands after a later one")
        before = number(name)
        date = str(row.get("date"))
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            out.append(f"{name}: {date} is no day")
        if date < day:
            out.append(f"{name}: its day is before the one above it")
        day = date
        lines, nothing = row.get("lines"), row.get("nothing")
        if bool(lines) == bool(nothing) or (lines and not isinstance(lines, list)):
            out.append(f'{name}: either "lines", or "nothing" with the reason')
            continue
        for n, line in enumerate(lines or [], 1):
            out += [f"{name}, line {n}: {f}" for f in line_faults(line, sdks)]
    last = rows[-1].get("update") if isinstance(rows[-1], dict) else None
    if building and last != building:
        out.append(f"this build makes update {building}, and the list ends with {last}. Add what it brings people, or "
                   f'{{"update": "{building}", "date": "...", "nothing": "why"}}')
    return out


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--for", dest="building")
    p.add_argument("--sdks", type=Path)
    p.add_argument("--file", type=Path, default=LIST)
    a = p.parse_args(argv)
    try:
        data = json.loads(a.file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        found = [f"can't be read: {e}"]
    else:
        found = faults(data, a.building, {d.name for d in a.sdks.glob("*/*") if d.is_dir()} if a.sdks else None)
    for f in found:
        print(f"::error title=What's new::platform/whats_new.json: {f}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
