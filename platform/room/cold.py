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
"""Cold storage for old photos and files (Ray 2026-12-27: "You might not be there when server fill up").

A file that moves leaves a small marker on the server, in a folder beside the file's own and under the same name. The
marker names the object in the bucket and holds that file's own key, so the bucket only ever has bytes that nobody can
read, under names that say nothing. No database changes. Where things are:

  hub      files/tenants/<business>/private/<name>    marker files/tenants/<business>/.cold/private/<name>
  engine   artifacts/<space>/<id>                     marker cold/<space>/<id>
  dropped  files/cold-drop/ and cold-drop/            a marker put here means: erase that object

- Only a business's private files and what is in the chats move. Public pictures (a logo on an invoice, a blog cover) stay.
- The server's file goes only after its copy was fetched from the bucket again, opened, and is the same.
- Reading: the hub and the engine find the marker where the file was, hand it to this service and get the file. When the
  bucket does not answer they get 503: "not available just now", never "gone".
- Deleting needs no network: the app puts the marker in the drop folder, and this service erases the object, trying again
  until it is done. Without the marker the object can't be opened by anybody.
- The nightly backup holds the file or its marker, whichever was there, so a server that is put back reads on.

  cold.py serve              the service: POST /read with a marker answers the file; every minute the drop folders
  cold.py move --bytes N     moves the oldest files until N bytes are free; without --apply it only counts
  cold.py back [--apply]     brings everything home again (the way back)
  cold.py count              what is away and what could still go
  cold.py check              asks the bucket for every object that a marker names
  cold.py try                puts a small made-up object there, reads it back and erases it

It prints counts, never a name. Settings come from the environment: COLD_ENDPOINT, COLD_BUCKET, COLD_ACCESS_KEY,
COLD_SECRET_KEY (any S3 service), COLD_REGION (auto), COLD_AGE_DAYS (180), COLD_MIN_KB (32)."""
import argparse
import base64
import datetime
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

HUB = os.environ.get("COLD_HUB_ROOT", "/hub/files")
ENGINE = os.environ.get("COLD_ENGINE_ROOT", "/engine")
MAX_BYTES = 32 * 1024 * 1024  # an upload is 25 MB at most; a larger file stays on the server and is counted
MARKER_MAX = 4096
OBJECT = re.compile(r"v1/[0-9a-f]{32}")
PORT = 8099


class Away(Exception):
    """The bucket did not answer, or turned us away: try again later."""


class Missing(Exception):
    """The bucket answers and does not have it."""


class Wrong(Exception):
    """What came back is not what was sent."""


# ---------------------------------------------------------------- the bucket


class Bucket:
    """The four calls of an S3 service, signed by hand (AWS Signature 4), so that no package is needed."""

    def __init__(self, env=os.environ):
        self.endpoint = (env.get("COLD_ENDPOINT") or "").rstrip("/")
        self.bucket = env.get("COLD_BUCKET") or ""
        self.access, self.secret = env.get("COLD_ACCESS_KEY") or "", env.get("COLD_SECRET_KEY") or ""
        self.region = env.get("COLD_REGION") or "auto"
        self.timeout = float(env.get("COLD_TIMEOUT") or 20)
        url = urllib.parse.urlsplit(self.endpoint)
        if not (self.endpoint and self.bucket and self.access and self.secret):
            raise SystemExit("cold: no bucket is set")
        if url.scheme != "https" and env.get("COLD_PLAIN_HTTP") != "for-a-test":
            raise SystemExit("cold: the bucket's address must start with https")
        self.host, self.base = url.netloc, url.path
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _call(self, method, name, body=b""):
        path = urllib.parse.quote("%s/%s/%s" % (self.base, self.bucket, name))
        now = datetime.datetime.now(datetime.timezone.utc)
        day, at = now.strftime("%Y%m%d"), now.strftime("%Y%m%dT%H%M%SZ")
        digest = hashlib.sha256(body).hexdigest()
        signed = "host;x-amz-content-sha256;x-amz-date"
        canonical = "\n".join([method, path, "", "host:" + self.host, "x-amz-content-sha256:" + digest,
                               "x-amz-date:" + at, "", signed, digest])
        scope = "%s/%s/s3/aws4_request" % (day, self.region)
        text = "\n".join(["AWS4-HMAC-SHA256", at, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        key = ("AWS4" + self.secret).encode()
        for part in (day, self.region, "s3", "aws4_request"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        sign = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
        url = urllib.parse.urlsplit(self.endpoint)
        call = uuid.uuid4().hex[:12]  # goes along and into the log: one failing call can be found on both sides
        req = urllib.request.Request("%s://%s%s" % (url.scheme, self.host, path), method=method,
                                     data=body if method == "PUT" else None, headers={
            "x-amz-content-sha256": digest, "x-amz-date": at, "User-Agent": "sticks-cold", "X-Request-ID": call, "Authorization":
            "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (self.access, scope, signed, sign)})
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                return r.read(MAX_BYTES + 1024)
        except urllib.error.HTTPError as e:
            said = e.read(2000).decode("utf-8", "replace")
            # a wrong bucket name is a 404 too: that is a setting, not a lost file
            if e.code == 404 and "NoSuchBucket" not in said:
                raise Missing() from None
            raise Away("it answered HTTP %d (call %s)" % (e.code, call)) from None
        except (OSError, http.client.HTTPException) as e:
            raise Away("%s (call %s)" % (type(e).__name__, call)) from None

    def put(self, name, body):
        self._call("PUT", name, body)

    def get(self, name):
        return self._call("GET", name)

    def there(self, name):
        try:
            self._call("HEAD", name)
        except Missing:
            return False
        return True

    def erase(self, name):
        try:
            self._call("DELETE", name)
        except Missing:
            pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


# ---------------------------------------------------------------- a marker and what it opens


def lock_up(data):
    """(marker, locked bytes): a new object name and a new key for this file alone."""
    key, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    name = "v1/" + secrets.token_hex(16)
    marker = {"v": 1, "object": name, "key": base64.b64encode(key).decode(), "size": len(data),
              "sha256": hashlib.sha256(data).hexdigest()}
    return marker, nonce + AESGCM(key).encrypt(nonce, data, name.encode())


def marker_of(raw):
    try:
        m = json.loads(raw)
        ok = m["v"] == 1 and OBJECT.fullmatch(m["object"]) and len(base64.b64decode(m["key"], validate=True)) == 32
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise Wrong("not a marker")
    return m


def fetch(bucket, marker):
    locked = bucket.get(marker["object"])
    try:
        data = AESGCM(base64.b64decode(marker["key"])).decrypt(locked[:12], locked[12:], marker["object"].encode())
    except (InvalidTag, ValueError):
        raise Wrong("it can't be opened") from None
    if hashlib.sha256(data).hexdigest() != marker["sha256"]:
        raise Wrong("it is another file")
    return data


# ---------------------------------------------------------------- the files on the server


def _folders(root):
    try:
        with os.scandir(root) as it:
            return sorted(e.name for e in it if e.is_dir(follow_symlinks=False))
    except FileNotFoundError:
        return []


def places():
    """(folder with files, folder with their markers) of every business."""
    for b in _folders(os.path.join(HUB, "tenants")):
        if not b.startswith("."):  # a restore that is being put ready
            here = os.path.join(HUB, "tenants", b)
            yield os.path.join(here, "private"), os.path.join(here, ".cold", "private")
    for s in set(_folders(os.path.join(ENGINE, "artifacts"))) | set(_folders(os.path.join(ENGINE, "cold"))):
        yield os.path.join(ENGINE, "artifacts", s), os.path.join(ENGINE, "cold", s)


def _files(folder):
    try:
        with os.scandir(folder) as it:
            for e in it:
                if e.is_file(follow_symlinks=False):
                    yield e.path, e.name, e.stat(follow_symlinks=False)
    except FileNotFoundError:
        return


def may_go(age_days, min_bytes, now=None):
    """The files old and large enough to move, oldest first, and how many are too large to move at all."""
    before, found, large = (now or time.time()) - age_days * 86400, [], 0
    for folder, markers in places():
        for path, name, st in _files(folder):
            if ".sealing-" in name or st.st_nlink != 1 or st.st_mtime >= before or st.st_size < min_bytes:
                continue
            if st.st_size > MAX_BYTES:
                large += 1
                continue
            found.append((st.st_mtime, path, os.path.join(markers, name), st))
    found.sort(key=lambda f: f[:2])
    return found, large


def _sync(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _make(folder, like):
    """folder and what is missing above it, for the same user as like."""
    if os.path.isdir(folder):
        return
    _make(os.path.dirname(folder), like)
    os.mkdir(folder, 0o700)
    os.chown(folder, like.st_uid, like.st_gid)


def _write(path, data, like, mtime=None):
    """A whole file or none, on the disk before this returns."""
    _make(os.path.dirname(path), like)
    tmp = os.path.join(os.path.dirname(path), ".new-" + secrets.token_hex(8))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chown(tmp, like.st_uid, like.st_gid)
        os.chmod(tmp, stat.S_IMODE(like.st_mode))
        if mtime is not None:
            os.utime(tmp, (mtime, mtime))
        os.replace(tmp, path)
    except BaseException:
        _gone(tmp)
        raise
    _sync(os.path.dirname(path))


def _gone(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _same(a, b):
    return (a.st_ino, a.st_size, a.st_mtime_ns) == (b.st_ino, b.st_size, b.st_mtime_ns)


def move_one(bucket, path, marker_path, st):
    """Move one file. True when it went, False when it stays (it changed, or somebody deleted it meanwhile)."""
    with open(path, "rb") as f:
        if not _same(os.fstat(f.fileno()), st):
            return False
        data = f.read(MAX_BYTES + 1)
    if len(data) != st.st_size:
        return False
    marker, locked = lock_up(data)
    marker["mtime"], marker["mode"] = st.st_mtime, stat.S_IMODE(st.st_mode)
    old = _marker_at(marker_path)
    try:
        bucket.put(marker["object"], locked)
        if fetch(bucket, marker) != data:  # read back from the bucket before anything goes here
            raise Wrong("the copy is not the same")
        _write(marker_path, json.dumps(marker).encode(), st)
        try:
            still = _same(os.stat(path, follow_symlinks=False), st)
            if still:
                os.unlink(path)
        except FileNotFoundError:
            still = False
    except BaseException:
        # Nothing may point at a copy that is not known to be good.
        if (_marker_at(marker_path) or {}).get("object") == marker["object"] and os.path.exists(path):
            _gone(marker_path)
        if not os.path.exists(marker_path) or (_marker_at(marker_path) or {}).get("object") != marker["object"]:
            _try_erase(bucket, marker["object"])
        raise
    if not still:
        _gone(marker_path)
        _try_erase(bucket, marker["object"])
        return False
    _sync(os.path.dirname(path))
    if old:  # a run that was cut off after its marker, before the file went
        _try_erase(bucket, old["object"])
    return True


def _marker_at(path):
    try:
        with open(path, "rb") as f:
            return marker_of(f.read(MARKER_MAX))
    except (FileNotFoundError, Wrong):
        return None


def _try_erase(bucket, name):
    try:
        bucket.erase(name)
    except Away:
        pass  # it can't be opened by anybody: its key was in the marker


def move(bucket, want, age_days, min_bytes, apply=False):
    files, large = may_go(age_days, min_bytes)
    out = {"could": len(files), "could_bytes": sum(f[3].st_size for f in files), "too_large": large,
           "moved": 0, "moved_bytes": 0, "kept": 0, "stopped": ""}
    away = 0
    for _, path, marker_path, st in files if apply else ():
        if out["moved_bytes"] >= want:
            break
        try:
            if move_one(bucket, path, marker_path, st):
                out["moved"] += 1
                out["moved_bytes"] += st.st_size
                away = 0
            else:
                out["kept"] += 1
        except Away as e:
            out["kept"], away = out["kept"] + 1, away + 1
            out["stopped"] = "the bucket does not take files (%s)" % e if away == 3 else ""
        except (Wrong, Missing):
            out["kept"], away = out["kept"] + 1, away + 1
            out["stopped"] = "copies come back wrong from the bucket" if away == 3 else ""
        except OSError as e:
            out["kept"] += 1
            out["stopped"] = "the server's own disk refused (%s)" % type(e).__name__
        if out["stopped"]:
            break
    return out


def markers():
    for folder, away in places():
        for path, name, st in _files(away):
            if not name.startswith(".new-"):
                yield path, os.path.join(folder, name), st


def back(bucket, apply=False):
    """Everything home again. What the bucket does not give stays away, with its marker."""
    out = {"away": 0, "home": 0, "home_bytes": 0, "not_now": 0}
    for path, home, st in markers():
        marker = _marker_at(path)
        out["away"] += 1
        if not apply or marker is None:
            continue
        free = os.statvfs(os.path.dirname(path))
        if free.f_bavail * free.f_frsize < marker["size"] + 1024 ** 3:
            out["stopped"] = "the server has no room for them"
            break
        try:
            data = fetch(bucket, marker)
        except (Away, Missing, Wrong):
            out["not_now"] += 1
            continue
        if not os.path.exists(home):
            like = os.stat(path)
            _write(home, data, like, marker.get("mtime"))
            os.chmod(home, marker.get("mode", 0o600))
        if not os.path.exists(path):  # deleted by its owner while it came home
            _gone(home)
            continue
        _gone(path)
        _try_erase(bucket, marker["object"])
        out["home"] += 1
        out["home_bytes"] += marker["size"]
    return out


def sweep_drops(bucket):
    """Erase what the apps dropped. A marker leaves the drop folder only when its object is gone."""
    done = left = 0
    for top in (os.path.join(HUB, "cold-drop"), os.path.join(ENGINE, "cold-drop")):
        for here, dirs, files in os.walk(top, topdown=False):
            for f in files:
                path = os.path.join(here, f)
                marker = _marker_at(path)
                try:
                    if marker:
                        bucket.erase(marker["object"])
                except Away:
                    left += 1
                    continue
                _gone(path)
                done += 1
            if here != top:
                try:
                    os.rmdir(here)
                except OSError:
                    pass  # something in it is still to be erased
    return done, left


# ---------------------------------------------------------------- the service


class Service(http.server.BaseHTTPRequestHandler):
    bucket = None
    turns = threading.BoundedSemaphore(3)  # three files at a time, for its small share of memory
    server_version, sys_version = "cold", ""

    def _say(self, status, body=b"", kind="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._say(200 if self.path == "/health" else 404)

    def do_POST(self):  # noqa: N802
        size = self.headers.get("Content-Length") or ""
        if self.path != "/read" or not size.isdigit() or int(size) > MARKER_MAX:
            return self._say(400)
        raw = self.rfile.read(int(size))
        if not self.turns.acquire(timeout=25):
            return self._say(503)
        try:
            data = fetch(self.bucket, marker_of(raw))
        except Away as e:
            log("a file could not be read: " + str(e))
            return self._say(503)
        except (Missing, Wrong) as e:  # our fault, never the reader's: `check` counts these for the email
            log("A STORED FILE IS NOT WHAT IT SHOULD BE: " + (str(e) or "it is not in the bucket"))
            return self._say(503)
        finally:
            self.turns.release()
        return self._say(200, data, "application/octet-stream")

    def log_message(self, *a):
        pass


def log(text):
    print("cold: " + text, file=sys.stderr, flush=True)


def serve(bucket, port=PORT):
    def drops():
        while True:
            try:
                done, left = sweep_drops(bucket)
                if done or left:
                    log("deleted files erased from the bucket: %d, still to do: %d" % (done, left))
            except Exception as e:  # noqa: BLE001 - the next minute tries again
                log("erasing deleted files failed: " + type(e).__name__)
            time.sleep(60)
    threading.Thread(target=drops, daemon=True).start()
    Service.bucket = bucket
    http.server.ThreadingHTTPServer(("", port), Service).serve_forever()


def try_it(bucket):
    marker, locked = lock_up(b"a try")
    bucket.put(marker["object"], locked)
    fetch(bucket, marker)
    bucket.erase(marker["object"])
    if bucket.there(marker["object"]):
        raise SystemExit("cold: the bucket keeps what is erased")


def number(env, name, default):
    v = (env.get(name) or "").strip()
    if v and not v.isdigit():
        raise SystemExit("cold: %s must be a whole number" % name)
    return int(v) if v else default


def main(argv=None, env=os.environ):
    ap = argparse.ArgumentParser(prog="cold.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("serve", "count", "check", "try"):
        sub.add_parser(name)
    m = sub.add_parser("move")
    m.add_argument("--bytes", type=int, required=True)
    m.add_argument("--apply", action="store_true")
    sub.add_parser("back").add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    age, least = number(env, "COLD_AGE_DAYS", 180), number(env, "COLD_MIN_KB", 32) * 1024
    if age < 7:
        raise SystemExit("cold: COLD_AGE_DAYS must be 7 or more")
    if a.cmd == "count":
        files, large = may_go(age, least)
        away = [m for m in (_marker_at(p) for p, _, _ in markers()) if m]
        print(json.dumps({"could": len(files), "could_bytes": sum(f[3].st_size for f in files), "too_large": large,
                          "away": len(away), "away_bytes": sum(m["size"] for m in away)}))
        return 0
    bucket = Bucket(env)
    if a.cmd == "serve":
        serve(bucket)
    elif a.cmd == "move":
        out = move(bucket, a.bytes, age, least, a.apply)
        print(json.dumps(out))
        return 1 if out["stopped"] else 0
    elif a.cmd == "back":
        out = back(bucket, a.apply)
        print(json.dumps(out))
        return 1 if out["not_now"] or out.get("stopped") else 0
    elif a.cmd == "check":
        try_it(bucket)  # a wrong setting must not read as lost files
        away = missing = 0
        for path, _, _ in markers():
            marker = _marker_at(path)
            away += 1
            # looked at twice: its owner may delete it in between
            if marker is None or not bucket.there(marker["object"]) and os.path.exists(path):
                missing += 1
        print(json.dumps({"away": away, "missing": missing}))
        return 1 if missing else 0
    elif a.cmd == "try":
        try_it(bucket)
        print("the bucket takes a file, gives it back and erases it")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Away, Missing, Wrong) as e:
        sys.exit("cold: the bucket is not usable: %s" % (str(e) or type(e).__name__))
