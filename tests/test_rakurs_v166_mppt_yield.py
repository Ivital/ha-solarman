"""Strict MPPT integral: coverage, normalization, source scope and read budget."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import energy_net_analytics as m
from standalone import app as app, parallel_blueprint as parallel_routes
from standalone import energy_integral_audit as audit

T=datetime(2026,12,14)
H=timedelta(hours=1)
TRACKERS=[{"slot":1,"mppt":1,"kwp":4},{"slot":1,"mppt":2,"kwp":2},
          {"slot":2,"mppt":1,"kwp":6}]


def stream(v,hours=2):
    return [(T+timedelta(seconds=i),D(str(v))) for i in range(0,hours*3600+1,60)]


class MpptYieldTests(unittest.TestCase):
    def test_complete_and_zero_excludes_inactive(self):
        streams={(1,1):stream(2),(1,2):stream(0),(2,1):stream(3),
                 (1,0):stream(2.1),(2,0):stream(2.9),(2,2):stream(999)}
        r=m.mppt_yield_summary(streams,TRACKERS,T,T+2*H,T+2*H)
        self.assertEqual([x["id"] for x in r["trackers"]],["1-1","1-2","2-1"])
        for actual,expected in zip(r["trackers"],(4,0,6)):
            self.assertAlmostEqual(actual["estimated_kwh"],D(expected),delta=D("1e-20"))
        for actual,expected in zip(r["trackers"],(1,0,1)):
            self.assertAlmostEqual(actual["specific_kwh_kwp"],D(expected),delta=D("1e-20"))
        self.assertAlmostEqual(r["common_tracker_kwh"],D(10),delta=D("1e-20"))
        self.assertAlmostEqual(r["common_specific_kwh_kwp"],D(10)/12,delta=D("1e-20"))
        for actual,expected in zip(r["inverter_comparisons"],(D(".2"),D("-.2"))):
            self.assertAlmostEqual(actual["pv_minus_mppt_kwh"],expected,delta=D("1e-20"))
        self.assertTrue(all(x["state"]=="complete" for x in r["trackers"]))
        self.assertFalse(r["physical_energy_verified"])
        self.assertFalse(r["forecast_energy"])

    def test_partial_rejected_barrier_and_no_extrapolation(self):
        a=stream(2)
        a[15]=(a[15][0],D("NaN"))
        streams={(1,1):a,(1,2):stream(0),(2,1):stream(3),(1,0):stream(2.1)}
        r=m.mppt_yield_summary(streams,TRACKERS,T,T+3*H,T+2*H+timedelta(minutes=30))
        self.assertEqual(r["calendar_hours"],3)
        self.assertEqual(r["completed_hours"],2)
        first=r["trackers"][0]
        self.assertEqual(first["covered_hours"],1)
        self.assertAlmostEqual(first["estimated_kwh"],D(2),delta=D("1e-20"))
        self.assertEqual(first["missing_hour_starts"],[T])
        self.assertEqual(r["common_tracker_hours"],1)
        self.assertAlmostEqual(r["common_tracker_kwh"],D(5),delta=D("1e-20"))
        self.assertEqual(r["inverter_comparisons"][0]["common_hours"],1)
        self.assertEqual(r["inverter_comparisons"][1]["common_hours"],0)
        self.assertIsNone(r["inverter_comparisons"][1]["pv_minus_mppt_kwh"])
        # Zero is retained only where complete evidence exists.
        missing=m.mppt_yield_summary({},TRACKERS,T,T+H,T+H)
        self.assertEqual(missing["state"],"unavailable")
        self.assertTrue(all(x["estimated_kwh"] is None for x in missing["trackers"]))
        self.assertIsNone(missing["common_tracker_kwh"])

    def test_gaps_and_future_and_bad_inventory(self):
        r=m.mppt_yield_summary({(1,1):[(T,D(2)),(T+H,D(2))]},TRACKERS,T,T+H,T+H)
        self.assertIsNone(r["trackers"][0]["estimated_kwh"])
        future=m.mppt_yield_summary({},TRACKERS,T,T+25*H,T-H)
        self.assertEqual(future["calendar_hours"],25)
        self.assertEqual(future["completed_hours"],0)
        self.assertIsNone(future["trackers"][0]["specific_kwh_kwp"])
        for invalid in (TRACKERS+[TRACKERS[0]], [dict(TRACKERS[0],kwp=0)], [dict(TRACKERS[0],mppt=3)]):
            with self.assertRaises(ValueError):
                m.mppt_yield_summary({},invalid,T,T+H,T+H)

    def test_exact_gap_limit_and_negative_sample_barrier(self):
        full=stream(2,1)
        # Removing one minute creates an allowed exactly 120-second gap.
        allowed=full[:15]+full[16:]
        # Shift the next observation by one second: 121 seconds is invalid.
        rejected=list(allowed)
        t,v=rejected[15]
        rejected[15]=(t+timedelta(seconds=1),v)
        negative=list(full)
        negative[15]=(negative[15][0],D("-0.01"))
        for points,expected in ((allowed,True),(rejected,False),(negative,False)):
            with self.subTest(expected=expected,points=points[14:17]):
                report=m.mppt_yield_summary({(1,1):points},TRACKERS,T,T+H,T+H)
                tracker=report["trackers"][0]
                self.assertEqual(tracker["covered_hours"],int(expected))
                if expected:
                    self.assertAlmostEqual(tracker["estimated_kwh"],D(2),delta=D("1e-20"))
                else:
                    self.assertIsNone(tracker["estimated_kwh"])
                    self.assertIsNone(tracker["specific_kwh_kwp"])

    def test_loader_only_active_field_bindings(self):
        devices=[{"id":i,"slot_no":i,"kind":"inverter","member_verified":1,"transport_verified":1,
                  "serial_number":str(i),"modbus_address":i,"device_key":f"deye_inverter_{i}"} for i in (1,2)]
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        queried=[]
        def fetch():
            sql,args=cur.execute.call_args.args
            if "UTC_TIMESTAMP" in sql:return [{"utc":T+H}]
            slot,field=args
            queried.append((slot,field))
            return [{"source_serial":str(slot),"unit":"W","device_id":slot,"field_key":field}]
        cur.fetchall.side_effect=fetch
        topology={"trackers":[dict(t,strings=1) for t in TRACKERS]+[{"slot":2,"mppt":2,"strings":0,"kwp":0}]}
        with patch("standalone.pv_profile.topology_summary",return_value=topology),patch.object(audit,"query_common_points",return_value=stream(1,1)) as read:
            report=m.load_mppt_yield(lambda:db,devices,{},T,T+H)
        self.assertEqual(set(queried),{(1,"p3_0221"),(1,"p3_0222"),(2,"p3_0221"),(1,"p3_0220"),(2,"p3_0220")})
        self.assertEqual(read.call_count,5)
        self.assertTrue(all(c.kwargs=={"strict_span":True} for c in read.call_args_list))
        self.assertAlmostEqual(report["common_tracker_kwh"],D(3),delta=D("1e-20"))
        db.rollback.assert_called_once()
        db.close.assert_called_once()

    def test_route_explicit_day_and_contract(self):
        with app.app.test_request_context("/api/v1/parallel/mppt-yield?date=2026-12-14&period=day"),patch("standalone.pv_profile.load_topology",return_value=None):
            r=parallel_routes.parallel_mppt_yield().get_json()
        self.assertEqual(r["reason"],"pv_topology_missing")
        self.assertEqual(r["method"],m.MPPT_YIELD_METHOD)
        self.assertEqual(r["data_source"],"mysql")
        self.assertFalse(r["counter_energy"])
        self.assertFalse(r["forecast_energy"])


if __name__=="__main__":
    unittest.main()
