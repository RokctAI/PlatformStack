#!/usr/bin/env bash
# Put Helios Foundry among the platform's own administrator's businesses (own-businesses-owner.yml; Ray 2027-01-01, who signed
# it up himself on the website: "I can't add Helios to my businesses"). What his other three got in two steps, in one: it goes
# on his platform list (core platform_workspaces.add), and his account there gets the owner's role beside the owner it was
# signed up with (core engine_spaces.make_owner), so that his senior chief of staff reaches it too.
# Runs as root on the Master VPS, inside the hub's container, with the hub's own code.
#   look       changes nothing, on a read-only connection: is there one Helios, who owns it, and how he stands there
#   add        the same look first; then puts it on his list with him as an owner, and looks again
#   take-back  the way back: takes it off his list and his account out of it; the owner it was signed up with stays
# One business only: the one whose company name begins with "Helios". With none, or more than one, nothing is changed. No
# password, plan or other account changes. Safe to repeat.
# Exit: 0 fine, 1 stopped (the last line says why), 2 refused before anything was looked at.
# The run logs are public: yes/no, counts and the name of the plan only, never an email, an address or an error's text.
set -uo pipefail

mode=${1:-look}
ROOT_DIR=${HELIOS_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${HELIOS_LOCK:-/run/rokct-deploy.lock}
SWITCH_STATE=${HELIOS_SWITCH_STATE:-/etc/rokct/one-site/state}

refuse() {
  echo "::error title=Helios among his own businesses::$*; nothing changed" >&2
  exit 2
}

[ $# -le 1 ] || refuse "one action at a time"
case "$mode" in look | add | take-back) ;; *) refuse "the action is look, add or take-back" ;; esac
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this works.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"
! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null || refuse "the one-site switch stopped halfway"

# The engine is named as admin_password.sh does: with take-back the hub asks it to end his sessions as an owner.
docker compose exec -T -u pulsar \
  -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
  -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 app python - "$mode" <<'PY' 2>/dev/null
import contextlib, os, sys

NAME = "helios"


def yes(value):
    return "yes" if value else "no"


class Halt(Exception):
    """Its text is one of the fixed lines below, so it may stand in the public log."""


def open_hub(write):
    """The hub's own store."""
    from pulsar import db, tenancy
    from pulsar.ignition import pulsar_api
    env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
    url = pulsar_api.db_url(os.environ.get("IGNITION_ROOT", "/srv/pulsar"), env)
    if not url.startswith("postgres") or not tenancy.enabled():
        raise Halt("this is not the one site")
    options = "-c%20statement_timeout%3D60000" + ("" if write else "%20-c%20default_transaction_read_only%3Don")
    database = db.connect(url + ("&" if "?" in url else "?") + "options=" + options)
    database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
    return pulsar_api.make_registry(database).store


def called_helios(store):
    """The keys of the businesses that work and whose company name begins with Helios."""
    from pulsar import tenancy, tenant_hosts
    with tenancy.use(tenancy.PLATFORM):
        rows = store.rows_of(tenant_hosts.BUSINESS_DOCTYPE)
    return sorted(r["name"] for r in rows if not r.get("disabled") and str(r.get("company") or "").strip().lower().startswith(NAME))


def people(store, key):
    from pulsar import tenancy
    from pulsar.http_api import USER_DOCTYPE
    with tenancy.use(key):
        return {r["name"]: dict(r) for r in store.own_rows_of(USER_DOCTYPE)}


def owners(rows):
    from pulsar import stick_access
    from pulsar.http_api import is_stick_account
    return {n for n, r in rows.items() if stick_access.OWNER_ROLE in (r.get("roles") or ())
            and r.get("enabled", 1) and not is_stick_account(r)}


def same(name, email):
    return str(name).strip().lower() == str(email).strip().lower()


def plan_of(store, key):
    from pulsar import platform_workspaces as pw, tenancy
    with tenancy.use(pw.home()):
        rows = [r for r in store.rows_of("Company Subscription") if r.get("business") == key]
    return "%s, %s" % (rows[0].get("plan"), rows[0].get("status")) if len(rows) == 1 else "%d subscriptions" % len(rows)


def look(store, admin):
    """Prints how it stands. Answers (key, his account's name there or None, is he an owner, is it on his list)."""
    from pulsar import platform_workspaces as pw
    keys = called_helios(store)
    print("businesses called Helios: %d" % len(keys))
    if len(keys) != 1:
        raise Halt("there has to be exactly one")
    key = keys[0]
    rows = people(store, key)
    own, mine = owners(rows), next((n for n in rows if same(n, admin)), None)
    first = [n for n in own if not same(n, admin)]
    listed = key in pw.businesses_of(store, admin)
    print("its plan: %s; owners beside him: %d; people in it: %d" % (plan_of(store, key), len(first), len(rows)))
    print("his account is there: %s, on his list: %s, he is an owner: %s" % (yes(mine), yes(listed), yes(mine in own)))
    if len(first) != 1:
        raise Halt("one owner was expected, the one it was signed up with")
    return key, mine, mine in own, listed


def main(mode, open_hub=open_hub):
    begun = False
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar import engine_spaces, platform_workspaces as pw
            store = open_hub(False)  # the first look can't write, whatever comes after it
            admin = pw.own_admin()
            known = bool(admin) and pw.is_admin(store, admin)
        if not known:
            raise Halt("the platform's own administrator was not found")
        key, mine, owner, listed = look(store, admin)
        if mode == "look":
            print("nothing changed, this only looked")
            return 0
        if (owner and listed) if mode == "add" else not (mine or listed):
            print("already so, nothing changed")
            return 0
        before = {n: r for n, r in people(store, key).items() if not same(n, admin)}
        with contextlib.redirect_stdout(sys.stderr):
            store = open_hub(True)
            begun = True
            if mode == "add":
                pw.add(store, admin, key, by=admin)
                engine_spaces.make_owner(store, key, admin)
                pw._log(store, "make owner", admin, key, admin)
            else:
                pw.remove(store, admin, key, by=admin)
        print("after:")
        _key, mine, owner, listed = look(store, admin)
        others = {n: r for n, r in people(store, key).items() if not same(n, admin)} == before
        print("everybody else in it as before: %s" % yes(others))
        done = (owner and listed) if mode == "add" else not (mine or listed)
        return 0 if done and others else 1
    except Halt as e:
        print("stopped: %s; %s" % (e, "look at it" if begun else "nothing changed"))
    except Exception as e:  # the kind of error only: its text can hold a record
        print("stopped (%s); %s" % (type(e).__name__, "some may be changed, run look" if begun else "nothing changed"))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
PY
rc=$?
[ $rc = 0 ] || echo "ended with code $rc"
exit $rc
