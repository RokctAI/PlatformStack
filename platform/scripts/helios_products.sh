#!/usr/bin/env bash
# Puts South River's products into Helios Foundry, the platform owner's own business, so that he can record his water sales
# there (helios-products.yml; Ray 2027-01-01, asked which products Helios starts with: "South river products in southriver web").
# Runs as root on the Master VPS, inside the hub's container, with the hub's own code: each product goes in the way the page
# "Products" in the app and on the website puts it in (pay erp by_hand.save_record), and he changes or removes it there.
# The list comes over stdin: water/south_river_products.json of the private commerce repo, [{"title", "price", "note"}].
#   look   changes nothing, on a read-only connection: which of them Helios has, and which would be new
#   add    the same look first; then adds those that are new, and looks again. Safe to repeat: never a second one
# A product that is there already stays as it is, its price too. One business only: the one Helios among his own, with him as
# an owner.
# Exit: 0 fine, 1 stopped (the last line says why), 2 refused before anything was looked at.
# The run logs are public: the products' names (they stand on the website), yes/no and counts only, never a price, an account
# or an error's text.
set -uo pipefail

mode=${1:-look}
ROOT_DIR=${HELIOS_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${HELIOS_LOCK:-/run/rokct-deploy.lock}
SWITCH_STATE=${HELIOS_SWITCH_STATE:-/etc/rokct/one-site/state}

refuse() {
  echo "::error title=Products of Helios::$*; nothing changed" >&2
  exit 2
}

[ $# -le 1 ] || refuse "one action at a time"
case "$mode" in look | add) ;; *) refuse "the action is look or add" ;; esac
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this works.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"
! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null || refuse "the one-site switch stopped halfway"

code=$(
  cat <<'PY'
import contextlib, json, os, sys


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


def products_of(source):
    """[{title, price, note}], each with a price above nothing: a product nobody can sell doesn't go in."""
    try:
        rows = [{"title": str(r["title"]).strip(), "price": float(r["price"]), "note": str(r.get("note") or "").strip()} for r in json.loads(source)]
    except (ValueError, TypeError, KeyError, AttributeError):
        raise Halt("the list did not come as expected")
    if not rows or len({r["title"].lower() for r in rows}) != len(rows) or not all(r["title"] and 0 < r["price"] < 1e6 for r in rows):
        raise Halt("the list did not come as expected")
    return rows


def helios(reg):
    """The key of the one business called Helios among the platform owner's own, with him as an owner. Else it stops."""
    from pulsar import platform_workspaces as pw, stick_access, tenancy, tenant_hosts
    from pulsar.http_api import USER_DOCTYPE
    admin = pw.own_admin()
    if not admin or not pw.is_admin(reg.store, admin):
        raise Halt("the platform's own administrator was not found")
    admin = str(admin).strip().lower()
    with tenancy.use(tenancy.PLATFORM):
        keys = [r["name"] for r in reg.store.rows_of(tenant_hosts.BUSINESS_DOCTYPE)
                if not r.get("disabled") and str(r.get("company") or "").strip().lower().startswith("helios")]
    if len(keys) != 1 or keys[0] not in pw.businesses_of(reg.store, admin):
        raise Halt("one Helios among his own businesses was expected")
    with tenancy.use(keys[0]):
        rows = [r for r in reg.store.own_rows_of(USER_DOCTYPE) if str(r["name"]).strip().lower() == admin and r.get("enabled", 1)]
    if len(rows) != 1 or stick_access.OWNER_ROLE not in (rows[0].get("roles") or ()):
        raise Halt("he is not an owner of Helios")
    return keys[0]


@contextlib.contextmanager
def inside(reg, key):
    """In Helios as the server itself, with nothing the hub's code prints in the log."""
    from pulsar import http_api, tenancy
    with contextlib.redirect_stdout(sys.stderr), tenancy.use(key), http_api.as_administrator(reg):
        yield


def every_item(reg):
    return {r["name"]: dict(r) for r in reg.store.own_rows_of("Item")}


def asked_for(items, products):
    """(those there already, those that would be new), by their name; one he removed from his list counts as there."""
    have = {str(n).strip().lower() for name, r in items.items() for n in (name, r.get("item_name"))}
    return [p for p in products if p["title"].lower() in have], [p for p in products if p["title"].lower() not in have]


def said(what, products):
    print("%d %s%s" % (len(products), what, ": " + ", ".join(p["title"] for p in products) if products else ""))


def main(mode, stream=sys.stdin, open_hub=open_hub):
    begun = False
    try:
        products = products_of(stream.read())
        with contextlib.redirect_stdout(sys.stderr):
            reg = open_hub(False)  # the first look can't write, whatever comes after it
            key = helios(reg)
        with inside(reg, key):
            before = every_item(reg)
        there, new = asked_for(before, products)
        print("products in Helios now: %d" % len(before))
        said("there already, left as they are", there)
        said("would be new", new)
        if mode == "look" or not new:
            print("nothing changed, this only looked" if mode == "look" else "already so, nothing changed")
            return 0
        with contextlib.redirect_stdout(sys.stderr):
            reg = open_hub(True)
        begun = True
        with inside(reg, key):
            from pulsar_erp import by_hand
            for p in new:
                if by_hand.save_record("products", p).get("problem"):
                    raise Halt("Helios' books did not take one")
            after = every_item(reg)
            page = {r["title"]: r["amount"] for r in by_hand.list_records("products", limit=100)["rows"]}
        right = all(page.get(p["title"]) == p["price"] for p in new)
        same = {n: r for n, r in after.items() if n in before} == before and len(after) == len(before) + len(new)
        print("done: %d added; each on his list with its price: %s; what was there is as before: %s" % (
            len(new), "yes" if right else "no", "yes" if same else "no"))
        return 0 if right and same else 1
    except Halt as e:
        print("stopped: %s; %s" % (e, "some may be in, run look" if begun else "nothing changed"))
    except Exception as e:  # the kind of error only: its text can hold a record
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
