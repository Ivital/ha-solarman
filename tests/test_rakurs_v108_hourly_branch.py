"""The hourly projection shares calendar balance values and refuses unmatched comparisons."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.counter_calendar import hourly_branch_report

class HourlyBranchTests(unittest.TestCase):
    def fixture(self,t,matched=True):
        channels={"pv":D(3),"load_energy_total":D(5),"grid_import_total":D(2),"grid_export_total":D(0),"battery_charge_total":D(0),"battery_discharge_total":D(0)}
        return {"counter_scope":"branch_gross_sum","date":t.date().isoformat(),"state":"available","summary":{"matched_intervals":int(matched)},
                "buckets":[{"start":t,"end":t+timedelta(hours=1),"local_key":"02:00+0200","label":"02:00",
                            "common":{"matched_hours":int(matched),"channels":channels if matched else None},
                            "balance":{"residual_kwh":D(0)} if matched else None,"channels":{}}]}
    def test_same_hours_and_missing(self):
        a=self.fixture(datetime(2026,12,7))
        b=self.fixture(datetime(2026,12,6))
        r=hourly_branch_report(a,b)
        self.assertEqual(r["hours"][0]["balance"],a["buckets"][0]["balance"])
        self.assertEqual(r["hours"][0]["comparison"]["load_energy_total"]["current"],D(5))
        self.assertEqual(r["hours"][0]["comparison"]["grid_export_total"]["previous"],D(0))
        self.assertEqual(r["summary"],a["summary"])
        self.assertEqual(hourly_branch_report(a,self.fixture(datetime(2026,12,6),False))["hours"][0]["comparison"],{})
        b["buckets"][0]["local_key"]="02:00+0300"
        self.assertEqual(hourly_branch_report(a,b)["hours"][0]["comparison"],{})
        self.assertEqual(hourly_branch_report({"state":"sample_limit"})["hours"],[])
