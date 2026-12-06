"""Common time coverage and signed net energy must precede direction splitting."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import energy_common_window as m

T=datetime(2026,12,6)
def at(s):
    return T+timedelta(seconds=s)

def stream(v,times=(0,60,120)):
    return [(at(t),D(v)) for t in times]

def fixture():
    return {(did,ch):stream(v) for did,ch,v in (
        (1,"pv",6),(2,"pv",3),(1,"load",2),(2,"load",4),
        (1,"battery",-3),(2,"battery",2),(1,"grid",1),(2,"grid",-1)
    )}

class CommonEnergyTests(unittest.TestCase):
    def test_opposite_flows_cancel_before_integration(self):
        r=m.estimate_window(fixture(),at(0),at(120))
        self.assertEqual(r["coverage_pct"],100)
        self.assertAlmostEqual(r["net"]["battery"]["negative_kwh"],D(1)/30)
        self.assertEqual(r["net"]["battery"]["positive_kwh"],0)
        self.assertAlmostEqual(r["directional_cancellation"]["battery"]["cancelled_negative_kwh"],D(2)/30)
        self.assertAlmostEqual(r["directional_cancellation"]["battery"]["cancelled_positive_kwh"],D(2)/30)
        self.assertEqual(r["net"]["grid"]["positive_kwh"],0)
        self.assertEqual(r["net"]["grid"]["negative_kwh"],0)
        self.assertAlmostEqual(r["balance_residual_kwh"],D(2)/30)
        self.assertFalse(r["aggregation_verified"])
        self.assertFalse(r["physical_loss_verified"])

    def test_net_zero_crossing_after_branch_addition(self):
        s=fixture()
        s[1,"battery"]=[(at(0),D(-3)),(at(120),D(3))]
        s[2,"battery"]=stream(1)
        r=m.estimate_window(s,at(0),at(120))
        self.assertAlmostEqual(r["net"]["battery"]["positive_kwh"],D(2)/45)
        self.assertAlmostEqual(r["net"]["battery"]["negative_kwh"],D(1)/90)

    def test_gap_excludes_same_time_for_all_channels(self):
        s={k:stream(1,(0,60,181,241)) for k in m.KEYS}
        s[1,"pv"]=stream(1,(0,60,120,181,241))
        r=m.estimate_window(s,at(0),at(241))
        self.assertEqual(r["covered_seconds"],120)
        self.assertEqual(r["excluded_seconds"],121)
        for ch in m.CHANNELS:
            self.assertAlmostEqual(r["net"][ch]["positive_kwh"],D(2)/30)

    def test_no_extrapolation_and_missing_stream(self):
        s=fixture()
        s[1,"load"]=stream(2,(30,90))
        r=m.estimate_window(s,at(0),at(120))
        self.assertEqual(r["covered_seconds"],60)
        del s[2,"grid"]
        r=m.estimate_window(s,at(0),at(120))
        self.assertEqual(r["state"],"unavailable")
        self.assertIsNone(r["net"])
        self.assertIsNone(r["balance_residual_kwh"])

    def test_invalid_values_exclude_common_segment(self):
        s=fixture()
        s[2,"pv"]=stream(-1)
        self.assertEqual(m.estimate_window(s,at(0),at(120))["state"],"unavailable")
        s=fixture()
        s[2,"pv"]=stream("NaN")
        self.assertEqual(m.estimate_window(s,at(0),at(120))["state"],"unavailable")
        s=fixture()
        s[1,"pv"]=[(at(0),D(1)),(at(0),D(2))]
        with self.assertRaises(ValueError):
            m.estimate_window(s,at(0),at(120))

    def test_hourly_and_total_match(self):
        s={k:stream(1,tuple(range(0,7201,60))) for k in m.KEYS}
        r=m.common_report(s,at(0),at(7200))
        self.assertEqual(len(r["hours"]),2)
        self.assertEqual(r["covered_seconds"],7200)
        self.assertAlmostEqual(r["net"]["load"]["positive_kwh"],D(4))
        self.assertAlmostEqual(sum(h["net"]["load"]["positive_kwh"] for h in r["hours"]),D(4))
        self.assertFalse(r["physical_efficiency_verified"])

    def test_compact_report_matches_full_report_exactly(self):
        s={k:stream(1,tuple(range(0,7201,60))) for k in m.KEYS}
        s[1,"battery"]=[(t,-v) for t,v in s[1,"battery"]]
        full=m.common_report(s,at(0),at(7200))
        with patch.object(m,"estimate_window",wraps=m.estimate_window) as estimate:
            compact=m.common_report(s,at(0),at(7200),include_hours=False)
            self.assertEqual(estimate.call_count,1)
        self.assertEqual(compact,{k:v for k,v in full.items() if k!="hours"})

if __name__=="__main__":
    unittest.main()
