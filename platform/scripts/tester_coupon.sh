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
# The coupon for one person who tries Sticks (own-businesses-owner.yml; Ray 2026-12-27: "They won't add card", "Until 18
# Jan", and 2026-12-28 on making it: "Thought you are doing it"). Runs as root on the Master VPS, inside the hub's
# container, with the hub's own code (control:coupon_list, control:coupon_save). The app's Coupons page shows it with its link.
#   look   changes nothing, on a read-only connection: which coupons stand there, without the one of our own businesses
#   make   makes a backup, then the one coupon: Ultra, one person, no card, just ends after LAST_DAY; and reads it back.
#          Where any other coupon is switched on, it makes none, so there are never two
# The way back: switch it off on the Coupons page. Exit: 0 fine, 1 stopped, 2 refused before anything was looked at.
# The run logs are public: counts, days and yes/no only, never a code, a note or an error's text.
set -uo pipefail

LAST_DAY=2027-01-18
mode=${1:-look}
ROOT_DIR=${COUPON_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${COUPON_LOCK:-/run/rokct-deploy.lock}
SWITCH_STATE=${COUPON_SWITCH_STATE:-/etc/rokct/one-site/state}

refuse() {
  echo "::error title=The tester's coupon::$*; nothing changed" >&2
  exit 2
}

[ $# -le 1 ] || refuse "one action at a time"
case "$mode" in look | make) ;; *) refuse "the action is look or make" ;; esac
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this works.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"
! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null || refuse "the one-site switch stopped halfway"
if [ "$mode" = make ]; then
  HUB_DB_BACKUPS=/var/backups/rokct/own-businesses bash scripts/hub_db_backup.sh >/dev/null 2>&1 || refuse "no backup could be made"
  echo "backup made and read back: yes"
fi

docker compose exec -T -u pulsar \
  -e STICKS_ENGINE_URL=http://sticks-engine:3100 -e STICKS_ENGINE_SECRET_FILE=/sticks-engine/secrets/engine_secret \
  -e STICKS_PULSAR_LISTEN=0.0.0.0:8001 app python - "$mode" "$LAST_DAY" <<'PY' 2>/dev/null
import contextlib, datetime, os, sys


def yes(value):
    return "yes" if value else "no"


def open_hub(write):
    """The hub's own store on one connection; without write that connection can't change anything."""
    from pulsar import db, http_api, tenancy
    from pulsar.ignition import pulsar_api, services
    from pulsar.tenant_guards import file_conf
    env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
    root = os.environ.get("IGNITION_ROOT", "/srv/pulsar")
    url = pulsar_api.db_url(root, env)
    if not url.startswith("postgres") or not tenancy.enabled():
        raise RuntimeError("not the one site")
    options = "-c%20statement_timeout%3D60000" + ("" if write else "%20-c%20default_transaction_read_only%3Don")
    database = db.connect(url + ("&" if "?" in url else "?") + "options=" + options)
    database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
    reg = services.attach_services(pulsar_api.make_registry(database), root, env)  # as the hub itself starts
    if os.environ.get("PULSAR_SITE_CONFIG"):  # the hub's own settings: its role
        reg.conf = file_conf(os.environ["PULSAR_SITE_CONFIG"])
    return reg, http_api.WHITELIST


@contextlib.contextmanager
def in_the_hub(reg):
    from pulsar import http_api, platform_workspaces, tenancy
    with tenancy.use(platform_workspaces.home()), http_api.as_administrator(reg):
        yield


def others(rows):
    """Every coupon but the one of our own businesses, which is the one that stays free until it is ended."""
    return [c for c in rows if not c["until_ended"]]


def show(rows):
    print("coupons for others: %d" % len(rows))
    for n, c in enumerate(rows, 1):
        print("%d: %s; Ultra only: %s; people it is for: %s, used: %d; asks for a card: %s; free days from the sign-up: %d; "
              "the same last free day for everybody: %s; it just ends, with no card emails: %s" % (
                  n, c["state"].replace("_", " "), yes(c["plans"] == ["Ultra"]), c["max_uses"] or "no limit", c["used"],
                  yes(c["card_required"]), c["free_days"], c["ends_on"] or "no", yes(c["just_ends"])))


def right(c, day):
    return (c["state"], c["plans"], c["max_uses"], c["used"], c["card_required"], c["ends_on"], c["just_ends"]) == (
        "on", ["Ultra"], 1, 0, False, day, True)


def main(mode, day, open_hub=open_hub, in_the_hub=in_the_hub, today=None):
    begun = False
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            reg, cmds = open_hub(mode == "make")
            with in_the_hub(reg):
                rows = others(cmds["control:coupon_list"]["fn"]()["coupons"])
        show(rows)
        if mode == "look":
            return 0
        on = [c for c in rows if c["state"] != "off"]
        if on:
            print("one stands there already, so none is made; nothing changed")
            return 0 if len(on) == 1 and right(on[0], day) else 1
        left = (datetime.date.fromisoformat(day) - (today or datetime.date.today())).days
        if left < 1:
            print("the last day is over; nothing changed")
            return 1
        begun = True
        with contextlib.redirect_stdout(sys.stderr), in_the_hub(reg):
            cmds["control:coupon_save"]["fn"](free_days=left, plans=["Ultra"], expires_on=day, max_uses=1, one_per_business=1,
                                              card_required=0, note="One person tries Sticks", just_ends=1, ends_on=day)
            rows = others(cmds["control:coupon_list"]["fn"]()["coupons"])
        print("after:")
        show(rows)
        good = sum(right(c, day) for c in rows) == 1 and len([c for c in rows if c["state"] != "off"]) == 1
        print("made and read back as it should be: %s" % yes(good))
        return 0 if good else 1
    except Exception as e:  # the kind of error only: its text can hold a record
        print("stopped (%s); %s" % (type(e).__name__, "it may be made, run look" if begun else "nothing changed"))
    return 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
PY
rc=$?
[ $rc = 0 ] || echo "ended with code $rc"
exit $rc
