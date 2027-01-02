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
# Is taking cards ready for a first client, and what came of the sign-ups that paid with PayFast (Ray 2026-12-28: "signup a
# business with reduced amount to test card"). own-businesses-owner.yml sends it along for one call, as root on the Master VPS;
# it works inside the hub's container, with the hub's own code, on a read-only connection.
#   look    is card payment on, on PayFast's real setting or its test one, does PayFast know our keys, what the Basic plan costs
#   free    how many businesses are open on a paid plan, by what stands behind it, and how many have neither a payment nor a coupon
#   after   the sign-ups of the last 45 days that went to PayFast: what the hub and PayFast have of each
#   limits  would each of his own businesses have a limit on its AI credits once the plans' limits count (Ray 2027-01-02: "Switch
#           them on"), do they count now, and how many other businesses would have one
# It asks PayFast only for its lists. It types no card, signs nobody up, pays nothing and changes nothing. The logs are public:
# amounts, days, yes/no and counts only, never a key, a business or a person.
set -uo pipefail

mode=${1:-look}
stop() {
  echo "$*; nothing changed" >&2
  exit 2
}

[ $# -le 1 ] || stop "one action at a time"
case "$mode" in look | after | free | limits) ;; *) stop "the action is look, after, free or limits" ;; esac
cd "${CARD_TEST_ROOT:-/home/frappe/PlatformStack/platform}" 2>/dev/null || stop "the platform folder is not there"
# The lock of the updates: never beside one, and none starts while this works.
exec 8>"${CARD_TEST_LOCK:-/run/rokct-deploy.lock}" || stop "cannot open the lock of the updates"
flock -n 8 || stop "an update is running on the server"

docker compose exec -T -u pulsar app python - "$mode" <<'PY' 2>/dev/null
import contextlib, importlib, json, os, sys
from datetime import timedelta

PLAN, DAYS = "Basic", 45
OWN = ("supacharge", "cortex", "polaris")
REASONS = ("Account deleted by its owner", "Cancelled by PayFast", "grace period over", "tracking started", "read-only until it is paid")


def yes(value):
    return "yes" if value else "no"


def open_hub():
    """(the hub's registry, its own parts by name)."""
    from pulsar import db, http_api, tenancy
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
    reg = services.attach_services(pulsar_api.make_registry(database), root, env)
    if os.environ.get("PULSAR_SITE_CONFIG"):
        reg.conf = file_conf(os.environ["PULSAR_SITE_CONFIG"])
    http_api.WHITELIST["control:coupon_list"]  # the hub's calls are loaded, and its fleet code with them
    return reg, part


def part(name):
    """A part of the hub's fleet code, which loading the hub's calls has put there under this name."""
    return importlib.import_module("pulsar_fleet_lib." + name)


def look(fx, lib):
    pf = lib("payfast_billing")
    print("card payments are on: %s" % yes(pf.enabled()))
    print("PayFast's setting: %s" % ("its TEST one" if fx.cint(pf._setting("payfast_sandbox")) else "the real one"))
    print("amounts go to PayFast in: %s" % (str(pf._setting("payfast_currency") or "").strip().upper() or "ZAR"))
    print("PayFast is told where to send its notices: %s, and where the buyer comes back: %s" % (
        yes(pf.notify_url()), yes(pf._setting("payfast_return_url"))))
    today = fx.getdate()
    try:
        came = pf.history(today - timedelta(days=DAYS), today + timedelta(days=1))
        print("PayFast knows our keys and gives its list: yes, %d lines in 45 days" % len(came))
    except Exception as e:
        print("PayFast knows our keys and gives its list: no (%s)" % (str(e)[-8:] if "answered HTTP" in str(e) else type(e).__name__))
    row = fx.get_doc("Subscription Plan", PLAN + " (Monthly)").as_dict()
    print("%s costs R%s a month, after %s free days" % (PLAN, pf.plan_price(row), row.get("trial_period_days")))


def after(fx, lib):
    pf, today, found = lib("payfast_billing"), fx.getdate(), 0
    for r in fx.get_all(pf.DOCTYPE, fields=["name", "held_at"], order_by="creation", limit_page_length=0):
        if not r.get("held_at") or (today - fx.getdate(r["held_at"])).days > DAYS:
            continue
        found += 1
        row = fx.get_doc(pf.DOCTYPE, r["name"])
        print("sign-up %d: %s, first R%s, then R%s; PayFast's notice came: %s; its business is made: %s; tries %s" % (
            found, row.get("state"), row.get("first_amount"), row.get("recurring_amount"), yes(row.get("claimed_at")),
            yes(row.get("made_at")), row.get("tries") or 0))
        sub = fx.db.get_value("Company Subscription", row.get("subscription"), [
            "status", "plan", "trial_ends_on", "next_billing_date", "email_verified_on", "lifecycle_state"], as_dict=True) if row.get("subscription") else None
        if sub:
            print("  its plan: %s, %s, next payment %s, free days: %s, its email is checked: %s, stage %s" % (
                sub.get("plan"), sub.get("status"), str(sub.get("next_billing_date") or "none")[:10],
                yes(sub.get("trial_ends_on")), yes(sub.get("email_verified_on")), sub.get("lifecycle_state") or "Active"))
        for p in fx.get_all("Plan Payment", filters={"signup": r["name"]}, fields=["kind", "amount", "currency", "paid_on", "test", "subscription"], limit_page_length=0):
            print("  written down: %s of %s %s on %s, as a test payment: %s, with its plan: %s" % (
                p.get("kind"), p.get("currency"), p.get("amount"), str(p.get("paid_on"))[:10], yes(fx.cint(p.get("test"))), yes(p.get("subscription"))))
        if row.get("claimed_at") or row.get("payfast_token"):
            try:
                lines = [t for t in pf.history(today - timedelta(days=DAYS), today + timedelta(days=1)) if t.get("M Payment ID") == r["name"]]
                print("  PayFast's own list: %s" % (", ".join("%s %s, fee %s" % (t.get("Type"), t.get("Gross"), t.get("Fee")) for t in lines) or "nothing of it yet"))
            except Exception as e:
                print("  PayFast's own list could not be read (%s)" % type(e).__name__)
            status, day = pf._standing(row.get("payfast_token")) if row.get("payfast_token") else (None, None)
            print("  the monthly payment at PayFast: %s, next on %s" % (status or "not known", day or "no day"))
    print("sign-ups that went to PayFast in %d days: %d" % (DAYS, found))


def free(fx, lib):
    """Until control #453 a sign-up for a paid plan opened with no card while PayFast wasn't set up."""
    coupons, own = lib("coupons"), lib("own_businesses").OWN_COUPON
    card = {r.get("subscription") for r in fx.get_all(lib("payfast_billing").DOCTYPE, fields=["subscription", "payfast_token"], limit_page_length=0) if r.get("payfast_token")}
    play = {r.get("subscription") for r in fx.get_all(lib("play_billing").DOCTYPE, fields=["subscription"], limit_page_length=0)}
    costs = {p["name"]: float(p.get("cost") or 0) > 0 for p in fx.get_all("Subscription Plan", fields=["name", "cost"], limit_page_length=0)}
    found = dict.fromkeys(("the platform's own coupon", "another free coupon", "a card at PayFast", "Google Play", "NOTHING"), 0)
    days = []
    for s in fx.get_all("Company Subscription", fields=["name", "plan", "status", "applied_voucher", "subscription_start_date"], limit_page_length=0):
        if s.get("status") not in (*coupons.LIVE_STATUSES, "Grace Period") or not costs.get(s.get("plan"), True):
            continue
        code = s.get("applied_voucher")
        behind = ("the platform's own coupon" if code == own else "a card at PayFast" if s["name"] in card else "Google Play" if s["name"] in play
                  else "another free coupon" if code and coupons.is_free_access(coupons.find(code)) else "NOTHING")
        found[behind] += 1
        if behind == "NOTHING":
            days.append(str(s.get("subscription_start_date"))[:10])
    print("businesses open on a paid plan: %d" % sum(found.values()))
    for what, n in found.items():
        print("  with %s behind it: %d" % (what, n))
    if days:
        print("  those with nothing behind them began on: %s" % ", ".join(sorted(days)[:20]))


def who(account):
    """What kind of account it is, never which."""
    from pulsar import http_api, sdk_fx_v16 as fx
    row = fx._reg().store.get(http_api.USER_DOCTYPE, account) if account else None
    return "a Stick" if row and http_api.is_stick_account(row) else "the system" if account in (None, "", "Administrator", "Guest") else "a person"


def stands(fx, settings, sub):
    """Since when, by which part of the hub, and what follows by itself, for a plan that isn't open. Days and the hub's own fixed words only."""
    moves = [e for e in fx.get_all("Lifecycle Event", filters={"subscription": sub["name"]}, fields=["at", "from_state", "to_state", "reason", "actor"],
                                   limit_page_length=0)]
    for e in sorted(moves, key=lambda e: str(e.get("at") or ""))[-6:]:
        known = str(e.get("reason") or "")
        print("    %s: %s to %s, by %s%s" % (str(e.get("at"))[:16], e.get("from_state") or "-", e.get("to_state") or "-",
              "the clock" if e.get("actor") in ("scheduler", "system") else "a person" if "@" in str(e.get("actor")) else e.get("actor") or "nobody named",
              ", " + known if known in REASONS or known.startswith("subscription ") else ""))
    for v in sorted(fx.get_all("Version", filters={"ref_doctype": "Company Subscription", "docname": sub["name"]}, fields=["creation", "owner", "data"],
                               limit_page_length=0), key=lambda v: str(v.get("creation") or ""))[-8:]:
        told = json.loads(v.get("data") or "{}").get("changed") or []
        print("    %s, changed by %s: %s" % (str(v.get("creation"))[:16], who(v.get("owner")), ", ".join(
            "status %s to %s" % (c[1], c[2]) if c[0] == "status" else str(c[0]) for c in told if isinstance(c, (list, tuple)) and len(c) > 2) or "nothing named"))
    print("    last written by: %s, its email is confirmed: %s, began on %s" % (
        who(sub.get("modified_by")), yes(sub.get("email_verified_on")), str(sub.get("subscription_start_date") or "no day")[:10]))
    print("    stage: %s since %s, next step on %s, made on %s, changed last on %s, read only now: %s" % (
        sub.get("lifecycle_state") or "none", *(str(sub.get(k) or "no day")[:10] for k in ("state_entered_at", "next_transition_at", "creation", "modified")),
        yes(settings.site_state(sub)[0])))


def limits(fx, lib, store):
    """Read with the hub's own rule for a month's credits, as if the limits counted."""
    from pulsar import business_plan, tenancy, tenant_hosts
    settings, coupons = lib("settings"), lib("coupons")
    hub = store.get("Hub Settings", "Hub Settings") or {}
    print("the plans' limits count now: %s" % yes(hub.get("settings_apply_mode") == "enforce"))
    with tenancy.use(tenancy.PLATFORM):
        names = {r["name"]: str(r.get("company") or "") for r in store.rows_of(tenant_hosts.BUSINESS_DOCTYPE) if not r.get("disabled")}
    print("the hub counts days for late plans: %s, knows the field for it: %s, steps written down in all: %d" % (
        yes(fx.conf.get("app_role") == "control"), yes(fx.db.has_column("Company Subscription", "lifecycle_state")),
        len(fx.get_all("Lifecycle Event", fields=["name"], limit_page_length=0))))
    others = limited = 0
    for key in sorted(k for k in names if business_plan.covers(k)):
        found = business_plan._reader(store, key)
        sub, plan = found or (None, None)
        most = settings.credits_a_month(store, sub, plan, hub) if sub and plan else None
        own = key if key in OWN else "helios" if names[key].strip().lower().startswith("helios") else None
        if not own:
            others, limited = others + 1, limited + (most is not None)
            continue
        code = sub and sub.get("applied_voucher")
        coupon = coupons.find(code) if code else None
        print("%s: its plan is found: %s, %s, free until he ends it: %s, its last free day: %s, would have a limit: %s" % (
            own, yes(sub), (sub or {}).get("status") or "no status", yes(coupon and coupons.is_until_ended(coupon)),
            str((sub or {}).get("trial_ends_on") or "none")[:10], yes(most is not None)))
        if sub:
            stands(fx, settings, sub)
    print("other businesses: %d, with a limit: %d" % (others, limited))


def main(mode, open_hub=open_hub):
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            from pulsar import http_api, platform_workspaces, tenancy
            from pulsar import sdk_fx_v16 as fx
            reg, lib = open_hub()
        with tenancy.use(platform_workspaces.home()), http_api.as_administrator(reg):
            if mode == "limits":
                limits(fx, lib, reg.store)
            else:
                {"look": look, "after": after, "free": free}[mode](fx, lib)
        return 0
    except Exception as e:  # the kind of error only: its text can hold a record
        print("stopped (%s)" % type(e).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
PY
rc=$?
[ $rc = 0 ] || echo "ended with code $rc"
exit $rc
