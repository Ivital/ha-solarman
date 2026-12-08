"""Gross battery and night load estimates on joint verified counter hours."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.counter_calendar import battery_branch_calendar,branch_night_history

T=datetime(2026,12,7)
def r(v,state="estimated"):
    return {"state":state,"value":None if v is None else D(v),"covered_seconds":3600 if v is not None else 0}

class BatteryBranchTests(unittest.TestCase):
    def test_joint_four_streams_and_cycles(self):
        calendar=[(T,T+timedelta(hours=3),"A","A")]
        data={(slot,k):[r(slot),r(0,"exact"),r(slot)] for slot in (1,2) for k in ("battery_charge_total","battery_discharge_total")}
        data[2,"battery_discharge_total"][2]=r(None,"reset")
        x=battery_branch_calendar(calendar,data,{},D(10))
        s=x["summary"]
        self.assertEqual(s["matched_intervals"],2)
        self.assertEqual(s["exact_intervals"],1)
        self.assertEqual(s["charge_kwh"],D(3))
        self.assertEqual(s["discharge_kwh"],D(3))
        self.assertEqual(s["equivalent_full_cycles"],D(".3"))
        self.assertIsNone(x["system_equivalent_full_cycles"])
        self.assertFalse(x["physical_scope_verified"])
        self.assertEqual(x["buckets"][0]["matched_hours"],2)
        self.assertEqual(x["buckets"][0]["state"],"partial")
        self.assertEqual(x["branch_totals"][1]["charge_kwh"],D(2))
        self.assertIsNone(battery_branch_calendar(calendar,data,{"error":1})["summary"]["charge_kwh"])
    def test_night_median_of_joint_sums(self):
        hours=[(T+timedelta(days=i),T+timedelta(days=i,hours=1),"A","A") for i in range(4)]
        data={(1,"load_energy_total"):[r(1),r(9),r(1),r(100)],
              (2,"load_energy_total"):[r(9),r(1),r(1),r(None,"missing")]}
        x=branch_night_history(hours,hours[:1],data,{})[0]
        self.assertEqual(x["history_samples"],3)
        self.assertEqual(x["load_kwh"],10)
        data[2,"load_energy_total"][1]=r(None,"missing")
        self.assertIsNone(branch_night_history(hours,hours[:1],data,{})[0]["load_kwh"])
