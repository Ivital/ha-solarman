"""Offline diagnostic tests, no hardware or SQL access."""
import unittest
import sys
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone.energy_common_window import KEYS, COVERAGE_METHOD, SIGNED_LOAD_DIAGNOSTIC_METHOD, common_report
from standalone.common_power_history import build_history
from standalone.energy_net_analytics import summarize

T=datetime(2026,12,6)
def at(n): return T+timedelta(seconds=n)
def data(duration=120,step=60):
    return {k:[(at(t),D({"pv":2,"load":3,"grid":1,"battery":-1}[k[1]]))
               for t in range(0,duration+1,step)] for k in KEYS}
def signed(s,hi=120):
    return common_report(s,T,at(hi),include_hours=False,signed_load_diagnostic=True)


class SignedLoadTests(unittest.TestCase):
    def test_default_strict_and_diagnostic_separate(self):
        s=data()
        s[1,"load"]=[(at(t),D("-0.134")) for t in (0,60,120)]
        strict=common_report(s,T,at(120),include_hours=False)
        result=signed(s)
        self.assertEqual(strict["state"],"unavailable")
        self.assertEqual(strict["method"],COVERAGE_METHOD)
        self.assertEqual(result["method"],SIGNED_LOAD_DIAGNOSTIC_METHOD)
        self.assertTrue(result["diagnostic_only"])
        self.assertFalse(result["aggregation_verified"])
        self.assertFalse(result["physical_loss_verified"])
        self.assertEqual(result["covered_seconds"],120)
        self.assertAlmostEqual(result["net"]["load"]["positive_kwh"],D("2.866")/30,places=22)
        self.assertEqual(result["net"]["load"]["negative_kwh"],0)
        self.assertAlmostEqual(result["branches"]["1"]["load"]["negative_kwh"],D(".134")/30,places=22)
        with self.assertRaisesRegex(ValueError,"Diagnostic"):
            summarize(result,None)

    def test_negative_total_excludes_all_channels(self):
        s=data()
        s[1,"load"]=[(at(t),D(-4)) for t in (0,60,120)]
        r=signed(s)
        self.assertEqual(r["covered_seconds"],0)
        self.assertEqual(r["negative_net_excluded_seconds"],120)
        self.assertIsNone(r["net"])
        self.assertIsNone(r["balance_residual_kwh"])

    def test_zero_crossing_clips_every_channel(self):
        s=data()
        s[1,"load"]=[(at(0),D(-4)),(at(60),D(-3)),(at(120),D(-2))]
        r=signed(s)
        self.assertEqual(r["covered_seconds"],60)
        self.assertEqual(r["negative_net_excluded_seconds"],60)
        self.assertAlmostEqual(r["net"]["load"]["positive_kwh"],D(1)/120,places=22)
        self.assertAlmostEqual(r["net"]["pv"]["positive_kwh"],D(4)/60,places=22)

    def test_interior_crossing_across_bucket_boundary(self):
        s=data(600,60)
        s[1,"load"]=[(at(t),D(t-315)/100-D(3))
                     for t in range(0,601,60)]
        r=signed(s,600)
        h=build_history(s,T,at(600),signed_load_diagnostic=True)
        self.assertEqual(h["method"],SIGNED_LOAD_DIAGNOSTIC_METHOD)
        self.assertTrue(h["diagnostic_only"])
        self.assertAlmostEqual(r["covered_seconds"],D(285),places=15)
        self.assertAlmostEqual(r["covered_seconds"],h["covered_seconds"],places=15)
        self.assertIsNone(h["buckets"][1]["channels"]["load"]["mean_kw"])
        for ch in ("pv","load","battery","grid"):
            for direction in ("positive_kwh","negative_kwh"):
                summed=sum((b["channels"][ch][direction] or D(0) for b in h["buckets"]),D(0))
                self.assertAlmostEqual(summed,r["net"][ch][direction],places=20)

    def test_gap_and_negative_pv_remain_invalid(self):
        s=data()
        s[1,"grid"]=[]
        self.assertEqual(signed(s)["covered_seconds"],0)
        s=data()
        s[1,"pv"]=[(at(t),D(-1)) for t in (0,60,120)]
        self.assertEqual(signed(s)["covered_seconds"],0)

    def test_positive_data_unchanged(self):
        s=data()
        strict=common_report(s,T,at(120),include_hours=False)
        alternative=signed(s)
        for k in ("net","branches","covered_seconds","balance_residual_kwh"):
            self.assertEqual(strict[k],alternative[k])
        self.assertFalse(strict.get("diagnostic_only",False))
        self.assertEqual(summarize(strict,None)["method"],COVERAGE_METHOD)


if __name__=="__main__":
    unittest.main()
