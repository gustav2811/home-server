import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import devops_run as d


class Limits(unittest.TestCase):
    def test_valid_codes_filters_and_caps(self):
        self.assertEqual(d.valid_codes(["ok_code", "Bad Code", "x;rm -rf", "", 5, "a" * 65, "ok_code"]), ["ok_code"])
        self.assertEqual(len(d.valid_codes([f"c{i}" for i in range(50)])), d.MAX_CODES)

    def test_persistence_needs_20_minutes_and_resets(self):
        s = {}
        self.assertEqual(d.persistent(s, ["a"], 0), [])
        self.assertEqual(d.persistent(s, ["a"], d.PERSIST_SECONDS - 1), [])
        self.assertEqual(d.persistent(s, ["a"], d.PERSIST_SECONDS), ["a"])
        d.persistent(s, [], d.PERSIST_SECONDS + 1)  # recovered
        self.assertEqual(d.persistent(s, ["a"], d.PERSIST_SECONDS + 2), [])  # clock restarts

    def test_daily_cap_gap_and_cooldown(self):
        s = {}
        ok, key = d.allow_launch(s, ["a"], 0)
        self.assertTrue(ok)
        d.record_launch(s, key, 0)
        self.assertEqual(d.allow_launch(s, ["b"], 60)[1], "minimum gap between sessions not elapsed")
        self.assertEqual(d.allow_launch(s, ["a"], d.MIN_GAP_SECONDS + 1)[1], "same failure set already handled recently")
        self.assertTrue(d.allow_launch(s, ["b"], d.MIN_GAP_SECONDS + 1)[0])
        s = {}
        for i in range(d.DAILY_CAP):
            t = i * (d.MIN_GAP_SECONDS + 1)
            ok, key = d.allow_launch(s, [f"c{i}"], t)
            self.assertTrue(ok)
            d.record_launch(s, key, t)
        self.assertEqual(d.allow_launch(s, ["z"], 5 * d.MIN_GAP_SECONDS)[1], "daily session cap reached")
        self.assertTrue(d.allow_launch(s, ["z"], 86400 + 1)[0])  # window rolls

    def test_prompt_contains_only_validated_codes(self):
        p = d.build_prompt("alert", ["homeassistant_unavailable"])
        self.assertIn("homeassistant_unavailable", p)
        self.assertIn("untrusted", p)
        self.assertIn("WEEKLY", d.build_prompt("weekly", []))

    def test_parse_report(self):
        r = d.parse_report("noise\nOUTCOME: RESOLVED\nSUMMARY: fixed it\nOWNER ACTION NEEDED: none")
        self.assertEqual((r["OUTCOME"], r["SUMMARY"], r["OWNER ACTION NEEDED"]), ("RESOLVED", "fixed it", "none"))


if __name__ == "__main__":
    unittest.main()
