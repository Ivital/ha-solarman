"""Regression tests for replay-aware V1 cache reads and scheduled repairs."""
import json
import sys
import tempfile
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import history_cache as c
from standalone import history_materialized as m

SIGNATURE="a"*64
STEP=timedelta(minutes=5)
LO=datetime(2026,12,16,23,40)
HI=LO+6*STEP
NOW=HI+timedelta(hours=2)

def report(lo,hi,load=D("2.5"),partial=False):
    buckets=[]
    for tick in range(m.tick(lo),m.tick(hi),300):
        a=m.EPOCH+timedelta(seconds=tick)
        duration=D(176) if partial else D(300)
        channels={}
        for key,mean in {"pv":D(0),"load":load,"battery":D(-8),"grid":D(11)}.items():
            pos=max(mean,D(0))*duration/3600
            neg=max(-mean,D(0))*duration/3600
            channels[key]={"positive_kwh":pos,"negative_kwh":neg,
                           "mean_kw":None if partial else mean}
        buckets.append({"start":a,"end":a+STEP,"covered_seconds":duration,
                        "expected_seconds":D(300),"state":"partial" if partial else "full",
                        "channels":channels,"aligned_values":{"pv1":None if partial else D(0),
                        "pv2":None if partial else D(0),"soc":D(70),"soc-other":D(70)}})
    return {"first":lo,"last":hi,"source_signature":SIGNATURE,"bucket_seconds":300,
            "aligned_axis":"interval_midpoint_utc_v1","aligned_channels":list(m.CHANNELS),
            "estimated":True,"aggregation_verified":False,"physical_loss_verified":False,
            "buckets":buckets}

def seed(db,lo,hi,refresh,stale=None):
    _,rs=m.checked_rows(report(lo,hi),lo,hi)
    with db:
        db.execute("INSERT INTO cache_meta VALUES (1,?,?)",(c.SCHEMA,SIGNATURE))
        for k,p in rs:
            if k==stale:
                a=m.EPOCH+timedelta(seconds=k)
                p=m.checked_rows(report(a,a+STEP,partial=True),a,a+STEP)[1][0][1]
            db.execute("INSERT INTO cache_bucket VALUES (?,?,?)",(k,c.epoch(refresh),p))

def event(at,replayed):
    return {"observed_at_utc":at,"replayed_at_utc":replayed}

class ReplayCacheTests(unittest.TestCase):
    def test_adjacent_brackets_and_per_bucket_refresh(self):
        k=m.tick(LO);old=c.epoch(NOW-timedelta(hours=1));new=c.epoch(NOW)
        # At the start of a bucket: prior bracket and current are affected.
        events=[event(LO+STEP,NOW-timedelta(minutes=10))]
        self.assertEqual(c.dirty_ticks([(k,old),(k+300,new),(k+600,old)],events),[k])
        self.assertEqual(c.dirty_ticks([(k,old),(k+300,old),(k+600,old)],events),[k,k+300])
        # Same-second replay is conservatively treated as dirty.
        self.assertEqual(c.dirty_ticks([(k,old)],[event(LO+timedelta(minutes=2),NOW-timedelta(hours=1))]),[k])

    def test_cached_api_repairs_only_dirty_bucket_and_no_sqlite_write(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"cache.sqlite3"
            db=c.connect(path)
            stale=m.tick(LO+3*STEP)
            seed(db,LO,HI-STEP,NOW-timedelta(hours=1),stale)
            before=db.execute("SELECT * FROM cache_bucket ORDER BY tick").fetchall()
            db.close()
            calls=[]
            def load(a,b):
                calls.append((a,b))
                return report(a,b)
            replay=lambda a,b,oldest:[event(LO+3*STEP+timedelta(seconds=150),NOW-timedelta(minutes=10))]
            result=c.cached_report(path,load,LO,HI,NOW,utc_grid=True,replay_probe=replay)
            self.assertIsNotNone(result)
            self.assertEqual(result["buckets"],report(LO,HI)["buckets"])
            self.assertEqual(result["replay_revalidated_buckets"],1)
            self.assertEqual(result["materialized_buckets"],4)
            self.assertEqual(calls,[(HI-STEP,HI),(LO+3*STEP,LO+4*STEP)])
            with c.connect(path,readonly=True) as db:
                self.assertEqual(db.execute("SELECT * FROM cache_bucket ORDER BY tick").fetchall(),before)
            db.close()

    def test_probe_failure_never_returns_stale_cache(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"cache.sqlite3";db=c.connect(path)
            seed(db,LO,HI-STEP,NOW-timedelta(hours=1));db.close()
            def failed(*args):raise ValueError("Replay provenance unavailable")
            self.assertIsNone(c.cached_report(path,report,LO,HI,NOW,utc_grid=True,replay_probe=failed))

    def test_timer_prioritizes_replay_before_rotating_oldest(self):
        hi=m.floor_grid(NOW-timedelta(minutes=3));lo=hi-timedelta(days=1)
        target=lo+timedelta(hours=10);key=m.tick(target)
        with tempfile.TemporaryDirectory() as root:
            db=c.connect(Path(root)/"cache.sqlite3")
            try:
                seed(db,lo,hi,NOW-timedelta(hours=1),key)
                calls=[]
                def load(a,b):
                    calls.append((a,b));return report(a,b)
                c.refresh(db,load,NOW,1,replay_probe=lambda a,b,oldest:[
                    event(target+timedelta(seconds=150),NOW-timedelta(minutes=10))])
                self.assertEqual(calls,[(hi-c.TAIL,hi),(target,target+STEP)])
                refreshed,payload=db.execute("SELECT refreshed,payload FROM cache_bucket WHERE tick=?",(key,)).fetchone()
                self.assertEqual(refreshed,c.epoch(NOW))
                self.assertEqual(json.loads(payload)["state"],"full")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM cache_bucket").fetchone()[0],288)
            finally:db.close()

    def test_spans_bounded(self):
        k=m.tick(LO)
        spans=c.replay_spans([k+i*300 for i in range(13)])
        self.assertEqual(spans,[(LO,LO+12*STEP),(LO+12*STEP,LO+13*STEP)])

if __name__=="__main__":unittest.main()
