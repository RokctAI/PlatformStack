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

"""One-off PayFast sandbox run against a temporary sandbox hub (.github/workflows/payfast-sandbox-run.yml).

Runs INSIDE the sandbox hub container (docker exec, script on stdin) so it needs no published port. Env:
  PAYFAST_SANDBOX_HUB_TOKEN   the hub's static API token (IGNITION_API_TOKEN of the sandbox hub)
Prints one JSON line per step: {"step", "status", "evidence"}; status is PASS, FAIL, NOT_POSSIBLE_IN_SANDBOX or
NOT_VERIFIED. Nothing is printed that could hold a secret. Steps that need a hosted PayFast page, a saved card, a
declined card or a refund are never faked: they report why they were not run.
"""
import json
import os
import urllib.parse
import urllib.request

HUB = "http://127.0.0.1:8000"
TOKEN = os.environ["PAYFAST_SANDBOX_HUB_TOKEN"]
PACK = "credits_500"


def call(method, path, body=None):
    headers = {"Content-Type": "application/json", "Authorization": "token " + TOKEN}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(HUB + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def report(step, status, evidence):
    print(json.dumps({"step": step, "status": status, "evidence": evidence}), flush=True)


def plan_purchase():
    # Plan purchase = a web credit-pack purchase through PayFast (the only PayFast purchase the hub code exposes to a
    # tenant: control:hub_credit_pack_checkout). CI cannot finish PayFast's hosted page, so the PayFast notice that
    # marks the order Paid is simulated with the same PUT the platform test uses (platform/tests/hub_api.py mark-paid).
    try:
        co = call("POST", "/api/method/control:hub_credit_pack_checkout",
                  {"product_id": PACK, "site": "payfast-sandbox.test"})
        order = (co.get("message") or {}).get("order") or co.get("order")
        if not order:
            return report("plan purchase", "FAIL", "checkout returned no order: " + json.dumps(co)[:300])
        name = urllib.parse.quote(order, safe="")
        call("PUT", "/api/resource/PayFast%20Credit%20Order/" + name, {"state": "Paid"})
        back = call("GET", "/api/resource/PayFast%20Credit%20Order/" + name)
        state = (back.get("data") or back.get("message") or {}).get("state")
        report("plan purchase", "PASS" if state == "Paid" else "FAIL",
               f"order={order} state_after_simulated_notice={state} (hosted PayFast page not driven by CI)")
    except Exception as e:  # evidence only, never the token
        report("plan purchase", "FAIL", type(e).__name__ + ": " + str(e)[:200])


def saved_card_topup():
    try:
        cards = call("POST", "/api/method/control:hub_credit_cards", {"site": "payfast-sandbox.test"})
        n = len((cards.get("message") or {}).get("cards", []) or cards.get("cards", []))
        if n == 0:
            report("saved-card top-up", "NOT_POSSIBLE_IN_SANDBOX",
                   "no saved card token exists: a token is created only by a hosted PayFast payment with save-card, "
                   "which CI cannot complete (no browser). Pay-with-card path is control:hub_credit_pack_pay_card.")
        else:
            report("saved-card top-up", "NOT_VERIFIED", f"{n} saved card(s) present; pay_card not exercised in this run")
    except Exception as e:
        report("saved-card top-up", "FAIL", type(e).__name__ + ": " + str(e)[:200])


def renewal():
    report("renewal", "NOT_VERIFIED",
           "no renewal method is visible from platform/ or core (credits_wallet renews on its own cycle). The hub-side "
           "renewal path lives in RokctAI/control, which this run could not read; not exercised.")


def failed_card():
    report("failed card", "NOT_VERIFIED",
           "needs PayFast sandbox's declined test card through the hosted page (no browser in CI) and the hub's "
           "failure handling, which lives in RokctAI/control; PayFast sandbox test-card details could not be read "
           "(developers.payfast.co.za/docs returned only its title).")


def refund():
    report("refund", "NOT_POSSIBLE_IN_SANDBOX",
           "no refund method found in platform/ or core; PayFast refund support in sandbox is unverified (docs "
           "unreadable). Not faked.")


if __name__ == "__main__":
    plan_purchase()
    saved_card_topup()
    renewal()
    failed_card()
    refund()
