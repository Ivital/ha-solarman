"""Independent battery net estimate, durations, coverage, and API isolation."""
import sys
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.energy_common_window import battery_net_report
from standalone.counter_calendar import battery_branch_calendar
from standalone import energy_net_analytics as net
from standalone import energy_integral_audit as audit
from standalone import app as web, battery_blueprint as battery_routes

T=datetime(2026,12,10)
def at(s):return T+timedelta(seconds=s)
def streams(a,b,stamps=(0,60)):
    return {(1,"battery"):[(at(t),D(v)) for t,v in zip(stamps,a)],
            (2,"battery"):[(at(t),D(v)) for t,v in zip(stamps,b)]}
DEVICES=[dict(id=i,slot_no=i,device_key=f"deye_inverter_{i}") for i in (1,2)]

class BatteryNetTests(unittest.TestCase):
    def test_cancel_before_integration(self):
        r=battery_net_report(streams([-3,-3],[2,2]),T,at(60),D("30.72"))
        self.assertEqual(r["coverage_pct"],100)
        self.assertAlmostEqual(r["net_charge_kwh"],D(1)/60)
        self.assertEqual(r["net_discharge_kwh"],0)
        self.assertAlmostEqual(r["gross_branch_throughput_kwh"],D(5)/60)
        self.assertAlmostEqual(r["opposing_flow_turnover_kwh"],D(4)/60)
        self.assertEqual(r["active_seconds"]["charge"],60)
        self.assertEqual(r["mean_active_charge_kw"],1)
        self.assertFalse(r["physical_efficiency_verified"])
        self.assertIsNone(r["soh_pct"])

    def test_zero_crossing_and_time_weighted_means(self):
        r=battery_net_report(streams([-2,2],[0,0]),T,at(60))
        self.assertEqual(r["active_seconds"],{"charge":D(30),"discharge":D(30),"idle":D(0)})
        self.assertAlmostEqual(r["net_charge_kwh"],D(1)/120)
        self.assertAlmostEqual(r["net_discharge_kwh"],D(1)/120)
        self.assertEqual(r["mean_active_charge_kw"],1)
        self.assertEqual(r["mean_active_discharge_kw"],1)
        self.assertEqual(r["mean_signed_kw"],0)

    def test_true_idle_and_missing_peer(self):
        s=streams([2,2],[-2,-2])
        r=battery_net_report(s,T,at(60))
        self.assertEqual(r["active_seconds"]["idle"],60)
        self.assertEqual(r["net_throughput_kwh"],0)
        self.assertIsNone(r["mean_active_discharge_kw"])
        del s[2,"battery"]
        r=battery_net_report(s,T,at(60))
        self.assertEqual(r["state"],"unavailable")
        self.assertIsNone(r["net_throughput_kwh"])
        self.assertIsNone(r["active_seconds"])

    def test_gap_and_no_extrapolation(self):
        s=streams([3,3,3,3],[1,1,1,1],(0,60,300,360))
        r=battery_net_report(s,T,at(420),D("30.72"))
        self.assertEqual(r["covered_seconds"],120)
        self.assertEqual(r["excluded_seconds"],300)
        self.assertAlmostEqual(r["net_discharge_kwh"],D(4)/30)
        self.assertAlmostEqual(r["equivalent_cycles_estimate"],r["net_throughput_kwh"]/D("61.44"))

    def test_invalid_capacity_and_duplicate_time(self):
        with self.assertRaises(ValueError):battery_net_report({},T,at(60),0)
        with self.assertRaises(ValueError):battery_net_report(streams([1,1],[2,2],(0,0)),T,at(60))

    def test_battery_only_snapshot_reads_no_unrelated_streams(self):
        db=MagicMock()
        db.cursor.return_value.__enter__.return_value.fetchall.return_value=[{"utc":at(60)}]
        selected={(1,"battery"):{"slot":1},(2,"battery"):{"slot":2},(1,"pv"):{"slot":1}}
        with patch.object(audit,"select_bindings",return_value=selected),patch.object(audit,"query_common_points",return_value=[(T,D(1)),(at(60),D(1))]) as read,patch.object(net,"audit",side_effect=AssertionError("unrelated")):
            r=net.load_day(lambda:db,DEVICES,T,at(120),None,battery_only=True)
        self.assertEqual(r["last"],at(60))
        self.assertEqual(read.call_count,2)
        self.assertTrue(all(c.kwargs["strict_span"] for c in read.call_args_list))
        db.rollback.assert_called_once()
        db.close.assert_called_once()

    def test_hourly_counter_vs_gross_vs_net(self):
        stamps=range(0,10801,60)
        power=streams([-3]*181,[2]*181,stamps)
        cal=[(at(3600*i),at(3600*i+3600),str(i),str(i)) for i in range(3)]
        reading={"state":"estimated","value":D("1.5"),"covered_seconds":3600}
        data={(slot,k):[reading]*3 for slot in (1,2) for k in ("battery_charge_total","battery_discharge_total")}
        data[2,"battery_charge_total"][1]={"state":"missing","value":None,"covered_seconds":0}
        hours=battery_branch_calendar(cal,data,{})["buckets"]
        r=net.battery_common_hours(power,hours,T,at(9000))
        self.assertEqual([h["state"] for h in r["hours"]],["matched","counter_gap","unfinished"])
        self.assertEqual((r["matched"],r["estimated"],r["excluded"]),(1,1,2))
        self.assertAlmostEqual(r["totals"]["counter_minus_gross"],D(1))
        self.assertAlmostEqual(r["totals"]["opposing_turnover"],D(4))
        self.assertAlmostEqual(r["totals"]["net_charge"],D(1))
        self.assertEqual(r["totals"]["net_discharge"],0)
        self.assertIsNone(r["hours"][1]["counter_minus_gross"])
        power[1,"battery"][25]=(at(1500),D("NaN"))
        bad=net.battery_common_hours(power,hours,T,at(9000))
        self.assertEqual(bad["hours"][0]["state"],"power_gap")
        self.assertIsNone(bad["totals"])
        with self.assertRaises(ValueError):
            net.battery_common_hours(power,hours[::-1],T,at(9000))

    def test_clock_change_and_idle_battery(self):
        for day,n in ((datetime(2026,3,29),23),(datetime(2026,10,25),25)):
            cal=web.profile_bounds(day,"day")
            opening,closing=cal[0][0],cal[-1][1]
            reading={"state":"exact","value":D(0),"covered_seconds":3600}
            data={(slot,k):[reading]*n for slot in (1,2) for k in ("battery_charge_total","battery_discharge_total")}
            hours=battery_branch_calendar(cal,data,{})["buckets"]
            power={(slot,"battery"):[(opening+timedelta(minutes=i),D(0)) for i in range(60*n+1)] for slot in (1,2)}
            r=net.battery_common_hours(power,hours,opening,closing)
            self.assertEqual(r["exact"],n)
            self.assertEqual(r["totals"]["opposing_turnover"],0)
            self.assertEqual(r["totals"]["counter_minus_gross"],0)

    def test_elapsed_battery_hours(self):
        cal=[(at(0),at(14400),"A","A")]
        reading={"state":"estimated","value":D(1),"covered_seconds":3600}
        data={(slot,k):[reading]*4 for slot in (1,2) for k in ("battery_charge_total","battery_discharge_total")}
        s=battery_branch_calendar(cal,data,{},D(30),cutoff=at(9000))["summary"]
        self.assertEqual(s["matched_intervals"],2)
        self.assertEqual(s["expected_intervals"],2)
        self.assertEqual(s["coverage_pct"],100)
        self.assertEqual(s["future_intervals"],1)
        self.assertEqual(s["ongoing_intervals"],1)

    def test_api_separate_net_mode(self):
        with patch.object(web,"parallel_registered_devices",return_value=DEVICES),patch.object(web,"hourly_counter_rows",return_value=[]),patch.object(web,"hourly_battery_sample_rows",return_value=[]),patch.object(net,"load_day",return_value={"state":"estimated","method":"battery_two_branch_net_v1"}) as load:
            with web.app.test_request_context("/api/v1/battery/analytics?date=2026-12-10&period=day&net=battery-v1"):
                r=battery_routes.battery_analytics().get_json()
        self.assertEqual(r["battery_net_estimate"]["state"],"estimated")
        self.assertNotIn("common_energy_estimate",r)
        self.assertTrue(load.call_args.kwargs["battery_only"])

if __name__=="__main__":
    unittest.main()
