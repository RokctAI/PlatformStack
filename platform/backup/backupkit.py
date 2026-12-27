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
# Split, manifest, verify and rotation helpers for platform/backup (stdlib only, no docker).
# Used by backup.sh, restore_test.sh and install.sh; tested by platform/scripts/tests/test_backup.py.
#
#   backupkit.py split <file>                  split a file into <=PART_BYTES parts, remove the original
#   backupkit.py manifest <folder> <date>      write <folder>/MANIFEST.json (sizes and sha256 of every file)
#   backupkit.py verify <folder>               re-hash everything in MANIFEST.json, exit 1 on any mismatch
#   backupkit.py assemble <folder> <name> <out> verify one file, then join its parts into <out>
#   backupkit.py rotate <repo_dir> [--apply]   list (or with --apply, delete) dated folders past retention
#   backupkit.py roles                         read a dump's SQL, print a CREATE ROLE for each role its row rules name
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys

# GitHub rejects files over 100 MB; 90 MB parts leave headroom.
PART_BYTES = 90 * 1000 * 1000
DAILY_KEEP = 7
WEEKLY_KEEP = 4
FOLDER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PART_RE = re.compile(r"^(.+)\.part(\d{3})$")
CHUNK = 1024 * 1024
# pg_dump writes a row rule's start on one line: CREATE POLICY name ON schema.table [AS ..] [FOR ..] [TO role, role] ...
_NAME = r'(?:"(?:[^"]|"")+"|[^\W\d][\w$]*)'
POLICY_RE = re.compile(r"^CREATE POLICY %(n)s ON %(n)s(?:\.%(n)s)?(?: AS \w+)?(?: FOR \w+)? TO (%(n)s(?:, %(n)s)*)" % {"n": _NAME})


def _hash_stream(paths):
    h = hashlib.sha256()
    size = 0
    for p in paths:
        with open(p, "rb") as f:
            while True:
                b = f.read(CHUNK)
                if not b:
                    break
                h.update(b)
                size += len(b)
    return h.hexdigest(), size


def split_file(path, part_bytes=PART_BYTES):
    """Return the list of files that hold path's content: [path] when it fits, else path.partNNN files
    (the original is removed once every part is written)."""
    if os.path.getsize(path) <= part_bytes:
        return [path]
    parts = []
    with open(path, "rb") as src:
        n = 0
        while True:
            chunk = src.read(part_bytes)
            if not chunk:
                break
            part = "%s.part%03d" % (path, n)
            with open(part, "wb") as dst:
                dst.write(chunk)
            parts.append(part)
            n += 1
    os.remove(path)
    return parts


def _groups(folder):
    """Map base file name -> ordered list of its part files (or itself when not split)."""
    groups = {}
    for name in sorted(os.listdir(folder)):
        if name == "MANIFEST.json" or not os.path.isfile(os.path.join(folder, name)):
            continue
        m = PART_RE.match(name)
        base = m.group(1) if m else name
        groups.setdefault(base, []).append(name)
    return groups


def write_manifest(folder, date):
    files = []
    for base, parts in _groups(folder).items():
        part_info = []
        for p in parts:
            digest, size = _hash_stream([os.path.join(folder, p)])
            part_info.append({"name": p, "size": size, "sha256": digest})
        whole, total = _hash_stream([os.path.join(folder, p) for p in parts])
        files.append({"name": base, "size": total, "sha256": whole, "parts": part_info})
    manifest = {
        "format": 1,
        "date": date,
        "encryption": "openssl enc -aes-256-cbc -pbkdf2 -iter 600000 (BACKUP_PASSPHRASE)"
        if any(f["name"].endswith(".enc") for f in files) else "none",
        "files": sorted(files, key=lambda f: f["name"]),
    }
    out = os.path.join(folder, "MANIFEST.json")
    with open(out, "w") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")
    return out


def is_safe_path(root, path):
    """True for a path below `root`. Both must be resolved already (links and `..` followed)."""
    return path != root and os.path.commonpath([root, path]) == root


def _inside(folder, name):
    """Path of a manifest name inside `folder`; refuses names that leave it."""
    root = os.path.realpath(folder)
    path = os.path.realpath(os.path.join(folder, name))
    if not is_safe_path(root, path):
        raise ValueError("manifest name outside the backup folder: " + repr(name))
    return path


def _load(folder):
    with open(os.path.join(folder, "MANIFEST.json")) as f:
        return json.load(f)


def verify_folder(folder):
    """Return a list of problems (empty when every file matches the manifest)."""
    problems = []
    manifest = _load(folder)
    listed = set()
    for entry in manifest["files"]:
        for p in entry["parts"]:
            listed.add(p["name"])
            try:
                path = _inside(folder, p["name"])
            except ValueError as e:
                problems.append(str(e))
                continue
            if not os.path.isfile(path):
                problems.append("missing part " + p["name"])
                continue
            digest, size = _hash_stream([path])
            if size != p["size"] or digest != p["sha256"]:
                problems.append("mismatch " + p["name"])
    present = {n for n in os.listdir(folder) if n != "MANIFEST.json"}
    for extra in sorted(present - listed):
        problems.append("not in manifest " + extra)
    return problems


def assemble(folder, name, out):
    problems = verify_folder(folder)
    if problems:
        raise SystemExit("verify failed: " + "; ".join(problems))
    entry = next((f for f in _load(folder)["files"] if f["name"] == name), None)
    if entry is None:
        raise SystemExit("not in manifest: " + name)
    paths = [_inside(folder, p["name"]) for p in entry["parts"]]
    with open(out, "wb") as dst:
        for p in paths:
            with open(p, "rb") as src:
                shutil.copyfileobj(src, dst, CHUNK)
    return out


def policy_roles(lines):
    """The roles that the row rules in a dump's SQL name, as SQL names. A dump holds the rules but not the roles, and
    without its role a rule can't be restored."""
    found = set()
    for line in lines:
        m = POLICY_RE.match(line)
        if m:
            found.update(re.findall(_NAME, m.group(1)))
    return sorted(found)


def folders_to_delete(names, daily=DAILY_KEEP, weekly=WEEKLY_KEEP):
    """Dated folders to remove: keep the newest `daily`, then the newest `weekly` Sunday folders older than that."""
    dated = []
    for n in names:
        if not FOLDER_RE.match(n):
            continue
        try:
            dated.append((datetime.date.fromisoformat(n), n))
        except ValueError:
            continue
    dated.sort(reverse=True)
    keep = {n for _, n in dated[:daily]}
    sundays = 0
    for d, n in dated[daily:]:
        if d.isoweekday() == 7 and sundays < weekly:
            keep.add(n)
            sundays += 1
    return [n for _, n in dated if n not in keep]


def main(argv):
    ap = argparse.ArgumentParser(prog="backupkit.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("split")
    s.add_argument("file")
    m = sub.add_parser("manifest")
    m.add_argument("folder")
    m.add_argument("date")
    v = sub.add_parser("verify")
    v.add_argument("folder")
    a = sub.add_parser("assemble")
    a.add_argument("folder")
    a.add_argument("name")
    a.add_argument("out")
    r = sub.add_parser("rotate")
    r.add_argument("repo_dir")
    r.add_argument("--apply", action="store_true")
    sub.add_parser("roles")
    args = ap.parse_args(argv)

    if args.cmd == "split":
        for p in split_file(args.file):
            print(p)
    elif args.cmd == "manifest":
        print(write_manifest(args.folder, args.date))
    elif args.cmd == "verify":
        problems = verify_folder(args.folder)
        for p in problems:
            print("VERIFY: " + p, file=sys.stderr)
        if problems:
            return 1
        print("verified: " + args.folder)
    elif args.cmd == "assemble":
        print(assemble(args.folder, args.name, args.out))
    elif args.cmd == "roles":
        for name in policy_roles(sys.stdin):
            print("DO $$ BEGIN CREATE ROLE %s NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$;" % name)
    elif args.cmd == "rotate":
        doomed = folders_to_delete(os.listdir(args.repo_dir))
        for n in doomed:
            print(("removing " if args.apply else "would remove ") + n)
            if args.apply:
                shutil.rmtree(os.path.join(args.repo_dir, n))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
