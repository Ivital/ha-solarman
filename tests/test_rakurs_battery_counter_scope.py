"""Keep physical battery aggregation separate from independent device reports."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as web, battery_blueprint as battery_routes

T=datetime(2026,12,6,10)


def report(slot,charge,discharge,offset=0,duration=3600,matched=True):
    first=T+timedelta(seconds=offset)
    last=first+timedelta(seconds=duration)
    return {"source":f"deye_inverter_{slot}","source_slot":slot,
            "summary":{"charge_kwh":Decimal(charge) if matched else None,
                       "discharge_kwh":Decimal(discharge) if matched else None,
                       "throughput_kwh":Decimal(charge)+Decimal(discharge) if matched else None,
                       "matched_intervals":int(matched),"matched_seconds":duration if matched else 0,
                       "coverage_pct":100 if matched else 0},
            "buckets":[{"local_key":"10:00+0000","energy":
                       {"first_at":first,"last_at":last} if matched else None}]}


class BatteryCounterScopeTests(unittest.TestCase):
    def test_independent_reports_preserve_different_deltas(self):
        primary=report(1,"0","0")
        secondary=report(2,"0.2","0",offset=20)
        out=web.battery_counter_comparison(primary,secondary)
        self.assertEqual(out["state"],"independent_reports")
        self.assertEqual(out["primary"]["charge_kwh"],Decimal(0))
        self.assertEqual(out["secondary"]["charge_kwh"],Decimal(".2"))
        self.assertEqual(out["comparable_intervals"],1)
        self.assertEqual(out["identical_boundary_intervals"],0)
        self.assertEqual(out["max_boundary_skew_seconds"],20)
        self.assertIsNone(out["system_charge_kwh"])
        self.assertIsNone(out["system_discharge_kwh"])
        self.assertIsNone(out["system_equivalent_full_cycles"])
        self.assertFalse(out["aggregation_verified"])

    def test_equal_boundary_and_equal_values_are_not_aggregation_proof(self):
        out=web.battery_counter_comparison(report(1,"1","2"),report(2,"1","2"))
        self.assertEqual(out["identical_boundary_intervals"],1)
        self.assertFalse(out["aggregation_verified"])
        self.assertIsNone(out["system_charge_kwh"])

    def test_missing_and_disjoint_reports_never_become_zero(self):
        a=report(1,"0","0")
        for b in (None,report(2,"0","0",matched=False)):
            out=web.battery_counter_comparison(a,b)
            self.assertEqual(out["state"],"unavailable")
            self.assertIsNone(out["system_charge_kwh"])
        out=web.battery_counter_comparison(a,report(2,"1","2",offset=3600))
        self.assertEqual(out["comparable_intervals"],0)
        self.assertIsNone(out["max_boundary_skew_seconds"])

    def test_primary_metadata_and_optional_second_query(self):
        devices=[dict(id=n,slot_no=n,device_key=f"deye_inverter_{n}") for n in (1,2)]
        with patch.object(web,"parallel_registered_devices",return_value=devices), \
             patch.object(web,"profile_counter_rows",return_value=[]) as counters, \
             patch.object(web,"battery_sample_rows",return_value=[]):
            with web.app.test_request_context("/api/v1/battery/analytics?date=2026-12-06&period=month"):
                out=battery_routes.battery_analytics().get_json()
                self.assertEqual(out["counter_scope"],"single_device_report")
                self.assertFalse(out["aggregation_verified"])
                self.assertIsNone(out["system_equivalent_full_cycles"])
                self.assertNotIn("counter_comparison",out)
                self.assertEqual(counters.call_count,1)
            counters.reset_mock()
            with web.app.test_request_context("/api/v1/battery/analytics?date=2026-12-06&period=month&compare=1"):
                out=battery_routes.battery_analytics().get_json()
                self.assertEqual(counters.call_count,2)
                self.assertEqual(out["counter_comparison"]["secondary"]["source_slot"],2)
                self.assertIsNone(out["counter_comparison"]["system_charge_kwh"])
                self.assertIsNone(out["counter_comparison"]["secondary"]["charge_kwh"])


if __name__=="__main__":
    unittest.main()
