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

"""Checks the typed lists among the hub's site-config lines (build.yml deploy-master, stdin to stdout), so a typing
mistake in production.env never reaches the hub. The hub cannot read a list that is not valid JSON: every question
about it would then fail.

  PLAY_CREDIT_PACKS         {"credits_500": 500}           pack -> credits, whole numbers above 0
  PAYFAST_CREDIT_PACK_PRICES {"credits_500": "49.00"}     pack -> price in rand, above 0
  PLAY_PRODUCTS             {"sticks_basic": "Basic (Monthly)"}   Google Play product -> plan name

Lines look like PULSAR_CONF_<KEY>='<value>'. A list with a mistake is left out with a warning (its name, never its
value) and the hub keeps the list it has. An empty value passes: it takes the list off the hub (entrypoint.sh)."""
import json
import re
import sys

LINE = re.compile(r"^PULSAR_CONF_([A-Z_]+)='(.*)'$")


def _credits(v):
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _rand(v):
    return isinstance(v, (str, int, float)) and not isinstance(v, bool) and \
        re.fullmatch(r"\d+(\.\d{1,2})?", str(v)) is not None and float(v) > 0


def _name(v):
    return isinstance(v, str) and bool(v.strip())


LISTS = {"PLAY_CREDIT_PACKS": _credits, "PAYFAST_CREDIT_PACK_PRICES": _rand, "PLAY_PRODUCTS": _name}


def _object(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("the same name twice")
    return out


def good(key, value):
    """Whether the hub can read this value. Keys that are no list always can."""
    fits = LISTS.get(key)
    if fits is None or not value.strip():
        return True
    try:
        data = json.loads(value, object_pairs_hook=_object)
    except ValueError:
        return False
    return isinstance(data, dict) and all(k.strip() and fits(v) for k, v in data.items())


def main(lines, out, err):
    for line in lines:
        m = LINE.match(line.rstrip("\n"))
        if m and not good(m.group(1), m.group(2)):
            print("::warning title=Hub site-config::%s is not a valid list and was skipped; the hub keeps the one it has"
                  % m.group(1), file=err)
            continue
        out.write(line)


if __name__ == "__main__":
    main(sys.stdin, sys.stdout, sys.stderr)
