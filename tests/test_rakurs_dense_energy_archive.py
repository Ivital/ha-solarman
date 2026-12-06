"""Offline capacity and energy-equivalence tests, no hardware or SQL connection."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import Mock
import sys
import unittest
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import energy_integral_audit as audit
from standalone.energy_common_window import KEYS,estimate_window
from standalone.common_power_history import build_history

T=datetime(2026,12,6)
END=T+timedelta(hours=25)
BINDING=dict(device_id=1,field_id=1,mapping_revision="a"*64,signal_id=1,unit="W")


class DenseArchiveTests(unittest.TestCase):
    def test_legacy_limit_unchanged_and_dense_path_preserves_all_rows(self):
        rows=[dict(t=T+timedelta(seconds=6*i),v=D(i))
              for i in range(15001)]
        query=Mock(return_value=rows)
        with self.assertRaisesRegex(ValueError,"row limit"):
            audit.query_points(query,BINDING,T,END)
        self.assertEqual(query.call_args.args[1][-1],6001)
        points=audit.query_common_points(query,BINDING,T,END,END)
        self.assertEqual(len(points),15001)
        self.assertEqual(points[-1],(END,D(15)))
        self.assertEqual(query.call_args.args[1][-1],20001)
        self.assertEqual(query.call_args.args[1][-3:-1],
                         (T-timedelta(seconds=120),END))

    def test_overflow_and_duplicate_fail_closed(self):
        q=Mock(return_value=[None]*20001)
        with self.assertRaisesRegex(ValueError,"row limit"):
            audit.query_common_points(q,BINDING,T,END,END)
        q.return_value=[dict(t=T,v=D(1)),dict(t=T,v=D(2))]
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            audit.query_common_points(q,BINDING,T,END,END)
        for bad in (True,0,20001):
            with self.assertRaisesRegex(ValueError,"row budget"):
                audit.query_points(q,BINDING,T,END,max_rows=bad)
        with self.assertRaisesRegex(ValueError,"bounded common window"):
            audit.query_common_points(q,BINDING,T,END+timedelta(seconds=1),END)

    def test_dense_25h_common_and_history_conserve_energy(self):
        steps=(12,16,6,12,10,12,6,10)
        streams={}
        for i,k in enumerate(KEYS):
            # Distinct phase per stream and real brackets at both endpoints.
            v={"pv":D(2),"load":D(3),"battery":D(-1),"grid":D(2)}[k[1]]
            streams[k]=[(T+timedelta(seconds=s,microseconds=i*1000),v)
                        for s in range(-steps[i],90000+steps[i]+1,steps[i])]
        self.assertGreater(max(map(len,streams.values())),14600)
        self.assertLessEqual(max(map(len,streams.values())),audit.MAX_COMMON_ROWS)
        started=time.monotonic()
        result=estimate_window(streams,T,END)
        daily=time.monotonic()-started
        started=time.monotonic()
        history=build_history(streams,T,END)
        elapsed=time.monotonic()-started
        self.assertEqual(result["covered_seconds"],90000)
        self.assertEqual(history["covered_seconds"],90000)
        self.assertEqual(len(history["buckets"]),300)
        for channel,positive,negative in (("pv",100,0),("load",150,0),
                                          ("battery",0,50),("grid",100,0)):
            for direction,expected in (("positive_kwh",positive),("negative_kwh",negative)):
                self.assertAlmostEqual(result["net"][channel][direction],D(expected),places=19)
                summed=sum(b["channels"][channel][direction] for b in history["buckets"])
                self.assertAlmostEqual(summed,D(expected),places=19)
        self.assertFalse(result["aggregation_verified"])
        print("DENSE_25H_PROFILE",{"rows":sum(map(len,streams.values())),
              "segments":result["segments"],"daily_seconds":round(daily,3),
              "history_seconds":round(elapsed,3)},flush=True)


if __name__=="__main__":
    unittest.main()
