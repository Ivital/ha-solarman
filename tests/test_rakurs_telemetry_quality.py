"""Offline cadence policy: absence is not a zero reading."""
import sys
import unittest
from pathlib import Path
from datetime import datetime,timedelta
from decimal import Decimal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.telemetry_quality import summarize,group_conditions,specs

class QualityTests(unittest.TestCase):
    def setUp(self):
        self.lo=datetime(2026,12,9,12)
        self.hi=self.lo+timedelta(seconds=900)
    def points(self,*seconds):
        return [(self.lo+timedelta(seconds=s),Decimal(0)) for s in seconds]
    def test_zero_is_valid_and_gap_is_distinct_from_freshness(self):
        r=summarize(self.points(0,10,890,900),self.lo,self.hi,30)
        self.assertEqual(r["state"],"fresh")
        self.assertEqual(r["samples"],4)
        self.assertEqual(r["max_gap_seconds"],880)
        self.assertEqual(r["gaps_over_limit"],1)
    def test_no_samples_and_stale(self):
        self.assertEqual(summarize([],self.lo,self.hi,30)["state"],"missing")
        r=summarize(self.points(5,10,20),self.lo,self.hi,30)
        self.assertEqual(r["state"],"stale")
        self.assertEqual(r["window_max_unobserved_seconds"],880)
    def test_boundary_gap(self):
        r=summarize(self.points(100,890),self.lo,self.hi,120)
        self.assertEqual(r["first_offset_seconds"],100)
        self.assertEqual(r["latest_age_seconds"],10)
    def test_unavailable_is_not_healthy(self):
        r={"series":[dict(slot=1,group="core",state="unavailable")]}
        self.assertEqual(list(group_conditions(r))[0],(1,"core",None,None))
        r["series"].append(dict(slot=1,group="core",state="missing",window_max_unobserved_seconds=900,limit_seconds=30))
        self.assertEqual(list(group_conditions(r))[0],(1,"core",True,True))
    def test_policy(self):
        s=specs(1)
        self.assertEqual(s["field","p3_0150"][1],120)
        self.assertEqual(s["field","p3_0219"][1],30)
        self.assertEqual(s["field","p3_0139"][1],90)
    def test_shared_bms_current_is_master_only(self):
        master,slave=specs(1),specs(2)
        self.assertEqual(len(master),26)
        self.assertEqual(len(slave),25)
        self.assertEqual(set(master)-set(slave),{("field","p3_0119")})
        self.assertFalse(set(slave)-set(master))
        self.assertIn(("field","p3_0160"),master)
        self.assertIn(("field","p3_0160"),slave)

    def test_duplicate_evidence_fails_closed(self):
        with self.assertRaises(ValueError):
            summarize(self.points(10,10),self.lo,self.hi,30)

if __name__=="__main__":
    unittest.main(verbosity=2)
