"""V67 conservative energy allocation: exact arithmetic and honest absence."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as m

def row(pv1=4,pv2=2,grid=3,discharge=1,load=5,export=2,charge=3):
    lo=datetime(2026,11,28); hi=lo+timedelta(hours=1)
    values=[pv1,pv2,load,grid,export,charge,discharge]
    channels={k:{"status":"full","first_at":lo,"last_at":hi,"value":D(v)} for k,v in zip(m.BALANCE_CHANNELS,values)}
    return {"start":lo,"end":hi,"label":"00:00","local_key":"00:00+0200",
            "channels":channels,"secondary_shared":{k:dict(channels[k]) for k in m.ENERGY_COUNTERS[1:]}}

def report(*buckets):
    return m.balance_report({"period":"day","date":"2026-11-28","sources":{},"buckets":buckets})["allocation_bounds"]

class AllocationTests(unittest.TestCase):
    def test_feasible_bounds(self):
        r=report(row())
        self.assertEqual(r["accepted_intervals"],1)
        self.assertEqual(r["coverage_pct"],100)
        self.assertFalse(r["physical_attribution_verified"])
        expected={"pv_to_load":(1,5),"pv_retained":(4,6),"nongrid_to_load":(2,5),"grid_to_load":(0,3)}
        for k,(lo,hi) in expected.items():
            self.assertEqual(r["metrics"][k]["lower_kwh"],D(lo))
            self.assertEqual(r["metrics"][k]["upper_kwh"],D(hi))
        self.assertEqual(r["metrics"]["nongrid_to_load"]["lower_pct"],D(40))
    def test_independent_shared_difference_excluded(self):
        b=row(); b["secondary_shared"]["load_energy_total"]["value"]=D(6)
        r=report(b)
        self.assertEqual(r["excluded"]["shared_not_aligned"],1)
        self.assertIsNone(r["metrics"]["pv_retained"]["lower_kwh"])
    def test_missing_reset_residual_and_zero(self):
        b=row();b["channels"]["pv1"]["status"]="reset"
        r=report(b,row(load=6),row(0,0,0,0,0,0,0))
        self.assertEqual(r["excluded"]["missing_or_unaligned"],1)
        self.assertEqual(r["excluded"]["nonzero_residual"],1)
        self.assertEqual(r["accepted_intervals"],1)
        self.assertEqual(r["metrics"]["pv_retained"]["lower_kwh"],D(0))
        self.assertIsNone(r["metrics"]["pv_retained"]["lower_pct"])
    def test_no_cross_window_attribution(self):
        first=row(5,0,0,0,0,5,0)
        second=row(0,0,5,0,5,0,0)
        lo=second["start"]+timedelta(hours=1);hi=lo+timedelta(hours=1)
        second.update(start=lo,end=hi,local_key="01:00+0200")
        for channel in list(second["channels"].values())+list(second["secondary_shared"].values()):
            channel.update(first_at=lo,last_at=hi)
        r=report(first,second)
        self.assertEqual(r["metrics"]["pv_to_load"]["upper_kwh"],D(0))
        self.assertEqual(r["metrics"]["grid_to_load"]["lower_kwh"],D(5))
    def test_battery_ratio_can_exceed_100_not_efficiency(self):
        lo=datetime(2026,11,28);hi=lo+timedelta(hours=1)
        def counter(v):
            return dict(unit="kWh",n=2,valid_n=2,opening=D(0),closing=D(v),decreases=0,first_at=lo,last_at=hi,max_gap_us=3600000000)
        values={(0,"battery_charge_total"):counter(2),(0,"battery_discharge_total"):counter(3)}
        r=m.battery_analytics_report([(lo,hi,"00","00")],values,{},D(10))
        self.assertEqual(r["summary"]["discharge_to_charge_pct"],D(150))
        self.assertFalse(r["physical_efficiency_verified"])
        self.assertEqual(r["summary"]["equivalent_full_cycles"],D(".25"))
        values[(0,"battery_charge_total")]=counter(0)
        self.assertIsNone(m.battery_analytics_report([(lo,hi,"00","00")],values,{})["summary"]["discharge_to_charge_pct"])

    def test_partial_window_coverage(self):
        b=row()
        last=b["start"]+timedelta(minutes=30)
        for channel in list(b["channels"].values())+list(b["secondary_shared"].values()):
            channel.update(last_at=last,status="partial")
        r=report(b)
        self.assertEqual(r["coverage_pct"],50)
        self.assertEqual(r["accepted_seconds"],1800)
    def test_pv_normalized_archive_and_zero_reference(self):
        from datetime import timezone
        lo=datetime(2026,11,28); hi=lo+timedelta(hours=1)
        stamp=int(lo.replace(tzinfo=timezone.utc).timestamp())
        def counter(value):
            return dict(unit="kWh",n=2,valid_n=2,opening=D(0),closing=D(value),decreases=0,first_at=lo,last_at=hi,max_gap_us=3600000000)
        devices=[{"slot_no":1,"id":1},{"slot_no":2,"id":2}]
        counters={(1,0):counter(8),(2,0):counter(0)}
        potential={stamp:{1:{"poa_wh_m2":600,"specific_kwh_kwp":0.5,"scenario_kwh":5},
                          2:{"poa_wh_m2":0,"specific_kwh_kwp":0,"scenario_kwh":0}}}
        params={"arrays":[{"slot":1,"kwp":10},{"slot":2,"kwp":None}],"thermal":False}
        buckets=[(lo,hi,"00","00")]
        r=m.pv_resource_comparison(buckets,devices,counters,potential,params)
        first,second=[a["common"] for a in r["arrays"]]
        self.assertEqual(first["archive_specific_kwh_kwp"],0.8)
        self.assertEqual(first["scenario_deviation_pct"],60)
        self.assertIsNone(second["archive_specific_kwh_kwp"])
        self.assertIsNone(second["scenario_deviation_pct"])
        params["arrays"][1]["kwp"]=10
        r=m.pv_resource_comparison(buckets,devices,counters,potential,params)
        self.assertEqual(r["arrays"][1]["common"]["archive_specific_kwh_kwp"],0)
        self.assertIsNone(r["arrays"][1]["common"]["scenario_deviation_pct"])
        self.assertFalse(r["physical_efficiency_verified"])

class V68AccuracyTests(unittest.TestCase):
    def test_forecast_archive_alignment_and_error(self):
        from datetime import timezone
        lo=datetime(2026,11,28);hi=lo+timedelta(hours=1)
        start=int(lo.replace(tzinfo=timezone.utc).timestamp())
        buckets=[(lo,hi,"00","00"),(hi,hi+timedelta(hours=1),"01","01")]
        devices=[{"slot_no":1,"id":1},{"slot_no":2,"id":2}]
        def counter(v):
            return dict(unit="kWh",n=2,valid_n=2,opening=D(0),closing=D(v),decreases=0,first_at=lo,last_at=hi,max_gap_us=3600000000)
        readings={(1,0):counter(4),(2,0):counter(0)}
        predictions={(1,start):{"issued_at":start-14400,"forecast_kwh":6},(2,start):{"issued_at":start-14400,"forecast_kwh":0},(1,start+3600):{"issued_at":start-14400,"forecast_kwh":10}}
        r=m.pv_forecast_accuracy_report(buckets,devices,readings,predictions,start+3600)
        a,b=r["arrays"]
        self.assertEqual(a["completed_hours"],1)
        self.assertEqual(a["matched_hours"],1)
        self.assertEqual(a["mae_kwh"],2)
        self.assertEqual(a["rmse_kwh"],2)
        self.assertEqual(a["bias_kwh"],2)
        self.assertEqual(a["wape_pct"],50)
        self.assertEqual(b["mae_kwh"],0)
        self.assertIsNone(b["wape_pct"])
        readings[(1,0)]["last_at"]=lo+timedelta(minutes=30)
        a=m.pv_forecast_accuracy_report(buckets,devices,readings,predictions,start+3600)["arrays"][0]
        self.assertEqual(a["matched_hours"],0)
        self.assertIsNone(a["mae_kwh"])
    def test_battery_voltage_current_statistics(self):
        lo=datetime(2026,11,28);hi=lo+timedelta(hours=1)
        stats={(0,"battery_voltage"):{"n":3,"valid_n":2,"total":D(102),"minimum":D(50),"maximum":D(52)},
               (0,"battery_current"):{"n":2,"valid_n":2,"total":D(-4),"minimum":D(-6),"maximum":D(2)}}
        r=m.battery_analytics_report([(lo,hi,"00","00")],{},stats)
        self.assertEqual(r["summary"]["statistics"]["battery_voltage"]["mean"],51)
        self.assertEqual(r["summary"]["statistics"]["battery_voltage"]["invalid_samples"],1)
        self.assertEqual(r["buckets"][0]["statistics"]["battery_current"]["mean"],-2)
        self.assertIsNone(r["summary"]["charge_kwh"])

if __name__=="__main__":
    unittest.main()
