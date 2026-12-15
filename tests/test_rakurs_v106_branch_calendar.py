"""Two branch counter sums, no fabricated peer or partial hour."""
import sys
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import counter_estimates as ce
from standalone.counter_calendar import calendar_report,hourly_windows,branch_sum_reading

def reading(value,state="estimated"):
    return {"state":state,"value":D(value) if value is not None else None,
            "covered_seconds":3600 if value is not None else 0}

class BranchCalendarTest(unittest.TestCase):
    def test_complete_intersection_and_legacy_parity(self):
        t=datetime(2026,12,7)
        calendar=[(t,t+timedelta(hours=3),"A","A")]
        hours=hourly_windows(calendar)
        data={(slot,key):[reading(slot),reading(slot),reading(slot)]
              for slot in (1,2) for key in ce.COUNTERS}
        data[2,"load_energy_total"][1]=reading(None,"missing")
        data[1,"pv_energy_total"][2]=reading(None,"reset")
        devices=[{"slot_no":i,"device_key":str(i)} for i in (1,2)]
        hourly=ce.profile(devices,hours,hours[-1][1],data,{},"day","2026-12-07",True)
        report=calendar_report(hourly,calendar,branch_sum=True)
        self.assertEqual(report["counter_scope"],"branch_gross_sum")
        self.assertFalse(report["aggregation_verified"])
        self.assertFalse(report["physical_scope_verified"])
        self.assertEqual(report["summary"]["matched_intervals"],1)
        self.assertEqual(report["summary"]["channels"]["load_energy_total"],D(3))
        self.assertEqual(report["summary"]["incoming_kwh"],D(9))
        self.assertEqual(report["summary"]["outgoing_kwh"],D(9))
        self.assertEqual(report["buckets"][0]["channels"]["load_energy_total"]["available_kwh"],D(6))
        self.assertIsNone(report["buckets"][0]["channels"]["load_energy_total"]["value"])
        self.assertEqual(report["shared_comparison"]["load_energy_total"]["different"],2)
        self.assertEqual(calendar_report(hourly,calendar)["summary"]["matched_intervals"],2)
        self.assertEqual(hourly["buckets"][0]["channels"]["load_energy_total"]["value"],D(1))

    def test_zero_missing_and_reset(self):
        self.assertEqual(branch_sum_reading(reading(0,"exact"),reading(0,"exact"))["value"],D(0))
        self.assertIsNone(branch_sum_reading(reading(0),reading(None,"missing"))["value"])
        self.assertEqual(branch_sum_reading(reading(1),reading(None,"reset"))["state"],"reset")
        self.assertIsNone(branch_sum_reading(reading(1),dict(reading(2),covered_seconds=3599))["value"])

    def test_branch_profile_reads_strict_12_streams_not_legacy_or_generator(self):
        from unittest.mock import patch
        from standalone import app as web
        day=datetime(2026,12,14)
        bounds=web.profile_bounds(day,"day")
        devices=[{"slot_no":i,"id":i,"device_key":str(i)} for i in (1,2)]
        data={(slot,key):[reading(slot) for _ in bounds]
              for slot in (1,2) for key in ce.COUNTERS}
        with patch.object(web,"parallel_registered_devices",return_value=devices), \
             patch.object(ce,"load_estimates",return_value=(bounds[-1][1],data,{})) as load:
            result=web.bounded_counter_profile(day,"day",compare=True,calendar=True,branch_sum=True)
            self.assertEqual(result["summary"]["matched_intervals"],24)
            self.assertTrue(load.call_args.kwargs["site_counters"])
            self.assertEqual(set(load.call_args.args[3]),set(data))
            self.assertNotIn("generator_energy_total",ce.COUNTERS)
            self.assertEqual(len(load.call_args.args[3]),12)
            legacy=web.bounded_counter_profile(day,"day",compare=True,calendar=True,branch_sum=False)
            self.assertNotIn("site_counters",load.call_args.kwargs)
            self.assertEqual(legacy["summary"]["matched_intervals"],24)
