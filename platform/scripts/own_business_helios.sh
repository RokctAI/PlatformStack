#!/usr/bin/env bash
# Put Helios Foundry among the platform's own administrator's businesses (own-businesses-owner.yml; Ray 2027-01-01, who signed
# it up himself on the website: "I can't add Helios to my businesses"). What his other three got in two steps, in one: it goes
# on his platform list (core platform_workspaces.add), and his account there gets the owner's role beside the owner it was
# signed up with (core engine_spaces.make_owner), so that his senior chief of staff reaches it too.
# Runs as root on the Master VPS, inside the hub's container, with the hub's own code.
#   look       changes nothing, on a read-only connection: is there one Helios, who owns it, and how he stands there; its plan,
#              whether strangers can sign up there, and what the Sticks engine holds of it
#   add        the same look first; then puts it on his list with him as an owner, and looks again
#   free       moves its plan to the coupon of his other businesses: free until he ends it, no last free day (Ray 2027-01-02: "Move
#              Helios to free until can pay like my other businesses"). The plan itself and what it holds stay as they are.
#   free-back  the way back: the coupon and the last free day that it had before
#   take-back  the way back: takes it off his list and his account out of it; the owner it was signed up with stays
# One business only: the one whose company name begins with "Helios". With none, or more than one, nothing is changed. No
# password or other account changes, and no plan is swapped or charged. Safe to repeat.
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
case "$mode" in look | add | take-back | free | free-back) ;; *) refuse "the action is look, add, take-back, free or free-back" ;; esac
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this works.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"
! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null || refuse "the one-site switch stopped halfway"

# The engine is named as admin_password.sh does: with take-back the hub asks it to end his sessions as an owner.
docker compose exec -T -u pulsar \
  -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
  -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 app python - "$mode" <<'PY' 2>/dev/null
import contextlib, datetime, json, os, re, sys, uuid

NAME = "helios"
SUB, COUPON, EVENT = "Company Subscription", "Subscription Voucher", "Lifecycle Event"
OWN_COUPON = "SP-OWN-BUSINESSES"  # control fleet lib/own_businesses.py
MOVED = ("applied_voucher", "trial_ends_on", "modified", "modified_by")
SAID = "On the coupon of the owner's own businesses"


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


def subscription_of(store, key):
    """Its subscription's row, or how many there are. A sign-up's names the business by its address (agent subscriptions)."""
    from pulsar import platform_workspaces as pw, tenancy, tenant_hosts
    hosts = tenant_hosts.hosts_for_store(store)
    with tenancy.use(pw.home()):
        rows = [r for r in store.rows_of("Company Subscription") if (str(r.get("business") or "").strip().lower()
                or (hosts.business_for(r["site_name"]) if r.get("site_name") else None)) == key]
    return rows[0] if len(rows) == 1 else len(rows)


def plan_of(store, key):
    sub = subscription_of(store, key)
    return "%d subscriptions" % sub if isinstance(sub, int) else "%s, %s" % (sub.get("plan"), sub.get("status"))


def on(value):
    return str(value or "0") not in ("0", "", "False")


def coupon_of(store, code):
    rows = [c for c in store.rows_of(COUPON) if code and code in (c["name"], c.get("voucher_code"))]
    return rows[0] if len(rows) == 1 else None


def until_ended(coupon):
    return bool(coupon) and coupon.get("voucher_type") == "Free Access" and on(coupon.get("until_ended"))


def free_now(store, key):
    """(is its plan free until he ends it, its last free day), and prints both."""
    from pulsar import platform_workspaces as pw, tenancy
    sub = subscription_of(store, key)
    if isinstance(sub, int):
        raise Halt("one subscription was expected")
    with tenancy.use(pw.home()):
        free = until_ended(coupon_of(store, sub.get("applied_voucher")))
    day = str(sub.get("trial_ends_on") or "")[:10]
    print("free until he ends it: %s, its last free day: %s" % (yes(free), day or "none"))
    return sub, free and not day


def set_free(store, sub, to, day, said, detail):
    """Only these two fields, and the note that says what stood there."""
    store.change(SUB, sub["name"], {"applied_voucher": to, "trial_ends_on": day})
    store.insert(EVENT, {
        "name": uuid.uuid4().hex[:10], "subscription": sub["name"], "kind": "Extend", "from_state": sub.get("status") or "",
        "to_state": sub.get("status") or "", "at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "actor": "own-business-helios",
        "reason": said, "detail": json.dumps(detail, sort_keys=True)})


def free(store, key, back):
    """Moves it, after every look that can say no."""
    from pulsar import platform_workspaces as pw, tenancy
    sub = subscription_of(store, key)
    with tenancy.use(pw.home()):
        if back:
            notes = [e for e in store.rows_of(EVENT) if e.get("subscription") == sub["name"] and e.get("reason") == SAID]
            if not notes:
                raise Halt("there is no note of what it had before")
            was = json.loads(max(notes, key=lambda e: str(e.get("at")))["detail"])
            return lambda store: set_free(store, sub, was["coupon"], was["last_free_day"], "Back on the coupon it had before", {})
        own = coupon_of(store, OWN_COUPON)
        if not until_ended(own) or not on(own.get("is_active")):
            raise Halt("the coupon of his other businesses was not found as it should be")
        plans = [re.sub(r"\s*\((Monthly|Yearly)\)\s*$", "", p.strip()) for p in re.split(r"[\n,]", str(own.get("plans") or "")) if p.strip()]
        if plans and re.sub(r"\s*\((Monthly|Yearly)\)\s*$", "", str(sub.get("plan"))) not in plans:
            raise Halt("that coupon is not for its plan")
        if sub.get("status") != "Active":
            raise Halt("its plan is not active")
        paid = [r for r in store.rows_of("PayFast Signup") if r.get("subscription") == sub["name"] and (
            r.get("payfast_token") or r.get("state") in ("Paid", "Provisioning"))]
        paid += [r for r in store.rows_of("Play Purchase") if r.get("subscription") == sub["name"]]
        if paid or sub.get("next_billing_date"):
            raise Halt("somebody pays for it")
        detail = {"coupon": sub.get("applied_voucher"), "last_free_day": str(sub.get("trial_ends_on") or "")[:10] or None}
        return lambda store: set_free(store, sub, own["name"], None, SAID, detail)


def door(store, key):
    """(can strangers sign up there, its approved shops)."""
    from pulsar import tenancy
    with tenancy.use(key):
        return not int((store.get("Website Settings", "Website Settings") or {}).get("disable_signup") or 0), \
            len(store.rows_where("Shop", {"status": "approved"}))


def doors(store, key):
    """Prints what only the look tells: Helios' own door and email, and every business that lets strangers in with no shop."""
    from pulsar import engine_spaces, platform_workspaces as pw, tenancy, tenant_hosts
    sub, (open_, shops) = subscription_of(store, key), door(store, key)
    print("email confirmed: %s, the Sticks engine still has to take it in: %s" % (
        "no subscription" if isinstance(sub, int) else yes(sub.get("email_verified_on")), yes(engine_spaces.engine_waits(store, key))))
    print("strangers can sign up there: %s, approved shops: %d" % (yes(open_), shops))
    with tenancy.use(tenancy.PLATFORM):
        keys = [r["name"] for r in store.rows_of(tenant_hosts.BUSINESS_DOCTYPE) if not r.get("disabled") and r["name"] != pw.home()]
    found = [door(store, k) for k in keys]
    print("businesses beside the platform's own: %d, open to strangers: %d, of those without an approved shop: %d" % (
        len(found), sum(o for o, _n in found), sum(o and not n for o, n in found)))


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
            from pulsar import engine_spaces, platform_workspaces as pw, tenancy
            store = open_hub(False)  # the first look can't write, whatever comes after it
            admin = pw.own_admin()
            known = bool(admin) and pw.is_admin(store, admin)
        if not known:
            raise Halt("the platform's own administrator was not found")
        key, mine, owner, listed = look(store, admin)
        if mode in ("look", "free", "free-back"):
            sub, is_free = free_now(store, key)
        if mode == "look":
            doors(store, key)
            print("nothing changed, this only looked")
            return 0
        if mode in ("free", "free-back"):
            if is_free == (mode == "free"):
                print("already so, nothing changed")
                return 0
            if not listed:
                raise Halt("it is not among his own businesses")
            move = free(store, key, mode == "free-back")
            with contextlib.redirect_stdout(sys.stderr):
                store = open_hub(True)
                begun = True
                with tenancy.use(pw.home()):
                    move(store)
            print("after:")
            now, is_free = free_now(store, key)
            kept = {k: v for k, v in now.items() if k not in MOVED} == {k: v for k, v in sub.items() if k not in MOVED}
            print("everything else of its plan as before: %s" % yes(kept))
            return 0 if kept and is_free == (mode == "free") else 1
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
[ "$mode" = look ] || exit $rc
seen=0
# What the engine holds of it: counts only, on a read-only connection. The engine's tenant is the business's key, which no
# log shows, so its space is found by the company's name.
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=20000' "${HUB_DB_CONTAINER:-platform-db-1}" \
  psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d sticks_shared <<'SQL' 2>/dev/null || seen=1
WITH mine AS (SELECT t.* FROM sticks_tenants t JOIN organization o ON o.id = t.org_id WHERE o.name ILIKE 'helios%')
SELECT 'the engine: spaces of it ' || (SELECT count(*) FROM mine)
  || ', Sticks at work ' || (SELECT count(*) FROM bots b JOIN spaces s ON s.id = b."spaceId" JOIN mine m ON m.org_id = s."organizationId" WHERE b."archivedAt" IS NULL)
  || ', put away ' || (SELECT count(*) FROM bots b JOIN spaces s ON s.id = b."spaceId" JOIN mine m ON m.org_id = s."organizationId" WHERE b."archivedAt" IS NOT NULL)
  || ', people who opened it ' || (SELECT count(*) FROM member p JOIN mine m ON m.org_id = p."organizationId")
  || ', of those from the platform address ' || (SELECT count(*) FROM sticks_platform_caller c JOIN mine m ON lower(c.user_id) LIKE lower(m.user_prefix) || '/%');
SQL
[ $seen = 0 ] || echo "the engine could not be looked at"
[ $rc != 0 ] || rc=$seen
exit $rc
