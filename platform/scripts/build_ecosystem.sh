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

# Builds the ecosystem's images: hub, tenant, supacharge, drone (platform/pulsar/Dockerfile) and the OCR service.
# One script, called by CI (build.yml, pulsar-images-check.yml) and by people:
#
#   1. fetches the repos (FETCH=1; without it the checkouts under PULSAR_SRC are used as they are)
#   2. puts each app together from its template in The-Rokct-Protocol core/utils/pulsar/composer/:
#        control  <- control.json      what only Sticks Platforms has: the hub, fleet, sign-ups
#        rcore    <- rokctapp.json     what every business has
#      An app is a list of SDKs, each a <repo>/<sdk>; of each the folder <repo>/<sdk>/pulsar is taken.
#      Both apps go into every image: one server and one database serve the hub and all businesses.
#   3. adds the plugins (RokctAI/plugins)
#   4. lays each app's private repo, <app>_private, over it: <repo>/<sdk>/pulsar/... there replaces or adds to the same
#      folder here. That code goes into the image and nowhere else; the log says how many files, never which.
#   5. refuses Frappe: no frappe/ folder and no module that imports frappe gets into an image; collects the Python
#      packages that the SDKs ask for (sdk-requirements.txt)
#   6. builds the images
#
#   platform/scripts/build_ecosystem.sh                          # from checkouts beside PlatformStack
#   FETCH=1 GIT_TOKEN=... PULSAR_SRC=/tmp/src TAG=local platform/scripts/build_ecosystem.sh
#
# PULSAR_STAGE_ONLY=<dir>  puts the build context there and stops (CI builds it with docker/build-push-action)
# PULSAR_WHEELS=<dir>      takes the Python packages from .whl files there instead of PyPI (offline)
# PULSAR_SKIP_OCR=1        leaves the OCR image out
# PRIVATE=0                leaves the private repos out (somebody without access to them can still try a build)
#
# Settings and keys are not part of the build: the deploy passes them to the running server (build.yml, deploy-master).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${PULSAR_SRC:-$(cd "$HERE/../.." && pwd)}"
TAG="${TAG:-local}"
ORG_URL="${ORG_URL:-https://github.com/RokctAI}"
APPS="control:control rcore:rokctapp" # <app>:<its template>
REPOS="core control pay corporate zones agent hardware productivity commerce designer Users plugins"
PRIVATE="${PRIVATE:-1}"

stop() {
  echo "build_ecosystem: $*" >&2
  exit 1
}
warn() { if [ "${GITHUB_ACTIONS:-}" = true ]; then echo "::warning title=build_ecosystem::$*"; else echo "warning: $*" >&2; fi; }

if [ -n "${PULSAR_STAGE_ONLY:-}" ]; then
  STAGE="$PULSAR_STAGE_ONLY"
  mkdir -p "$STAGE"
  [ -z "$(ls -A "$STAGE")" ] || stop "$STAGE is not empty: an older build's files would get into this one"
  STAGE="$(cd "$STAGE" && pwd)"
else
  STAGE="$(mktemp -d)"
  trap 'rm -rf "$STAGE"' EXIT
fi

# ---- 1. fetch ----
fetch() { git clone -q --depth 1 "$ORG_URL/$1" "$SRC/$1" 2>/dev/null; }
if [ "${FETCH:-0}" = 1 ]; then
  if [ -n "${GIT_TOKEN:-}" ]; then
    # as a setting in the environment: on a command line everybody on the machine could read it
    GIT_CONFIG_COUNT=1
    GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader"
    GIT_CONFIG_VALUE_0="Authorization: Basic $(printf 'x-access-token:%s' "$GIT_TOKEN" | base64 -w0)"
    export GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0
  fi
  export GIT_TERMINAL_PROMPT=0
  mkdir -p "$SRC"
  # A repo that can't be fetched stops the build: an image without it would take its part off the server.
  for repo in The-Rokct-Protocol $REPOS; do
    [ -d "$SRC/$repo" ] || fetch "$repo" || stop "could not fetch $repo"
  done
  if [ "$PRIVATE" = 1 ]; then
    for pair in $APPS; do
      [ -d "$SRC/${pair%%:*}_private" ] || fetch "${pair%%:*}_private" || stop "could not fetch the private code of ${pair%%:*}"
    done
  fi
fi
[ -d "$SRC/core/pulsar/pulsar" ] || stop "no core checkout at $SRC/core"
TEMPLATES="$SRC/The-Rokct-Protocol/core/utils/pulsar/composer"
[ -d "$TEMPLATES" ] || stop "no templates at $TEMPLATES (checkout of The-Rokct-Protocol)"

# ---- 2. the apps, from their templates ----
mkdir -p "$STAGE/framework" "$STAGE/sdk" "$STAGE/plugins/plugins"
copy() { # copy a pulsar/ folder without tests, caches or bytecode
  mkdir -p "$2"
  tar -C "$1" --exclude='frappe' --exclude='__pycache__' --exclude='*.pyc' --exclude='tests' --exclude='cmds_tests' -cf - . | tar -C "$2" -xf -
}
sdks_of() { # <template> <sdks|leave_out>: the SDKs of its app, or the ones it leaves out, as <repo>/<sdk>
  python3 - "$TEMPLATES/$1.json" "$2" <<'PY'
import json, sys
t = json.load(open(sys.argv[1], encoding="utf-8"))
out = t.get("leave_out", [])
print("\n".join(out if sys.argv[2] == "leave_out" else [s for s in dict.fromkeys(t["sdks"]) if s not in out]))
PY
}
copy "$SRC/core/pulsar" "$STAGE/framework"
off=""
for pair in $APPS; do
  app="${pair%%:*}" template="${pair##*:}"
  [ -f "$TEMPLATES/$template.json" ] || stop "no template $template.json for the app $app"
  mine="$(sdks_of "$template" sdks)" || stop "the template $template.json can't be read"
  off="$off $(sdks_of "$template" leave_out | tr '\n' ' ')"
  for sdk in $mine; do
    # an SDK that the template asks for and that isn't there would silently take a part off the server
    [ -d "$SRC/$sdk/pulsar" ] || stop "$template.json asks for $sdk, and there is no $sdk/pulsar"
    [ -d "$STAGE/sdk/$sdk/pulsar" ] || copy "$SRC/$sdk/pulsar" "$STAGE/sdk/$sdk/pulsar"
  done
  echo "$app ($template.json): $(echo "$mine" | wc -l) SDKs: $(echo "$mine" | tr '\n' ' ')"
done
# An SDK that no template names goes in as well, with a warning: a forgotten line must not take a part off the server.
# To leave one out on purpose, name it in a template's leave_out.
unnamed=""
for repo in $REPOS; do
  [ "$repo" = plugins ] && continue
  [ -d "$SRC/$repo" ] || stop "no checkout of $repo at $SRC"
  for pkg in "$SRC/$repo"/*/pulsar; do
    [ -d "$pkg" ] || continue
    sdk="${pkg#"$SRC/"}" sdk="${sdk%/pulsar}"
    [ "$sdk" = core/pulsar ] && continue
    [ -d "$STAGE/sdk/$sdk/pulsar" ] && continue
    case " $off " in *" $sdk "*) echo "left out on purpose: $sdk" && continue ;; esac
    unnamed="$unnamed $sdk"
    copy "$pkg" "$STAGE/sdk/$sdk/pulsar"
  done
done
[ -z "$unnamed" ] || warn "in no template, built in all the same:$unnamed. Name them in control.json or rokctapp.json."

# ---- 3. plugins ----
# Each plugins/<id>/pulsar goes to plugins/plugins/<id>/pulsar, read through PULSAR_PLUGINS_ROOT (core
# sdk_cmds_v16.cmd_files). Folders starting with _ (the template) are skipped.
[ -d "$SRC/plugins/plugins" ] || stop "no checkout of plugins at $SRC"
for pkg in "$SRC/plugins/plugins"/*/pulsar; do
  [ -d "$pkg" ] || continue
  id="$(basename "$(dirname "$pkg")")"
  case "$id" in _*) continue ;; esac
  copy "$pkg" "$STAGE/plugins/plugins/$id/pulsar"
done

# ---- 5. no Frappe (used by step 4 as well, before private code is laid over) ----
# refuse a frappe/ folder or a module that really imports frappe (parsed, so a docstring that says
# "from frappe.session" is not an import). Prints where, or with "quiet" only how many.
no_frappe() {
  python3 - "$1" "${2:-}" <<'PY'
import ast, pathlib, sys
root = pathlib.Path(sys.argv[1])
bad = [str(d) for d in root.rglob("frappe") if d.is_dir()]
for f in root.rglob("*.py"):
    try:
        tree = ast.parse(f.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        continue
    for n in ast.walk(tree):
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) and n.level == 0 else []
        if any(m == "frappe" or m.startswith("frappe.") for m in names):
            bad.append(f"{f}:{n.lineno}")
if bad:
    print(f"{len(bad)} places" if sys.argv[2] == "quiet" else "\n".join(bad), file=sys.stderr)
sys.exit(1 if bad else 0)
PY
}

# ---- 4. the apps' private code ----
if [ "$PRIVATE" = 1 ]; then
  for pair in $APPS; do
    app="${pair%%:*}" from="$SRC/${pair%%:*}_private"
    [ -d "$from" ] || stop "no checkout of the private code of $app (PRIVATE=0 builds without it)"
    n=0
    for pkg in "$from"/*/*/pulsar; do
      [ -d "$pkg" ] || continue
      no_frappe "$pkg" quiet || stop "the private code of $app imports Frappe: port it first"
      n=$((n + $(find "$pkg" -type f -not -path '*/tests/*' -not -path '*/cmds_tests/*' -not -name '*.pyc' | wc -l)))
      copy "$pkg" "$STAGE/sdk/${pkg#"$from/"}"
    done
    echo "$app: $n files of its private code are for Pulsar and go into the image"
  done
else
  warn "built without the private code of the apps"
fi
no_frappe "$STAGE" || stop "the build holds a frappe/ folder or a frappe import"

# The Python packages that the SDKs themselves ask for (<sdk>/pulsar/requirements.txt). The old build installed them with
# each app; without them a part of an SDK fails on the server while its tests pass elsewhere.
find "$STAGE/sdk" "$STAGE/plugins" -path '*/pulsar/requirements.txt' -print0 | sort -z |
  xargs -0 -r awk 1 | tr -d '\r' | { grep -vE '^[[:space:]]*(#|$)' || true; } | sort -u >"$STAGE/sdk-requirements.txt"
echo "$(wc -l <"$STAGE/sdk-requirements.txt") lines of packages from the SDKs go into the image"

# ---- 6. the images ----
cp "$HERE/pulsar/Dockerfile" "$HERE/pulsar/entrypoint.sh" "$HERE/pulsar/sticks-engine-entrypoint.sh" "$HERE/pulsar/sticks-init" "$HERE/whats_new.json" "$STAGE/"
mkdir -p "$STAGE/wheels"
if [ -n "${PULSAR_WHEELS:-}" ]; then cp "$PULSAR_WHEELS"/*.whl "$STAGE/wheels/"; fi
if [ -n "${PULSAR_STAGE_ONLY:-}" ]; then
  echo "staged $STAGE"
  exit 0
fi
for target in pulsar-hub pulsar-tenant pulsar-supacharge pulsar-drone; do
  docker build -f "$STAGE/Dockerfile" --target "$target" -t "$target:$TAG" "$STAGE"
done
echo "built pulsar-hub:$TAG pulsar-tenant:$TAG pulsar-supacharge:$TAG pulsar-drone:$TAG"
# The OCR service image (pulsar-ocr), from core's own Dockerfile.
if [ -z "${PULSAR_SKIP_OCR:-}" ] && [ -f "$SRC/core/pulsar/services/ocr/Dockerfile" ]; then
  docker build -f "$SRC/core/pulsar/services/ocr/Dockerfile" -t "pulsar-ocr:$TAG" "$SRC/core/pulsar"
fi
