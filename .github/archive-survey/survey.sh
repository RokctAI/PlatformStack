#!/usr/bin/env bash
# Archive sweep dry run (read-only, temporary): runs archivekit.py plan from stdin; plan only lists, never writes.
set +e
export LC_ALL=C
run() { sudo nice -n 19 python3 - plan --age-days "$1" "${@:2}" <<'PY'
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
# Monthly archive sweep (stdlib only): moves files older than ARCHIVE_AGE_DAYS out of the watched folders on the
# Master VPS into cold storage, and removes the local copy only after the stored copy was downloaded back and
# matched byte for byte. Run by archive.sh from systemd; tested by platform/scripts/tests/test_archive.py.
#
#   archivekit.py plan    --age-days N FOLDER...            list what would move (nothing is changed)
#   archivekit.py sweep   --age-days N --target T FOLDER... [--apply]
#                                                           without --apply: same as plan. With --apply: pack,
#                                                           encrypt, store, download back and check, then remove
#   archivekit.py restore --target T RUN OUTDIR             download one run, check, decrypt, unpack into OUTDIR
#   archivekit.py runs    --target T                        list stored runs
#
# The target is one setting (ARCHIVE_TARGET):
#   github:Owner/Repo   private GitHub repo. Each run is one release (tag archive-RUN): the encrypted bundle as
#                       release files (parts under 2 GB), and the run's list of files committed as
#                       runs/RUN/MANIFEST.json so the repo itself stays small.
#   dir:/some/folder    a folder (a mounted disk, or the tests).
#   s3://bucket/prefix  a storage bucket: not built yet; add a class beside GitHubTarget when we move.
# Secrets come from the environment: ARCHIVE_PASSPHRASE (encryption) and, for github:, GITHUB_TOKEN. They are
# never printed or written to a file.
import argparse
import base64
import datetime
import fcntl
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# Release files are capped at 2 GiB each; 1.9 GB parts leave headroom.
PART_BYTES = 1900 * 1000 * 1000
CHUNK = 1024 * 1024
ENCRYPTION = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "600000", "-salt", "-pass", "env:ARCHIVE_PASSPHRASE"]
# Never swept, whatever the settings say: the system, live docker data and the deploy itself.
REFUSED = ["/", "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/run", "/sbin", "/sys", "/usr",
           "/var/lib", "/var/lib/docker", "/var/cache", "/snap"]
BUNDLE = "bundle.tar.enc"
SAFE = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


def log(msg):
    print("rokct-archive: " + msg, flush=True)


# ---------------------------------------------------------------- what to move


def check_folders(folders):
    """Real, absolute folders only, and none of the refused system folders or a parent of one."""
    out = []
    for f in folders:
        if not os.path.isabs(f):
            raise SystemExit("folder must be an absolute path: " + f)
        real = os.path.realpath(f)
        for bad in REFUSED:
            inside = bad != "/" and real.startswith(bad + "/")
            parent = bad.startswith(real.rstrip("/") + "/")
            if real == bad or inside or parent:
                raise SystemExit("refusing to sweep a system folder: " + f)
        if not os.path.isdir(real):
            log("skipping missing folder " + f)
            continue
        out.append(real)
    return out


def plan(folders, age_days, now=None):
    """Regular files (not links) whose last change is older than age_days, sorted by path."""
    cutoff = (now or time.time()) - age_days * 86400
    found = []
    for root in check_folders(folders):
        dev = os.stat(root).st_dev
        for dirpath, dirnames, filenames in os.walk(root):
            # stay on one disk, never follow links into other folders
            dirnames[:] = [d for d in dirnames
                           if not os.path.islink(os.path.join(dirpath, d))
                           and os.lstat(os.path.join(dirpath, d)).st_dev == dev]
            for name in filenames:
                path = os.path.join(dirpath, name)
                st = os.lstat(path)
                if not stat.S_ISREG(st.st_mode):
                    continue
                if st.st_mtime < cutoff:
                    found.append({"path": path, "size": st.st_size, "mtime": int(st.st_mtime)})
    found.sort(key=lambda f: f["path"])
    return found


# ---------------------------------------------------------------- pack


class _HashReader:
    def __init__(self, f):
        self.f, self.h, self.n = f, hashlib.sha256(), 0

    def read(self, n=-1):
        b = self.f.read(n)
        self.h.update(b)
        self.n += len(b)
        return b


def pack(files, outdir, part_bytes=PART_BYTES):
    """Tar the files, encrypt the stream and write it as parts in outdir. Returns the manifest (dict).
    Each file's sha256 is taken from the exact bytes that went into the tar."""
    if not os.environ.get("ARCHIVE_PASSPHRASE"):
        raise SystemExit("ARCHIVE_PASSPHRASE is not set")
    os.makedirs(outdir, exist_ok=True)
    proc = subprocess.Popen(ENCRYPTION, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    packed, errors = [], []

    def feed():
        try:
            with tarfile.open(fileobj=proc.stdin, mode="w|") as tar:
                for f in files:
                    try:
                        st = os.lstat(f["path"])
                        if st.st_size != f["size"] or int(st.st_mtime) != f["mtime"]:
                            log("changed since the list was made, kept: " + f["path"])
                            continue
                        info = tar.gettarinfo(f["path"], arcname=f["path"].lstrip("/"))
                        with open(f["path"], "rb") as src:
                            r = _HashReader(src)
                            tar.addfile(info, r)
                        packed.append(dict(f, sha256=r.h.hexdigest()))
                    except OSError as e:
                        log("could not read, kept: %s (%s)" % (f["path"], e.strerror))
        except Exception as e:  # noqa: BLE001 - reported below, the run stops
            errors.append(e)
        finally:
            proc.stdin.close()

    t = threading.Thread(target=feed)
    t.start()
    parts, n, out, written = [], 0, None, 0
    whole = hashlib.sha256()
    try:
        while True:
            b = proc.stdout.read(CHUNK)
            if not b:
                break
            whole.update(b)
            while b:
                if out is None:
                    name = "%s.part%03d" % (BUNDLE, n)
                    out = open(os.path.join(outdir, name), "wb")
                    parts.append({"name": name, "hash": hashlib.sha256(), "size": 0})
                    written = 0
                take = b[: part_bytes - written]
                out.write(take)
                parts[-1]["hash"].update(take)
                parts[-1]["size"] += len(take)
                written += len(take)
                b = b[len(take):]
                if written >= part_bytes:
                    out.close()
                    out, n = None, n + 1
    finally:
        if out:
            out.close()
        t.join()
    if proc.wait() != 0 or errors:
        raise SystemExit("packing failed: " + (str(errors[0]) if errors else "openssl exit %d" % proc.returncode))
    return {
        "format": 1,
        "encryption": " ".join(ENCRYPTION[:-1]) + " (ARCHIVE_PASSPHRASE)",
        "bundle": {"name": BUNDLE, "sha256": whole.hexdigest(), "size": sum(p["size"] for p in parts)},
        "parts": [{"name": p["name"], "size": p["size"], "sha256": p["hash"].hexdigest()} for p in parts],
        "files": packed,
    }


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------- targets


class DirTarget:
    """runs/RUN/ in a folder: the parts and MANIFEST.json."""

    def __init__(self, root):
        self.root = root

    def _run(self, run):
        return os.path.join(self.root, "runs", run)

    def store(self, run, workdir, manifest):
        d = self._run(run)
        os.makedirs(d, exist_ok=True)
        for p in manifest["parts"]:
            shutil.copyfile(os.path.join(workdir, p["name"]), os.path.join(d, p["name"]))
        with open(os.path.join(d, "MANIFEST.json"), "w") as f:
            json.dump(manifest, f, indent=2)

    def fetch(self, run, name, dest):
        shutil.copyfile(os.path.join(self._run(run), name), dest)

    def manifest(self, run):
        with open(os.path.join(self._run(run), "MANIFEST.json")) as f:
            return json.load(f)

    def runs(self):
        d = os.path.join(self.root, "runs")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class GitHubTarget:
    """One release per run in a private repo; the token never leaves api.github.com / uploads.github.com."""
    API = "https://api.github.com"
    UPLOADS = "https://uploads.github.com"

    def __init__(self, repo, token=None):
        self.owner, self.name = repo.split("/", 1)
        self.token = token or os.environ.get("GITHUB_TOKEN", "")
        if not self.token:
            raise SystemExit("GITHUB_TOKEN is not set")
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _req(self, method, url, body=None, data=None, headers=None, ok=(200, 201)):
        h = {"Authorization": "token " + self.token, "Accept": "application/vnd.github+json",
             "User-Agent": "rokct-archive"}
        h.update(headers or {})
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            resp = self.opener.open(req, timeout=600)
        except urllib.error.HTTPError as e:
            if e.code in ok or (e.code in (301, 302, 307) and 302 in ok):
                return e
            raise SystemExit("GitHub answered HTTP %d for %s %s" % (e.code, method, url.split("?")[0]))
        return resp

    def _json(self, *a, **k):
        return json.loads(self._req(*a, **k).read() or b"null")

    def _repo(self):
        return "%s/repos/%s/%s" % (self.API, self.owner, self.name)

    def ensure_repo(self):
        r = self._req("GET", self._repo(), ok=(200, 404))
        if r.getcode() == 200:
            if not json.loads(r.read()).get("private"):
                raise SystemExit("%s/%s is not private; refusing to store archives there" % (self.owner, self.name))
            return
        log("creating private repo %s/%s" % (self.owner, self.name))
        self._json("POST", "%s/orgs/%s/repos" % (self.API, self.owner),
                   body={"name": self.name, "private": True, "auto_init": True,
                         "description": "Cold storage: files over a year old moved off the Master VPS"})

    def _release(self, run, create=False):
        r = self._req("GET", "%s/releases/tags/archive-%s" % (self._repo(), run), ok=(200, 404))
        if r.getcode() == 200:
            return json.loads(r.read())
        if not create:
            raise SystemExit("no stored run " + run)
        return self._json("POST", self._repo() + "/releases",
                          body={"tag_name": "archive-" + run, "name": "Archive " + run,
                                "body": "Files moved off the Master VPS. List: runs/%s/MANIFEST.json" % run})

    def store(self, run, workdir, manifest):
        self.ensure_repo()
        rel = self._release(run, create=True)
        have = {a["name"] for a in rel.get("assets", [])}
        names = [p["name"] for p in manifest["parts"]]
        man_path = os.path.join(workdir, "MANIFEST.json")
        with open(man_path, "w") as f:
            json.dump(manifest, f, indent=2)
        for name in names + ["MANIFEST.json"]:
            if name in have:
                continue
            path = os.path.join(workdir, name)
            url = "%s/repos/%s/%s/releases/%d/assets?name=%s" % (
                self.UPLOADS, self.owner, self.name, rel["id"], urllib.parse.quote(name))
            with open(path, "rb") as f:
                self._req("POST", url, data=f, headers={"Content-Type": "application/octet-stream",
                                                        "Content-Length": str(os.path.getsize(path))})
            log("stored " + name)
        # The list of moved files, readable in the repo (the release only holds encrypted parts).
        content = base64.b64encode(json.dumps(manifest, indent=2).encode()).decode()
        self._req("PUT", "%s/contents/runs/%s/MANIFEST.json" % (self._repo(), run),
                  body={"message": "archive run %s: %d files" % (run, len(manifest["files"])), "content": content},
                  ok=(200, 201, 422))

    def _asset(self, run, name):
        for a in self._release(run).get("assets", []):
            if a["name"] == name:
                return a
        raise SystemExit("run %s has no file %s" % (run, name))

    def fetch(self, run, name, dest):
        a = self._asset(run, name)
        r = self._req("GET", "%s/releases/assets/%d" % (self._repo(), a["id"]),
                      headers={"Accept": "application/octet-stream"}, ok=(200, 302))
        src = r
        if r.getcode() in (301, 302, 307):
            loc = r.headers["Location"]
            # signed download link on another host: no token goes with it
            src = urllib.request.urlopen(urllib.request.Request(loc, headers={"User-Agent": "rokct-archive"}),
                                         timeout=600)
        with open(dest, "wb") as out:
            shutil.copyfileobj(src, out, CHUNK)

    def manifest(self, run):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.json")
            self.fetch(run, "MANIFEST.json", p)
            with open(p) as f:
                return json.load(f)

    def runs(self):
        rels = self._json("GET", self._repo() + "/releases?per_page=100")
        return sorted(r["tag_name"][len("archive-"):] for r in rels if r["tag_name"].startswith("archive-"))


def target_from(spec):
    if spec.startswith("github:"):
        return GitHubTarget(spec[len("github:"):])
    if spec.startswith("dir:"):
        return DirTarget(spec[len("dir:"):])
    if spec.startswith("s3://"):
        raise SystemExit("bucket targets are not built yet: add one beside GitHubTarget in archivekit.py")
    raise SystemExit("unknown ARCHIVE_TARGET: " + spec)


# ---------------------------------------------------------------- check, remove, restore


def check_stored(target, run, manifest, scratch):
    """Download every stored part back and compare size and sha256 with the manifest. Returns problems."""
    problems = []
    whole = hashlib.sha256()
    for p in manifest["parts"]:
        dest = os.path.join(scratch, "check-" + p["name"])
        target.fetch(run, p["name"], dest)
        size = os.path.getsize(dest)
        digest = sha256_file(dest)
        with open(dest, "rb") as f:
            for b in iter(lambda: f.read(CHUNK), b""):
                whole.update(b)
        os.remove(dest)
        if size != p["size"] or digest != p["sha256"]:
            problems.append("stored part does not match: " + p["name"])
    if not problems and whole.hexdigest() != manifest["bundle"]["sha256"]:
        problems.append("stored bundle does not match")
    return problems


def remove_originals(files):
    """Remove each file only if it is still exactly what was archived. Returns (removed, kept)."""
    removed, kept = [], []
    for f in files:
        try:
            st = os.lstat(f["path"])
            if (not stat.S_ISREG(st.st_mode) or st.st_size != f["size"] or int(st.st_mtime) != f["mtime"]
                    or sha256_file(f["path"]) != f["sha256"]):
                kept.append(f["path"])
                continue
            os.remove(f["path"])
            removed.append(f["path"])
        except OSError:
            kept.append(f["path"])
    return removed, kept


def restore(target, run, outdir):
    manifest = target.manifest(run)
    os.makedirs(outdir, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=outdir) as scratch:
        bundle = os.path.join(scratch, BUNDLE)
        with open(bundle, "wb") as out:
            for p in manifest["parts"]:
                part = os.path.join(scratch, p["name"])
                target.fetch(run, p["name"], part)
                if sha256_file(part) != p["sha256"]:
                    raise SystemExit("stored part does not match: " + p["name"])
                with open(part, "rb") as src:
                    shutil.copyfileobj(src, out, CHUNK)
                os.remove(part)
        dec = subprocess.Popen(ENCRYPTION[:3] + ["-d"] + ENCRYPTION[3:] + ["-in", bundle], stdout=subprocess.PIPE)
        with tarfile.open(fileobj=dec.stdout, mode="r|") as tar:
            for member in tar:
                # plain files and folders only, and never outside outdir
                dest = os.path.realpath(os.path.join(outdir, member.name))
                if not (member.isfile() or member.isdir()) or not dest.startswith(os.path.realpath(outdir) + "/"):
                    raise SystemExit("refusing archive entry: " + member.name)
                tar.extract(member, outdir, set_attrs=False, **SAFE)
        if dec.wait() != 0:
            raise SystemExit("could not decrypt run " + run)
    return manifest


# ---------------------------------------------------------------- sweep


def sweep(folders, age_days, target_spec, apply=False, work_root="/var/tmp/rokct-archive", run=None,
          part_bytes=PART_BYTES, now=None):
    files = plan(folders, age_days, now=now)
    total = sum(f["size"] for f in files)
    log("%d files over %d days old, %.1f MB" % (len(files), age_days, total / 1e6))
    for f in files:
        log("  %s  %s  %.1f MB" % (datetime.date.fromtimestamp(f["mtime"]), f["path"], f["size"] / 1e6))
    if not apply or not files:
        if not apply:
            log("dry run: nothing moved")
        return {"files": files, "removed": [], "kept": []}
    target = target_from(target_spec)
    os.makedirs(work_root, exist_ok=True)
    free = shutil.disk_usage(work_root).free
    if free < total * 1.2 + 100 * 1000 * 1000:
        raise SystemExit("not enough free disk in %s: need %d bytes, have %d" % (work_root, total * 1.2, free))
    run = run or datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    work = tempfile.mkdtemp(prefix="run.", dir=work_root)
    try:
        manifest = pack(files, work, part_bytes=part_bytes)
        manifest["run"] = run
        manifest["age_days"] = age_days
        if not manifest["files"]:
            log("nothing left to move")
            return {"files": files, "removed": [], "kept": [f["path"] for f in files]}
        target.store(run, work, manifest)
        problems = check_stored(target, run, manifest, work)
        if problems:
            raise SystemExit("stored copy failed its check, nothing removed: " + "; ".join(problems))
        log("stored copy checked: %d parts match" % len(manifest["parts"]))
        removed, kept = remove_originals(manifest["files"])
        kept += sorted({f["path"] for f in files} - {f["path"] for f in manifest["files"]})
        log("run %s: moved %d files, kept %d" % (run, len(removed), len(kept)))
        return {"files": files, "removed": removed, "kept": kept, "run": run}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv):
    ap = argparse.ArgumentParser(prog="archivekit.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--age-days", type=int, default=365)
    p.add_argument("folders", nargs="+")
    s = sub.add_parser("sweep")
    s.add_argument("--age-days", type=int, default=365)
    s.add_argument("--target", required=True)
    s.add_argument("--apply", action="store_true")
    s.add_argument("--work", default="/var/tmp/rokct-archive")
    s.add_argument("folders", nargs="+")
    r = sub.add_parser("restore")
    r.add_argument("--target", required=True)
    r.add_argument("run")
    r.add_argument("outdir")
    ls = sub.add_parser("runs")
    ls.add_argument("--target", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "plan":
        sweep(args.folders, args.age_days, "dir:/nonexistent", apply=False)
    elif args.cmd == "sweep":
        lock = open(os.path.join(tempfile.gettempdir(), "rokct-archive.lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("another sweep is running")
        sweep(args.folders, args.age_days, args.target, apply=args.apply, work_root=args.work)
    elif args.cmd == "restore":
        m = restore(target_from(args.target), args.run, args.outdir)
        log("restored %d files into %s" % (len(m["files"]), args.outdir))
    elif args.cmd == "runs":
        for name in target_from(args.target).runs():
            print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
PY
}
echo "== archive dry run $(date -u +%FT%TZ) =="
echo "-- default folder, over a year";  run 365 /var/backups/rokct 2>&1 | tail -40
echo "-- default folder, over 30 days (what starts to qualify later)"; run 30 /var/backups/rokct 2>&1 | tail -20
echo "-- refusal check (must refuse)"; run 365 /var/lib/docker 2>&1 | tail -2
echo "-- python version"; python3 --version
echo "== end =="
