#!/usr/bin/env bash
# Puts the setup answers that a business of the platform's owner already wrote down in front of him in the app, where he
# confirms, changes or drops each one (ready-answers.yml; Ray 2026-12-28: "Questions are there just need confirmation").
# Runs as root on the Master VPS, inside the hub's container, with the hub's own code (agent bring_ready_answers).
#   look       changes nothing, on a read-only connection: how many would come in, and what stays out
#   bring      the same look first; then puts them in. Nothing counts as answered until the owner confirms it
#   take-back  the way back: takes away those he has not confirmed yet; what he confirmed stays
# The answers come over stdin as {business: {"answers": {question: answer}, "look_again": {question: why}}}: private, never
# an argument and never printed. Each business gets its own only. When one of them is not on the site, nothing is changed.
# Exit: 0 fine, 1 stopped (the last line says why), 2 refused before anything was looked at.
# The run logs are public: the businesses' short names, the questions' names and counts only.
set -uo pipefail

mode=${1:-look}
ROOT_DIR=${READY_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${READY_LOCK:-/run/rokct-deploy.lock}
SWITCH_STATE=${READY_SWITCH_STATE:-/etc/rokct/one-site/state}

refuse() {
  echo "::error title=Ready answers::$*; nothing changed" >&2
  exit 2
}

[ $# -le 1 ] || refuse "one action at a time"
case "$mode" in look | bring | take-back) ;; *) refuse "the action is look, bring or take-back" ;; esac
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this works.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"
! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null || refuse "the one-site switch stopped halfway"

code=$(
  cat <<'PY'
import contextlib, json, os, sys

AGENT = "pulsar_sdk_cmds_agent_agent_cmds_ported"  # the agent SDK's calls, where the plan's answers live
SAID = (("answered", "answered by the owner already"), ("blank", "blank"), ("kept_out", "KEPT OUT, look at these by hand"),
        ("unknown", "not a question of the plan"))


class Halt(Exception):
    """Its text is one of the fixed lines below, so it may stand in the public log."""


def open_hub(write):
    """The hub's own site, as a job runs on it."""
    from pulsar import db, tenancy
    from pulsar.ignition import pulsar_api, services
    from pulsar.tenant_guards import file_conf
    env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
    root = os.environ.get("IGNITION_ROOT", "/srv/pulsar")
    url = pulsar_api.db_url(root, env)
    if not url.startswith("postgres") or not tenancy.enabled():
        raise Halt("this is not the one site")
    options = "-c%20statement_timeout%3D60000" + ("" if write else "%20-c%20default_transaction_read_only%3Don")
    database = db.connect(url + ("&" if "?" in url else "?") + "options=" + options)
    database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
    reg = services.attach_services(pulsar_api.make_registry(database), root, env)
    if os.environ.get("PULSAR_SITE_CONFIG"):
        reg.conf = file_conf(os.environ["PULSAR_SITE_CONFIG"])
    return reg


def read(stream):
    """What came over stdin, looked over before anything is opened."""
    try:
        given = json.load(stream)
        ok = isinstance(given, dict) and given and all(
            isinstance(key, str) and isinstance(row, dict) and set(row) <= {"answers", "look_again"} and isinstance(row.get("answers"), dict)
            and isinstance(row.get("look_again", {}), dict)
            and all(isinstance(x, str) for part in row.values() for pair in part.items() for x in pair)
            for key, row in given.items())
    except ValueError:
        ok = False
    if not ok:
        raise Halt("the answers did not come as expected")
    return given


def each(reg, given, what):
    """what(agent, answers and reasons) once in every business, as that business: its key with what came back."""
    from pulsar import http_api, tenancy
    agent = sys.modules.get(AGENT)
    if not hasattr(agent, "bring_ready_answers"):
        raise Halt("the hub has no place for ready answers yet, it needs an update first")
    out = {}
    for key, row in given.items():
        with tenancy.use(key), http_api.as_administrator(reg):
            out[key] = what(agent, row)
    return out


def main(mode, stream=sys.stdin, open_hub=open_hub):
    begun = False
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar import tenant_hosts
            given = read(stream)
            reg = open_hub(False)  # the first look can't write, whatever comes after it
            there = set(tenant_hosts.businesses(reg.store))
        missing = sorted(k for k in given if k not in there)
        if missing:
            raise Halt("%d of the businesses are not on the site" % len(missing))
        with contextlib.redirect_stdout(sys.stderr):
            found = each(reg, given, lambda agent, row: agent.bring_ready_answers(row["answers"], row.get("look_again"), save=False))
        for key, got in found.items():
            again = sum(1 for k in got["brought"] if given[key].get("look_again", {}).get(k))
            print("%s: %d ready answers, %d of them to look at again" % (key, len(got["brought"]), again))
            for part, words in SAID:
                if part == "kept_out" and got[part]:
                    print("%s: %s: %s" % (key, words, ", ".join(got[part])))
                elif got[part]:
                    print("%s: %d %s" % (key, len(got[part]), words))
        if mode == "look":
            print("nothing changed, this only looked")
            return 0
        with contextlib.redirect_stdout(sys.stderr):
            reg = open_hub(True)
            begun = True
            if mode == "bring":
                done = each(reg, given, lambda agent, row: agent.bring_ready_answers(row["answers"], row.get("look_again"))["brought"])
            else:
                done = each(reg, given, lambda agent, row: agent.take_ready_answers_back())
        for key, keys in done.items():
            print("%s: %d %s" % (key, len(keys), "wait for the owner now" if mode == "bring" else "taken back"))
        return 0
    except Halt as e:
        print("stopped: %s; nothing changed" % e)
    except Exception as e:  # the kind of error only: its text can hold an answer
        print("stopped (%s); %s" % (type(e).__name__, "some may be in, run look" if begun else "nothing changed"))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
PY
)
docker compose exec -T -u pulsar app python -c "$code" "$mode" 2>/dev/null
rc=$?
[ $rc = 0 ] || echo "ended with code $rc"
exit $rc
