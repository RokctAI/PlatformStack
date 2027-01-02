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
"""What the hub sells reaches it: the credit packs, their web prices and the Google Play plans go from production.env to
the hub's site config (queue item 538). Runs the deploy's own lines from build.yml and the entrypoint's own
apply_conf_env, with a made-up production.env. With RokctAI/control beside this repo it also asks the hub's own code
what is on sale."""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
CONTROL = pathlib.Path(os.environ.get("CONTROL_REPO") or ROOT.parent / "control")
PACKS, PRICES, PLANS = "play_credit_packs", "payfast_credit_pack_prices", "play_products"


def deploy_lines():
    build = (ROOT / ".github/workflows/build.yml").read_text()
    m = re.search(r"^ *SITE_CONF_KEYS=.*?^          fi$", build, re.S | re.M)
    return m.group(0)


def entrypoint_function():
    text = (ROOT / "platform/pulsar/entrypoint.sh").read_text()
    return re.search(r"^apply_conf_env\(\) \{.*?^\}$", text, re.S | re.M).group(0)


class PackLists(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = pathlib.Path(self.dir.name)
        self.site = self.root / "sites" / "hub.test"
        self.site.mkdir(parents=True)
        self.conf_file = self.site / "site_config.json"
        self.conf_file.write_text('{"db_name": "p_hub"}')

    def deploy(self, *lines):
        """One deploy with these lines in production.env. Returns (the hub's site config, what the deploy printed)."""
        env_file = self.root / "production.env"
        env_file.write_text("OTHER_SECRET=never\nPAYFAST_MERCHANT_ID=10000100\n" + "".join(x + "\n" for x in lines))
        sent = self.root / "site-conf.env"
        script = 'set -eo pipefail\nRUN() { [ "$1 $2" = "write-env site-conf.env" ] && cat >"$SENT"; }\n' + deploy_lines()
        got = subprocess.run(["bash", "-c", script], cwd=ROOT, capture_output=True, text=True,
                             env=dict(os.environ, ENV_FILE=str(env_file), SENT=str(sent)))
        self.assertEqual(got.returncode, 0, got.stderr)
        container = {}
        for line in sent.read_text().splitlines():  # as compose reads a single-quoted value: exactly as it stands
            k, v = re.fullmatch(r"([A-Z_]+)='(.*)'", line).groups()
            container[k] = v
        self.assertNotIn("PULSAR_CONF_OTHER_SECRET", container)
        start = "ROOT=%s\n%s\napply_conf_env hub.test" % (self.root, entrypoint_function())
        got2 = subprocess.run(["sh", "-ec", start.replace("python -", sys.executable + " -")], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], **container})
        self.assertEqual(got2.returncode, 0, got2.stderr)
        return json.loads(self.conf_file.read_text()), got.stdout + got.stderr

    def test_the_lists_reach_the_hub(self):
        conf, said = self.deploy("PLAY_CREDIT_PACKS='{\"credits_500\": 500, \"credits_1500\": 1500}'",
                                 "PAYFAST_CREDIT_PACK_PRICES='{\"credits_500\": \"49.00\"}'",
                                 "PLAY_PRODUCTS='{\"sticks_basic\": \"Basic (Monthly)\"}'")
        self.assertEqual(json.loads(conf[PACKS]), {"credits_500": 500, "credits_1500": 1500})
        self.assertEqual(json.loads(conf[PRICES]), {"credits_500": "49.00"})
        self.assertEqual(json.loads(conf[PLANS]), {"sticks_basic": "Basic (Monthly)"})
        self.assertEqual((conf["payfast_merchant_id"], conf["db_name"]), ("10000100", "p_hub"))
        self.assertNotIn("warning", said)
        self.assertNotIn("49.00", said)

    def test_without_quotes_and_with_windows_line_ends(self):
        conf, _ = self.deploy('PLAY_CREDIT_PACKS={"credits_500":500}\r')
        self.assertEqual(json.loads(conf[PACKS]), {"credits_500": 500})

    def test_no_list_or_an_empty_one_is_nothing(self):
        for lines in ((), ("PLAY_CREDIT_PACKS=", "PLAY_PRODUCTS=''", "PAYFAST_CREDIT_PACK_PRICES=")):
            conf, said = self.deploy(*lines)
            self.assertFalse({PACKS, PRICES, PLANS} & set(conf))
            self.assertNotIn("warning", said)

    def test_an_empty_line_takes_the_packs_off(self):
        self.deploy("PLAY_CREDIT_PACKS='{\"credits_500\": 500}'")
        conf, _ = self.deploy("PLAY_CREDIT_PACKS=")
        self.assertNotIn(PACKS, conf)

    def test_a_typing_mistake_is_left_out_and_the_hub_keeps_its_list(self):
        self.deploy("PLAY_CREDIT_PACKS='{\"credits_500\": 500}'")
        for key, wrong in (("PLAY_CREDIT_PACKS", '{"credits_500": 500'), ("PLAY_CREDIT_PACKS", '{"credits_500": "500"}'),
                           ("PLAY_CREDIT_PACKS", '{"credits_500": -5}'), ("PLAY_CREDIT_PACKS", '["credits_500"]'),
                           ("PLAY_CREDIT_PACKS", '{"a": 500, "a": 5000}'), ("PAYFAST_CREDIT_PACK_PRICES", '{"credits_500": "R49"}'),
                           ("PAYFAST_CREDIT_PACK_PRICES", '{"credits_500": "1,749.00"}'),
                           ("PAYFAST_CREDIT_PACK_PRICES", '{"credits_500": 0}'),
                           ("PLAY_PRODUCTS", '{"sticks_basic": 10}')):
            conf, said = self.deploy("%s='%s'" % (key, wrong))
            self.assertIn("::warning title=Hub site-config::%s is not a valid list" % key, said)
            self.assertNotIn(wrong, said)
            self.assertEqual(json.loads(conf[PACKS]), {"credits_500": 500})
            self.assertFalse({PRICES, PLANS} & set(conf))
            self.assertEqual(conf["payfast_merchant_id"], "10000100")

    def test_the_google_key_does_not_go_along(self):
        conf, _ = self.deploy("PLAY_STORE_SERVICE_ACCOUNT_JSON=c2VjcmV0", "PLAY_SERVICE_ACCOUNT_JSON=c2VjcmV0")
        self.assertFalse([k for k in conf if "service_account" in k])


@unittest.skipUnless((CONTROL / "fleet/pulsar/lib/play_billing.py").is_file(), "needs the control checkout beside this one")
class WhatTheHubSells(PackLists):
    """The hub's own code (control fleet play_billing, payfast_billing, hub_channel._packs) on the config a deploy made."""

    def on_sale(self, conf):
        import importlib.util
        fx = types.SimpleNamespace(conf=conf, throw=lambda m, *a: (_ for _ in ()).throw(ValueError(m)))
        pulsar = types.ModuleType("pulsar")
        pulsar.sdk_fx_v16 = fx
        saved = {k: sys.modules.get(k) for k in ("pulsar", "pulsar.sdk_fx_v16")}
        sys.modules.update({"pulsar": pulsar, "pulsar.sdk_fx_v16": fx})
        try:
            mods = []
            for name in ("play_billing", "payfast_billing"):
                spec = importlib.util.spec_from_file_location("hub_" + name, CONTROL / "fleet/pulsar/lib" / (name + ".py"))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mods.append(mod)
        finally:
            for k, v in saved.items():
                sys.modules.pop(k) if v is None else sys.modules.__setitem__(k, v)
        play, payfast = mods
        prices = payfast.credit_pack_prices()
        return [(p["product_id"], p["credits"], str(prices.get(p["product_id"]))) for p in play.credit_packs()]

    def test_the_hub_sells_what_was_typed(self):
        conf, _ = self.deploy("PLAY_CREDIT_PACKS='{\"credits_500\": 500, \"credits_1500\": 1500}'",
                              "PAYFAST_CREDIT_PACK_PRICES='{\"credits_500\": \"49.00\"}'")
        self.assertEqual(self.on_sale(conf), [("credits_1500", 1500, "None"), ("credits_500", 500, "49.00")])

    def test_the_hub_sells_nothing_without_a_list_and_does_not_fail(self):
        self.assertEqual(self.on_sale(self.deploy()[0]), [])
        self.assertEqual(self.on_sale(self.deploy("PLAY_CREDIT_PACKS=", "PAYFAST_CREDIT_PACK_PRICES=")[0]), [])


if __name__ == "__main__":
    unittest.main()
