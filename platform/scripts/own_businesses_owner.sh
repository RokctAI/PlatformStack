#!/usr/bin/env bash
# Make the platform's own administrator an owner of his own businesses, beside the owner each was made with
# (own-businesses-owner.yml; Ray 2026-12-26: "Yes", to "I suggest making you an owner in all three, beside those
# accounts"). Only an owner's yes counts for what a Stick may open and for the setup questions.
# Runs as root on the Master VPS, inside the hub's container, with the hub's own code (core engine_spaces.make_owner).
#   look       changes nothing, on a read-only connection: who owns each business, and how the administrator stands there
#   give       the same look first; then adds the one role "Sticks Owner" to his account in the three, and looks again
#   take-back  the way back: takes that one role off his account in the three, and leaves the owner each was made with
# Supacharge, Cortex Agency and Polaris only. Nobody is removed, and no password, sign-in or other role changes. When
# anything is not as expected in one of the three, nothing is changed in any of them. Safe to repeat.
# Exit: 0 fine, 1 stopped (the last line says why), 2 refused before anything was looked at.
# The run logs are public: short names, yes/no and counts only, never an email or an error's text.
set -uo pipefail

mode=${1:-look}
ROOT_DIR=${OWNER_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${OWNER_LOCK:-/run/rokct-deploy.lock}
SWITCH_STATE=${OWNER_SWITCH_STATE:-/etc/rokct/one-site/state}

refuse() {
  echo "::error title=Owner of his own businesses::$*; nothing changed" >&2
  exit 2
}

[ $# -le 1 ] || refuse "one action at a time"
case "$mode" in look | give | take-back) ;; *) refuse "the action is look, give or take-back" ;; esac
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

KEYS = ("supacharge", "cortex", "polaris")
CMD = "control:setup_own_businesses"  # without apply it only answers what the three were made with
LEAVE_OUT = ("modified", "modified_by")


def yes(value):
    return "yes" if value else "no"


class Halt(Exception):
    """Its text is one of the fixed lines below, so it may stand in the public log."""


def open_hub(write):
    """The hub's own store, and the email each business was made with."""
    from pulsar import db, http_api, platform_workspaces, tenancy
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
    with tenancy.use(platform_workspaces.home()), http_api.as_administrator(reg):
        rows = http_api.WHITELIST[CMD]["fn"](apply=0)["businesses"]
    return reg.store, {row["business"]: row.get("owner") for row in rows}


def people(store, key):
    from pulsar import tenancy
    from pulsar.http_api import USER_DOCTYPE
    with tenancy.use(key):
        return {r["name"]: {k: v for k, v in r.items() if k not in LEAVE_OUT} for r in store.own_rows_of(USER_DOCTYPE)}


def owners(rows):
    from pulsar import stick_access
    from pulsar.http_api import is_stick_account
    return {n for n, r in rows.items() if stick_access.OWNER_ROLE in (r.get("roles") or ())
            and r.get("enabled", 1) and not is_stick_account(r)}


def same(name, email):
    return bool(email) and str(name).strip().lower() == str(email).strip().lower()


def look(store, admin, made_with):
    """Prints how the three stand. Answers ({key: his account's name there}, what is not as expected)."""
    from pulsar import business_admin, engine_registration, platform_workspaces as pw, tenancy, tenant_hosts
    there, listed, his, wrong = set(tenant_hosts.businesses(store)), set(pw.businesses_of(store, admin)), {}, []
    for key in KEYS:
        if key not in there:
            print("%s: not on the one site" % key)
            wrong.append(key)
            continue
        rows = people(store, key)
        own = owners(rows)
        names = [n for n in rows if same(n, admin)]
        row = rows[names[0]] if len(names) == 1 else {}
        first = any(same(n, made_with.get(key)) for n in own)
        others = [n for n in own if not same(n, made_with.get(key)) and not same(n, admin)]
        ok = row and row.get("enabled", 1) and row.get(pw.MEMBER_FLAG) and key in listed \
            and business_admin.ROLE in (row.get("roles") or ()) and first and not others
        with tenancy.use(key):
            role = engine_registration.place_role(row) if row else None
        print("%s: owners %d, the one it was made with is one: %s, others nobody expects: %d; his account is there: %s, on "
              "his list: %s, he is an owner: %s, his role with the Sticks: %s" % (
                  key, len(own), yes(first), len(others), yes(row), yes(key in listed),
                  yes(names and names[0] in own), role or "none"))
        if ok:
            his[key] = names[0]
        else:
            wrong.append(key)
    return his, wrong


def give(store, key, name):
    from pulsar import engine_spaces
    engine_spaces.make_owner(store, key, name)


def take_back(store, key, name):
    from pulsar import stick_access, tenancy
    from pulsar.http_api import StoreUsers
    with tenancy.use(key):
        users = StoreUsers(store)
        users.set_user(name, roles=users.roles(name) - {stick_access.OWNER_ROLE})


def change(store, admin, his, act, wanted):
    """Does act in each of the three where he is not yet as wanted, and compares every person there before and after."""
    from pulsar import platform_workspaces as pw, stick_access, tenant_hosts
    everywhere = {k: owners(people(store, k)) for k in tenant_hosts.businesses(store) if k not in KEYS}
    good = True
    for key in KEYS:
        name, before = his[key], people(store, key)
        if (name in owners(before)) == wanted:
            print("%s: already so, nothing changed" % key)
            continue
        act(store, key, name)
        pw._log(store, "make owner" if wanted else "take owner back", admin, key, admin)
        after = people(store, key)
        mine = dict(before[name], roles=sorted(set(before[name].get("roles") or ()) ^ {stick_access.OWNER_ROLE}))
        others = {n: r for n, r in after.items() if n != name} == {n: r for n, r in before.items() if n != name}
        only = dict(after.get(name) or {}, roles=sorted((after.get(name) or {}).get("roles") or ())) == mine
        print("%s: done; only that one role changed on his account: %s; everybody else as before: %s" % (key, yes(only), yes(others)))
        good = good and only and others
    now = {k: owners(people(store, k)) for k in everywhere}
    print("the owners of the other %d businesses are as before: %s" % (len(everywhere), yes(now == everywhere)))
    return good and now == everywhere


def main(mode, open_hub=open_hub):
    begun = False
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar import platform_workspaces as pw
            store, made_with = open_hub(False)  # the first look can't write, whatever comes after it
            admin = pw.own_admin()
            known = bool(admin) and pw.is_admin(store, admin)
        if not known:
            raise Halt("the platform's own administrator was not found")
        his, wrong = look(store, admin, made_with)
        if wrong:
            raise Halt("not as expected in %s" % ", ".join(wrong))
        if mode == "look":
            print("as expected in all three; nothing changed, this only looked")
            return 0
        with contextlib.redirect_stdout(sys.stderr):
            store, made_with = open_hub(True)
        begun = True
        good = change(store, admin, his, give if mode == "give" else take_back, mode == "give")
        print("after:")
        his, wrong = look(store, admin, made_with)
        return 0 if good and not wrong else 1
    except Halt as e:
        print("stopped: %s; nothing changed" % e)
    except Exception as e:  # the kind of error only: its text can hold a record
        print("stopped (%s); %s" % (type(e).__name__, "some may be changed, run look" if begun else "nothing changed"))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
PY
rc=$?
[ $rc = 0 ] || echo "ended with code $rc"
exit $rc
