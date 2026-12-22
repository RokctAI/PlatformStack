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
import importlib.util
"""How our mail to Gmail fares, from Exim's main log on stdin (the "Mail check" workflow, action diag).

The workflow's logs are public, so this prints counts, seconds, Gmail's reason in a fixed word, and our own domains'
names: never an address, a subject, a server's name or a line of the log. Our own mail (the hub's codes and notices) is
what came in signed in; the rest is mail that we only pass on, and bounces."""
import re
import statistics
import sys
from datetime import datetime

OURS = ("juvo.app", "rokct.ai", "supacharge.school", "usesticks.com", "cortexagency.co")
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?(?: [+-]\d{4})?(?: \[\d+\])? (\S+-\S+-\S+) (<=|=>|->|==|\*\*|Completed)(.*)")
TO_GMAIL = re.compile(r"@(?:gmail|googlemail)\.com\b|\bH=\S*\.google\.com\b", re.I)
# Gmail's own words for a mail it puts off or refuses:
# https://knowledge.workspace.google.com/admin/support/troubleshooting/gmail-smtp-errors-and-codes
REASONS = (("our domain, SPF", r"SPF domain"), ("our domain, DKIM", r"DKIM domain"),
           ("our server's neighbours", r"Netblock"), ("a link in the mail", r"URL domain"),
           ("same mail too often", r"Message-ID"), ("our server's address", r"IP address"),
           ("no proof of the sender", r"unauthenticated|DMARC"), ("reputation", r"reputation"),
           ("looks like spam", r"likely (?:unsolicited|suspicious)|blocked"), ("too much mail", r"rate"))


def reason(text):
    if "retry time not reached" in text:
        return "not tried yet"
    text = re.sub(r"\s*\\n\s*[45]\d\d[- ][45]\.\d\.\d+\s*", " ", text)  # the answer comes in lines, each with its code
    for name, pattern in REASONS:
        if re.search(pattern, text, re.I):
            if name.startswith("our domain"):
                hit = [d for d in OURS if re.search(r"[\[\s@.]%s\b" % re.escape(d), text.split("domain", 1)[-1])]
                return "%s %s" % (name, hit[0]) if hit else name
            return name
    return "other"


def read(lines):
    mails = {}
    for line in lines:
        m = LINE.match(line)
        if not m:
            continue
        when, mid, mark, rest = datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S"), m[2], m[3], m[4]
        mail = mails.setdefault(mid, {"in": None, "own": False, "gmail": False, "out": None, "off": 0, "refused": 0,
                                      "why": {}, "done": False})
        if mark == "<=":
            mail["in"] = when
            mail["own"] = " A=" in rest and not rest.startswith(" <> ")
        elif mark == "Completed":
            mail["done"] = True
        elif TO_GMAIL.search(rest):
            mail["gmail"] = True
            if mark in ("=>", "->"):
                mail["out"] = when
            else:
                mail["off" if mark == "==" else "refused"] += 1
                why = reason(rest)
                mail["why"][why] = mail["why"].get(why, 0) + 1
    return mails


def unsigned(lines):
    """Mails that went out without our signature because Exim could not read the key (its log says only this)."""
    return len({line.split(" ")[2] for line in lines if "unable to open file for reading: /etc/exim4/dkim/" in line})


def report(mails):
    out = []
    for own, name in ((True, "our own mail"), (False, "mail we pass on")):
        some = [m for m in mails.values() if m["gmail"] and m["own"] is own and m["in"]]
        took = sorted((m["out"] - m["in"]).total_seconds() for m in some if m["out"])
        out.append("%s to Gmail: %d mails, %d delivered, %d put off at least once, %d tries put off, %d refused, %d waiting"
                   % (name, len(some), len(took), sum(1 for m in some if m["off"]), sum(m["off"] for m in some),
                      sum(1 for m in some if m["refused"]), sum(1 for m in some if not m["done"] and not m["out"])))
        if took:
            out.append("%s, how long it took: %d within a minute, %d within 15 minutes, %d later; middle %d s, longest %d s"
                       % (name, sum(1 for t in took if t <= 60), sum(1 for t in took if 60 < t <= 900),
                          sum(1 for t in took if t > 900), statistics.median(took), took[-1]))
        why = {}
        for m in some:
            for k, n in m["why"].items():
                why[k] = why.get(k, 0) + n
        for k, n in sorted(why.items(), key=lambda x: -x[1]):
            out.append("%s, Gmail's reason: %s, %d times" % (name, k, n))
    return out


if __name__ == "__main__":
    log = open(sys.stdin.fileno(), encoding="utf-8", errors="replace", closefd=False).read().split("\n")
    print("\n".join(report(read(log)) + ["mails sent without our signature, key not readable: %d" % unsigned(log)]))
