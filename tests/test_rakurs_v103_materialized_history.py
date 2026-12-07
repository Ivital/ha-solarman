"""Shadow materialization must preserve missing values, coordinates and provenance."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import history_materialized as m

T=datetime(2026,12,7)
SIG="a"*64

def report(lo,hi,signature=SIG):
    buckets=[]
    t=lo
    while t<hi:
        full=t.minute%10==0
        buckets.append({"start":t,"end":t+m.STEP,
            "state":"full" if full else "missing",
            "covered_seconds":D(300 if full else 0),"expected_seconds":D(300),
            "channels":{k:{"mean_kw":D("1.234567890123456789") if full else None}
                        for k in ("pv","load","battery","grid")},
            "aligned_values":{k:D("1.123456789") if full else None
                              for k in ("pv1","pv2","soc","soc-other")}})
        t+=m.STEP
    return {"first":lo,"last":hi,"source_signature":signature,
            "bucket_seconds":300,"aligned_axis":"interval_midpoint_utc_v1",
            "aligned_channels":list(m.CHANNELS),"estimated":True,
            "aggregation_verified":False,"physical_loss_verified":False,"buckets":buckets}

class Materialized(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db=m.connect(Path(self.temp.name)/"shadow.sqlite3")
        self.addCleanup(self.db.close)
        self.end=T+timedelta(hours=1)
        self.report=report(T,self.end)
        m.materialize(self.db,[(self.report,T,self.end)],T,self.end)

    def test_exact_payload_and_missing(self):
        rows=m.read_buckets(self.db,T,self.end,SIG)
        self.assertEqual(rows,json.loads(m.canonical_json(self.report["buckets"])))
        self.assertEqual(len(rows),12)
        self.assertIsNone(rows[1]["channels"]["pv"]["mean_kw"])
        self.assertEqual(rows[0]["channels"]["pv"]["mean_kw"],"1.234567890123456789")

    def test_wrong_signature_and_grid(self):
        with self.assertRaises(ValueError):
            m.read_buckets(self.db,T,self.end,"b"*64)
        with self.assertRaises(ValueError):
            m.read_buckets(self.db,T+timedelta(seconds=1),self.end,SIG)
        with self.assertRaises(ValueError):
            m.read_buckets(self.db,T,self.end+m.STEP,SIG)

    def test_missing_row_fails_closed(self):
        with self.db:
            self.db.execute("DELETE FROM bucket WHERE tick=?",(m.tick(T),))
        with self.assertRaises(ValueError):
            m.read_buckets(self.db,T,self.end,SIG)

    def test_mixed_signature_does_not_replace_snapshot(self):
        middle=T+timedelta(minutes=30)
        with self.assertRaises(ValueError):
            m.materialize(self.db,[(report(T,middle),T,middle),
                (report(middle,self.end,"b"*64),middle,self.end)],T,self.end)
        self.assertEqual(len(m.read_buckets(self.db,T,self.end,SIG)),12)

    def test_invalid_gap_does_not_replace_snapshot(self):
        bad=report(T,self.end)
        bad["buckets"][1]["aligned_values"]["pv1"]=D(0)
        with self.assertRaises(ValueError):
            m.materialize(self.db,[(bad,T,self.end)],T,self.end)
        self.assertIsNone(m.read_buckets(self.db,T,self.end,SIG)[1]["aligned_values"]["pv1"])

if __name__=="__main__":
    unittest.main()
