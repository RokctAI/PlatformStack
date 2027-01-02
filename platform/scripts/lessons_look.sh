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
# Can the server open Supacharge's lessons with the hub's GitHub connection, and nothing else there (agent queue item 447)?
# It only looks: own-businesses-owner.yml sends it along for one call, and it uses the hub's own code inside the hub's
# container, on a read-only connection to the database, in Supacharge's business. It asks the engine for the same short pass
# that a download asks for, opens one small lesson recording and one voice file, and throws both away. The logs are public:
# yes, no, counts and the fixed lines below only, never the pass, a file's name or address, or an error's text.
# Exit: 0 it can, 1 it can't (the line says why), 2 refused before anything was looked at.
set -uo pipefail

ROOT_DIR=${LESSONS_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${LESSONS_LOCK:-/run/rokct-deploy.lock}

refuse() {
  echo "::error title=Supacharge's lessons::$*; nothing was looked at" >&2
  exit 2
}

[ $# -eq 0 ] || refuse "lessons_look.sh takes nothing"
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this looks.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"

docker compose exec -T -u pulsar \
  -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
  -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 app python - <<'PY' 2>/dev/null
import contextlib, os, sys, urllib.error, urllib.request

BUSINESS = "supacharge"
API, OWNER, REPO = "https://api.github.com", "RokctAI", "lessons"
PRIVATE = "agent"  # a private repo beside it, which the pass may not open
RECORDINGS = "stems-"  # the releases with recordings of real lessons
#: The engine's own fixed words for a refusal (sticks-server lessons-pass.ts), and what this says for each.
WHY = (("has not connected", "the hub has not connected RokctAI"),
       ("has ended", "the hub's GitHub connection has ended, it has to be connected again"),
       ("does not include the lessons", "RokctAI is connected, but the lessons repo is not ticked on GitHub"),
       ("opens more than the lessons", "GitHub's pass opened more than the lessons, so it was thrown away"),
       ("not set up", "GitHub is not set up on this server"),
       ("did not answer", "GitHub did not answer the engine"))


def yes(value):
    return "yes" if value else "no"


def open_hub():
    """The hub's registry on one connection that can't change anything."""
    from pulsar import db, tenancy
    from pulsar.ignition import pulsar_api, services
    from pulsar.tenant_guards import file_conf
    env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
    root = os.environ.get("IGNITION_ROOT", "/srv/pulsar")
    url = pulsar_api.db_url(root, env)
    if not url.startswith("postgres") or not tenancy.enabled():
        raise RuntimeError("not the one site")
    options = "-c%20statement_timeout%3D60000%20-c%20default_transaction_read_only%3Don"
    database = db.connect(url + ("&" if "?" in url else "?") + "options=" + options)
    database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
    reg = services.attach_services(pulsar_api.make_registry(database), root, env)  # as the hub itself starts
    if os.environ.get("PULSAR_SITE_CONFIG"):
        reg.conf = file_conf(os.environ["PULSAR_SITE_CONFIG"])
    return reg


@contextlib.contextmanager
def in_the_school(reg):
    from pulsar import http_api, tenancy
    with tenancy.use(BUSINESS), http_api.as_administrator(reg):
        yield


def lib(sdk, name):
    """A module of the hub's own lms or replay code, as its calls load it."""
    for key, module in list(sys.modules.items()):
        if key.startswith("pulsar_sdk_cmds_") and "_%s_" % sdk in key and hasattr(module, "_lib"):
            return module._lib(name)
    raise LookupError(sdk)


def refusal():
    """Why the engine gives no pass, in one of the fixed lines."""
    from pulsar import engine_registration
    said = []

    def ask(req, timeout=None):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            text = e.read(2000).decode("utf-8", "replace")
            said.append(next((line for words, line in WHY if words in text), "the engine refused (HTTP %d)" % e.code))
            raise
    engine_registration.post_engine("/internal/lessons/pass", {}, post=ask)
    return said[0] if said else "the engine did not answer"


def tags():
    """The names of every release there, newest first."""
    from pulsar import sdk_fx_v16 as fx
    replay, found = lib("replay", "release_pipeline"), []
    for page in range(1, 31):
        r = fx.requests.get("%s/repos/%s/%s/releases?per_page=100&page=%d" % (API, OWNER, REPO, page), headers=replay._headers(), timeout=60)
        if r.status_code != 200:
            raise RuntimeError("releases")
        found += [str(x.get("tag_name")) for x in r.json()]
        if len(r.json()) < 100:
            break
    return found


def look():
    """[(what, whether it is right)]; raises when it can't be told."""
    from pulsar import sdk_fx_v16 as fx
    repo, voice, replay = lib("lms", "lessons_repo"), lib("lms", "voice"), lib("replay", "release_pipeline")
    own_key = bool(str(fx.conf.get("github_personal_access_token") or "").strip())
    seen = [("the server uses the hub's connection, not a key of its own", not own_key)]
    if not repo.token():
        return seen + [("the engine gives a pass for the lessons (%s)" % refusal(), False)]
    seen.append(("the engine gives a pass for the lessons", True))

    def github(path):
        return fx.requests.get(API + path, headers=replay._headers(), timeout=60)
    tree = [e for e in voice._fetch_tree() if isinstance(e.get("size"), int) and e["size"] > 0]
    seen.append(("it sees the voice files", bool(tree)))
    if tree:
        small = min(tree, key=lambda e: e["size"])
        seen.append(("one voice file opens, whole", len(voice.download_blob(small["sha"], small["size"])) == small["size"]))
    tag = next((t for t in tags() if t.startswith(RECORDINGS)), None)
    release = replay.get_release_by_tag(tag) if tag else None
    sounds = [a for a in replay.assets_by_name(release).values() if str(a.get("name")).endswith(".mp3")]
    small = min(sounds, key=lambda a: a["size"]) if sounds else None
    seen.append(("one recording of a real lesson opens, whole", bool(small) and len(replay.download_asset(small["id"])) == small["size"] > 0))
    r = github("/installation/repositories?per_page=100")
    names = [str(x.get("full_name")).lower() for x in r.json().get("repositories", [])] if r.status_code == 200 else None
    seen.append(("the pass opens the lessons and no other repo", names == [("%s/%s" % (OWNER, REPO)).lower()]))
    seen.append(("a private repo beside it stays closed", github("/repos/%s/%s" % (OWNER, PRIVATE)).status_code in (403, 404)))
    return seen


def main(open_hub=open_hub, in_the_school=in_the_school):
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            reg = open_hub()
            with in_the_school(reg):
                seen = look()
                ready = sum(t.startswith("lesson-") for t in tags()) if all(ok for _, ok in seen) else None
        for what, ok in seen:
            print("%s: %s" % (what, yes(ok)))
        if ready is not None:
            print("finished lessons there for pupils: %d" % ready)
        return 0 if ready is not None else 1
    except Exception as e:  # the kind of error only: its text can hold an address
        print("stopped (%s); nothing changed" % type(e).__name__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
PY
