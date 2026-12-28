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
"""The coupon for one person who tries Sticks (scripts/tester_coupon.sh, own-businesses-owner.yml; Ray 2026-12-28)."""
import contextlib
import datetime
import io
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "tester_coupon.sh"
WORKFLOW = (HERE.parents[2] / ".github" / "workflows" / "own-businesses-owner.yml").read_text()
TEXT = SCRIPT.read_text()
SOURCE = TEXT[TEXT.index("<<'PY'"):]
SOURCE = SOURCE[SOURCE.index("\n") + 1:SOURCE.index("\nPY\n") + 1]
DAY, TODAY = "2027-01-18", datetime.date(2026, 12, 28)
BASE = {"code": "SECRET-CODE", "note": "A SECRET NOTE", "state": "on", "plans": ["Ultra"], "max_uses": 1, "used": 0, "card_required": False,
        "free_days": 21, "ends_on": DAY, "just_ends": True, "until_ended": False}
OURS = dict(BASE, code="OURS-CODE", until_ended=True, max_uses=0, ends_on=None, just_ends=False, plans=[])


class Coupon(unittest.TestCase):
    def setUp(self):
        self.job, self.saved, self.asked = {"__name__": "job"}, [], []
        exec(compile(SOURCE, "tester-coupon", "exec"), self.job)  # noqa: S102  our own script

    def go(self, mode, *rows, today=TODAY, save=None):
        rows = [OURS, *rows]

        def coupon_save(**v):
            self.saved.append(v)
            rows.append(dict(BASE, **{k: v[k] for k in ("plans", "max_uses", "free_days", "ends_on")}, just_ends=bool(v["just_ends"])))

        cmds = {"control:coupon_list": {"fn": lambda: {"coupons": list(rows)}}, "control:coupon_save": {"fn": save or coupon_save}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.job["main"](mode, DAY, lambda write: (self.asked.append(write), cmds), lambda reg: contextlib.nullcontext(), today)
        for secret in ("CODE", "NOTE"):
            self.assertNotIn(secret, out.getvalue())  # the log is public
        return rc, out.getvalue()

    def test_look_only_looks(self):
        rc, said = self.go("look")
        self.assertEqual((rc, said, self.saved, self.asked), (0, "coupons for others: 0\n", [], [False]))
        self.assertIn("asks for a card: yes", self.go("look", dict(BASE, card_required=True))[1])

    def test_make_makes_the_one_and_reads_it_back(self):
        rc, said = self.go("make")
        self.assertEqual(rc, 0, said)
        self.assertIn("made and read back as it should be: yes", said)
        v, = self.saved
        self.assertEqual((v["plans"], v["max_uses"], v["card_required"], v["free_days"], v["ends_on"], v["expires_on"], v["just_ends"]),
                         (["Ultra"], 1, 0, 21, DAY, DAY, 1))
        self.assertNotIn("code", v)  # the hub makes one up

    def test_never_two(self):
        for row, rc in ((BASE, 0), (dict(BASE, ends_on=None, just_ends=False), 1), (dict(BASE, card_required=True), 1),
                        (dict(BASE, state="used_up", used=1), 1), (dict(BASE, plans=["Pro"]), 1)):
            got, said = self.go("make", row)
            self.assertEqual((got, self.saved), (rc, []), said)
            self.assertIn("one stands there already", said)
        self.assertEqual(self.go("make", dict(BASE, state="off"))[0], 0)  # one that is switched off is in nobody's way
        self.assertEqual(len(self.saved), 1)

    def test_it_stops(self):
        self.assertEqual(self.go("make", today=datetime.date(2027, 1, 18)), (1, "coupons for others: 0\nthe last day is over; nothing changed\n"))

        def broken(**_v):
            raise RuntimeError("SECRET-CODE")
        self.assertEqual(self.go("make", save=broken), (1, "coupons for others: 0\nstopped (RuntimeError); it may be made, run look\n"))


class Script(unittest.TestCase):
    def run_it(self, *args, backup=0, switch="", held=False):
        with tempfile.TemporaryDirectory() as tmp:
            t = pathlib.Path(tmp)
            (t / "docker").write_text("#!/usr/bin/env bash\ncat >/dev/null\necho \"docker $*\"\n")
            (t / "docker").chmod(0o755)
            (t / "scripts").mkdir()
            (t / "scripts" / "hub_db_backup.sh").write_text("echo \"$HUB_DB_BACKUPS\" >%s/asked\nexit %d\n" % (tmp, backup))
            (t / "state").write_text(switch)
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], COUPON_ROOT=tmp, COUPON_LOCK=tmp + "/lock", COUPON_SWITCH_STATE=tmp + "/state")
            holder = subprocess.Popen(["flock", tmp + "/lock", "sh", "-c", "echo held; exec sleep 30"], stdout=subprocess.PIPE) if held else None
            if holder:
                holder.stdout.readline()
            r = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env)
            if holder:
                subprocess.run(["pkill", "-P", str(holder.pid)], check=False)
                holder.kill()
                holder.stdout.close()
                holder.wait()
            return r.returncode, r.stdout, (t / "asked").exists()

    def test_the_look_makes_no_backup_and_the_make_one_first(self):
        rc, said, asked = self.run_it("look")
        self.assertEqual((rc, asked), (0, False))
        self.assertTrue(said.endswith(" app python - look %s\n" % DAY), said)
        rc, said, asked = self.run_it("make")
        self.assertEqual((rc, asked), (0, True))
        self.assertTrue(said.startswith("backup made and read back: yes\n") and said.endswith(" app python - make %s\n" % DAY), said)

    def test_it_refuses_before_anything(self):
        for args, more in ((("remove",), {}), (("look", "x"), {}), (("make",), {"backup": 1}), (("make",), {"switch": "phase=running\n"}),
                           (("make",), {"held": True})):
            self.assertEqual(self.run_it(*args, **more)[:2], (2, ""), args)

    def test_the_workflow_offers_both(self):
        self.assertIn("coupon-look, coupon-make]", WORKFLOW)
        self.assertIn("coupon-look | coupon-make) file=tester_coupon.sh ACTION=${ACTION#coupon-} ;;", WORKFLOW)
        self.assertIn("default_transaction_read_only", SOURCE)


if __name__ == "__main__":
    unittest.main()
