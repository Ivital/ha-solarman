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

    def test_cached_segments_match_uncached_decimal_reference(self):
        from bisect import bisect_right
        from random import Random
        rng=Random(9552)

        class Reference:
            def __init__(self,points,times,nonnegative):
                self.points,self.times,self.nonnegative=points,times,nonnegative
            def pair(self,left,right):
                i=bisect_right(self.times,left)-1
                if i<0 or i+1>=len(self.times) or right>self.times[i+1]:
                    return None
                t,a=self.points[i]
                u,b=self.points[i+1]
                dt=m.seconds(u-t)
                if dt>m.MAX_POWER_GAP or not a.is_finite() or not b.is_finite():
                    return None
                if self.nonnegative and min(a,b)<0:
                    return None
                return (a+(b-a)*m.seconds(left-t)/dt,
                        a+(b-a)*m.seconds(right-t)/dt)

        data={}
        for did,ch in m.KEYS:
            t=-5
            data[did,ch]=[]
            while t<4000:
                v=D(rng.randrange(-5000 if ch in ("grid","battery") else 0,5001))/1000
                data[did,ch].append((at(t)+timedelta(microseconds=rng.randrange(1000000)),v))
                t+=rng.choice((15,30,60,60,60,60,60,121))
        for start,end in ((0,3600),(111,3999)):
            with patch.object(m,"_SegmentCursor",Reference):
                expected=m.estimate_window(data,at(start),at(end))
            actual=m.estimate_window(data,at(start),at(end))
            self.assertGreater(actual["segments"],0)
            self.assertEqual(actual,expected)

    def test_cursor_does_not_reuse_endpoint_from_previous_source_segment(self):
        p=[(at(0),D("1.123456789012345678901234567")),
           (at(60),D("-2.123456789012345678901234567")),
           (at(120),D(3)),(at(300),D(4)),(at(360),D(5))]
        c=m._SegmentCursor(p,[t for t,v in p],False)
        self.assertIsNotNone(c.pair(at(30),at(60)))
        self.assertEqual(c.pair(at(60),at(90))[0],p[1][1])
        self.assertIsNone(c.pair(at(120),at(180)))
        self.assertIsNone(c.pair(at(180),at(300)))
        self.assertEqual(c.pair(at(300),at(330)),(D(4),D("4.5")))
        self.assertIsNone(c.pair(at(360),at(361)))

if __name__=="__main__":
    unittest.main()
