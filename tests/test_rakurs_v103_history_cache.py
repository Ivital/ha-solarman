import sys
import tempfile
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import history_cache as c

T=datetime(2026,12,7,12)
SIG="a"*64

def report(lo,hi,sig=SIG):
    buckets=[]
    t=lo
    while t<hi:
        end=min(t+c.STEP,hi)
        span=D(str((end-t).total_seconds()))
        buckets.append({"start":t,"end":end,"state":"full",
            "covered_seconds":span,"expected_seconds":span,
            "channels":{k:{"positive_kwh":D("0.125"),"negative_kwh":D("0"),
                           "mean_kw":D("1.5")} for k in ("pv","load","battery","grid")},
            "aligned_values":{"pv1":D("0.75"),"pv2":D("0.75"),"soc":D("73"),"soc-other":D("74")}})
        t=end
    return {"first":lo,"last":hi,"source_signature":sig,"bucket_seconds":300,
        "aligned_axis":"interval_midpoint_utc_v1","aligned_channels":list(c.m.CHANNELS),
        "estimated":True,"aggregation_verified":False,"physical_loss_verified":False,
        "buckets":buckets}

class Cache(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"cache.sqlite3"
        self.db=c.connect(self.path)
        self.addCleanup(self.db.close)
        self.calls=[]
        def loader(lo,hi):
            self.calls.append((lo,hi))
            return report(lo,hi)
        self.loader=loader
        self.info=c.refresh(self.db,self.loader,T,days=2)

    def test_bootstrap_then_incremental(self):
        self.assertEqual(self.info["stored_buckets"],288)
        self.assertTrue(self.info["mapping_rebuilt"])
        info=c.refresh(self.db,self.loader,T+timedelta(minutes=5),days=2)
        self.assertFalse(info["mapping_rebuilt"])
        self.assertGreater(info["stored_buckets"],288)
        self.assertLess(info["refreshed_buckets"],288)

    def test_api_composition_exact_and_live_tail(self):
        lo=T-timedelta(hours=23)
        hi=T+timedelta(seconds=13)
        result=c.cached_report(self.path,self.loader,lo,hi,hi)
        self.assertIsNotNone(result)
        self.assertEqual(result["buckets"],report(lo,hi)["buckets"])
        self.assertGreater(result["materialized_buckets"],260)
        self.assertLessEqual(self.calls[-1][1]-self.calls[-1][0],c.MAX_LIVE_TAIL)
        self.assertEqual(result["last"],hi)
        self.assertIsNone(c.cached_report(self.path,self.loader,lo+timedelta(seconds=1),hi,hi))

    def test_utc_grid_preserves_both_exact_boundaries(self):
        lo=T-timedelta(hours=23)+timedelta(seconds=13)
        hi=T+timedelta(seconds=13)
        self.assertIsNone(c.cached_report(self.path,self.loader,lo,hi,hi))
        result=c.cached_report(self.path,self.loader,lo,hi,hi,utc_grid=True)
        self.assertIsNotNone(result)
        self.assertEqual(result["history_grid"],"utc5_clipped_v1")
        self.assertEqual(result["first"],lo)
        self.assertEqual(result["last"],hi)
        self.assertEqual(len(result["buckets"]),277)
        buckets=result["buckets"]
        self.assertEqual(buckets[0]["expected_seconds"],D(287))
        self.assertEqual(buckets[-1]["expected_seconds"],D(13))
        self.assertTrue(all(a["end"]==b["start"] for a,b in zip(buckets,buckets[1:])))
        self.assertTrue(all(b["expected_seconds"]==D(300) for b in buckets[1:-1]))
        self.assertEqual(sum(b["expected_seconds"] for b in buckets),D(23*3600))

    def test_mixed_signature_and_stale_fail_closed(self):
        lo=T-timedelta(hours=23)
        self.assertIsNone(c.cached_report(self.path,lambda a,b:report(a,b,"b"*64),lo,T,T))
        self.assertIsNone(c.cached_report(self.path,self.loader,lo,T,T+timedelta(hours=4)))

    def test_signature_change_rebuilds_without_mixing(self):
        info=c.refresh(self.db,lambda a,b:report(a,b,"b"*64),T+timedelta(minutes=5),days=2)
        self.assertTrue(info["mapping_rebuilt"])
        self.assertEqual(c.metadata(self.db),"b"*64)
        self.assertEqual(info["stored_buckets"],288)

    def test_failed_recheck_retains_snapshot(self):
        before=self.db.execute("SELECT * FROM cache_bucket ORDER BY tick").fetchall()
        n=0
        def fail(a,b):
            nonlocal n
            n+=1
            if n>1: raise ValueError("source unavailable")
            return report(a,b)
        with self.assertRaises(ValueError):
            c.refresh(self.db,fail,T+timedelta(minutes=5),days=2)
        self.assertEqual(before,self.db.execute("SELECT * FROM cache_bucket ORDER BY tick").fetchall())

if __name__=="__main__":
    unittest.main()
