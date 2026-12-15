"""Pure counter boundary arithmetic with no hardware or DB."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone.counter_boundary_ledger import ledger,HOUR

START=datetime(2026,12,15,8)


def boundary(hour,value,offset=2,revision="approved-rule"):
    t=START+hour*HOUR
    return t,t+timedelta(seconds=offset),D(value),revision


class BoundaryLedgerTests(unittest.TestCase):
    def run_ledger(self,points,hours=4,observations=(),cutoff=None):
        end=START+hours*HOUR
        return ledger(START,end,cutoff or end+timedelta(seconds=30),points,observations)

    def test_no_observed_boundary_does_not_invent_zero(self):
        r=self.run_ledger([],cutoff=START+timedelta(hours=1,minutes=30))
        self.assertEqual([h["state"] for h in r["hours"]],["missing","ongoing","future","future"])
        self.assertIsNone(r["summary"]["observed_delta_kwh"])

    def test_consecutive_hour_readings_preserve_actual_times(self):
        r=self.run_ledger([boundary(0,"100",2),boundary(1,"102.1",5),boundary(2,"104.3",3)])
        self.assertEqual([h["value_kwh"] for h in r["hours"]],[D("2.1"),D("2.2"),None,None])
        self.assertEqual(r["summary"]["observed_delta_kwh"],D("4.3"))
        self.assertEqual(r["spans"][0]["actual_seconds"],3603)
        self.assertFalse(r["summary"]["boundary_time_exact"])
        self.assertEqual(r["spans"][0]["state"],"continuity_unverified")
        self.assertIsNone(r["summary"]["period_delta_kwh"])

    def test_multi_hour_gap_retains_delta_once_without_hourly_allocation(self):
        r=self.run_ledger([boundary(0,"1000"),boundary(4,"1008")])
        self.assertEqual(len(r["spans"]),1)
        self.assertEqual(r["spans"][0]["delta_kwh"],D("8"))
        self.assertEqual(r["summary"]["period_delta_kwh"],D("8"))
        self.assertEqual(r["summary"]["unallocated_hours"],4)
        self.assertFalse(r["summary"]["period_continuity_supported"])
        self.assertTrue(all(h["state"]=="unallocated" and h["value_kwh"] is None for h in r["hours"]))

    def test_ordinary_points_support_continuity_without_allocating_gap(self):
        p=[boundary(0,"100"),boundary(2,"102")]
        a=p[0][1]
        observations=[(a+timedelta(minutes=i),D(100)+D(i)/60,"approved-rule")
                      for i in range(1,120)]
        r=self.run_ledger(p,hours=2,observations=observations)
        self.assertEqual(r["summary"]["period_delta_kwh"],D(2))
        self.assertTrue(r["summary"]["period_continuity_supported"])
        self.assertEqual(r["summary"]["unallocated_hours"],2)

    def test_decrease_between_increasing_endpoints_blocks_delta(self):
        r=self.run_ledger([boundary(0,"100"),boundary(1,"105")],hours=1,
                         observations=[(START+timedelta(minutes=10),D("90"),"approved-rule")])
        self.assertEqual(r["spans"][0]["state"],"blocked")
        self.assertIn("counter_decrease",r["spans"][0]["reasons"])
        self.assertIsNone(r["summary"]["period_delta_kwh"])

    def test_reset_and_mapping_change_never_auto_corrected(self):
        for p in ([boundary(0,"100"),boundary(1,"5")],
                  [boundary(0,"100"),boundary(1,"101",revision="different-rule")]):
            r=self.run_ledger(p,hours=1)
            self.assertIsNone(r["hours"][0]["value_kwh"])
            self.assertEqual(r["hours"][0]["state"],"blocked")

    def test_measured_zero_remains_zero(self):
        r=self.run_ledger([boundary(0,"100"),boundary(1,"100")],hours=1)
        self.assertEqual(r["hours"][0]["value_kwh"],D(0))
        self.assertEqual(r["summary"]["period_delta_kwh"],D(0))

    def test_late_duplicate_future_and_negative_boundary_rejected(self):
        for p in ([boundary(0,"1",30)],[boundary(0,"1"),boundary(0,"2")],
                  [boundary(0,"-1")],[boundary(4,"1",25)]):
            with self.assertRaises(ValueError):
                self.run_ledger(p,cutoff=START+4*HOUR+timedelta(seconds=20))

    def test_conflicting_boundary_evidence_blocks_span(self):
        p=[boundary(0,"100"),boundary(1,"101")]
        r=self.run_ledger(p,hours=1,observations=[(p[0][1],D(99),"approved-rule")])
        self.assertEqual(r["spans"][0]["state"],"blocked")
        self.assertIn("conflicting_boundary_evidence",r["spans"][0]["reasons"])

    def test_no_false_full_period_before_first_boundary(self):
        r=self.run_ledger([boundary(1,"100"),boundary(2,"101"),boundary(4,"103")])
        self.assertEqual(r["summary"]["observed_delta_kwh"],D(3))
        self.assertIsNone(r["summary"]["period_delta_kwh"])
        self.assertEqual(r["hours"][0]["state"],"missing")

    def test_dst_days_use_utc_calendar_hour_count(self):
        for n in (23,25):
            r=self.run_ledger([],hours=n)
            self.assertEqual(r["summary"]["calendar_hours"],n)
        with self.assertRaises(ValueError):
            ledger(START.replace(tzinfo=timezone.utc),START+HOUR,START+HOUR,[])


if __name__=="__main__":
    unittest.main()
