"""The optimized site V2 must be numerically identical to the full integration."""
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from random import Random
from unittest.mock import patch
from deploy.rakurs.standalone import site_history as h
from deploy.rakurs.standalone.energy_common_window import estimate_window

class V174SiteHistory(unittest.TestCase):
    def test_exact_report_equivalence(self):
        rng=Random(174)
        lo=datetime(2026,12,10,10,2,13,123456)
        hi=lo+timedelta(hours=1,minutes=7,seconds=2,microseconds=420)
        streams={}
        keys=[(slot,ch) for slot in (1,2) for ch in ("pv","load","battery","grid")]+[(1,"generator"),(1,"external_ct")]
        for j,key in enumerate(keys):
            points=[]
            t=lo-timedelta(seconds=90)+timedelta(milliseconds=137*j)
            while t<=hi+timedelta(seconds=120):
                value=D(rng.randrange(-1500 if key[1] not in ("pv","load") else 0,4000))/1000
                if rng.randrange(47)==0:value=D("NaN")
                points.append((t,value))
                t+=timedelta(seconds=rng.choice([8,11,15,21,150]),microseconds=100*j)
            streams[key]=points
        # The reference keeps all branch integrations and cancellation data.
        def reference(*args,**kwargs):
            kwargs.pop("net_only",None)
            return estimate_window(*args,**kwargs)
        with patch.object(h,"estimate_window",reference):
            expected=h.build(streams,lo,hi)
        actual=h.build(streams,lo,hi)
        self.assertEqual(actual,expected)
        self.assertTrue(any(r["state"]!="full" for s in actual["scenarios"].values() for r in s["buckets"]))
        # Include a completely covered, sign-crossing fixture too.
        for j,key in enumerate(keys):
            streams[key]=[(lo+timedelta(seconds=i),D((i+j)%17-8 if key[1] not in ("pv","load") else (i+j)%17)/10) for i in range(-60,4300,10)]
        with patch.object(h,"estimate_window",reference):
            expected=h.build(streams,lo,hi)
        self.assertEqual(h.build(streams,lo,hi),expected)
        self.assertTrue(all(r["state"]=="full" for s in expected["scenarios"].values() for r in s["buckets"]))

    def test_legacy_not_changed(self):
        lo=datetime(2026,12,10)
        with self.assertRaises(ValueError):
            estimate_window({},lo,lo+timedelta(minutes=5),net_only=True)

if __name__=="__main__":
    unittest.main()
