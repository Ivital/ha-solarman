import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone.mppt_history import build_samples, FIELDS

class MPPTIntervalTests(unittest.TestCase):
    def setUp(self):
        self.lo = datetime(2026,12,9,8,0)
        self.hi = self.lo + timedelta(minutes=10)
        self.trackers = [{"id":"1-1"},{"id":"1-2"},{"id":"2-1"}]
    def triple(self, stamp, value=Decimal(0)):
        return {k:{"observed_at_utc":stamp,"value_decimal":value,"quality":"good",
                   "archive_evidence_state":"recorded","ingest_source":"rakurs_verified_decoder","unit":u}
                for k,u in FIELDS.items()}
    def test_zero_gap_and_coordinate(self):
        a,b=self.lo+timedelta(seconds=15),self.lo+timedelta(seconds=17)
        out=build_samples({"1-1":{0:self.triple(a)},"2-1":{0:self.triple(b,Decimal("1.5"))}},self.trackers,self.lo,self.hi)
        self.assertEqual(len(out),2)
        self.assertEqual(out[0]["coordinate"],self.lo+timedelta(seconds=150))
        self.assertEqual(out[0]["trackers"]["1-1"]["sample_at_utc"],a)
        self.assertEqual(out[0]["trackers"]["2-1"]["sample_at_utc"],b)
        self.assertEqual(out[0]["trackers"]["1-1"]["values"]["power"],0)
        self.assertIsNone(out[0]["trackers"]["1-2"]["values"]["power"])
        self.assertIsNone(out[1]["trackers"]["2-1"]["values"]["power"])
    def test_mismatched_triplet_and_evidence(self):
        t=self.triple(self.lo+timedelta(seconds=3))
        t["voltage"]["observed_at_utc"]+=timedelta(microseconds=1)
        b=self.triple(self.lo+timedelta(seconds=4))
        b["power"]["archive_evidence_state"]="missing_or_mismatched"
        out=build_samples({"1-1":{0:t},"2-1":{0:b}},self.trackers,self.lo,self.hi)
        self.assertTrue(all(x["state"]=="missing" for x in out[0]["trackers"].values()))
    def test_clipped_bucket(self):
        lo=self.lo+timedelta(minutes=4)
        hi=lo+timedelta(minutes=2)
        out=build_samples({},self.trackers,lo,hi)
        self.assertEqual([b["end"] for b in out],[self.lo+timedelta(minutes=5),hi])

if __name__=="__main__":
    unittest.main()
