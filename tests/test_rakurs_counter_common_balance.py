"""Common counter ledger checks, without database or equipment access."""
from copy import deepcopy
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone.counter_boundary_ledger import common_balance,ledger,SITE_KEYS,HOUR

START=datetime(2026,12,15,8)
DELTAS=(("2.9","1.3","0","0","1.6","0","0"),
        ("4.7","1.3","0","0","3.3","0","0"))


def streams(n=1,ordinary=True):
    end=START+n*HOUR
    rows=[]
    for slot,values in enumerate(DELTAS,1):
        a=START+timedelta(seconds=slot)
        b=end+timedelta(seconds=slot)
        for key,delta in zip(SITE_KEYS,values):
            points=[(START,a,D("100"),"r"),(end,b,D("100")+D(delta),"r")]
            observations=[(a+timedelta(minutes=i),D(100)+D(delta)*D(i)/D(60*n),"r")
                          for i in range(1,60*n)] if ordinary else []
            rows.append({"slot":slot,"signal_key":key,
                         **ledger(START,end,end+timedelta(seconds=30),points,observations)})
    return rows


class CommonBalanceTests(unittest.TestCase):
    def test_first_live_interval_arithmetic(self):
        r=common_balance(streams())
        s=r["summary"]
        b=s["supported_balance"]
        self.assertEqual(b["incoming_kwh"],D("7.6"))
        self.assertEqual(b["outgoing_kwh"],D("7.5"))
        self.assertEqual(b["residual_kwh"],D(".1"))
        self.assertEqual(s["supported_hours"],1)
        self.assertEqual(s["coverage_pct"],100)
        self.assertFalse(r["aggregation_verified"])
        self.assertFalse(r["generator_reverse_measured"])

    def test_multi_hour_span_never_duplicated(self):
        r=common_balance(streams(3))
        self.assertEqual(len(r["spans"]),1)
        self.assertEqual(r["spans"][0]["allocation"],"unallocated_multi_hour")
        self.assertEqual(r["summary"]["supported_hours"],3)
        self.assertEqual(r["summary"]["unallocated_hours"],3)
        self.assertEqual(r["summary"]["supported_balance"]["incoming_kwh"],D("7.6"))

    def test_gap_separates_conditional_energy(self):
        r=common_balance(streams(2,False))
        self.assertIsNone(r["summary"]["supported_balance"])
        self.assertEqual(r["summary"]["conditional_hours"],2)
        self.assertEqual(r["summary"]["conditional_balance"]["incoming_kwh"],D("7.6"))

    def test_blocked_counter_excludes_common_span(self):
        v=streams()
        s=v[-1]["spans"][0]
        s.update(state="blocked",delta_kwh=None,reasons=["counter_decrease"])
        r=common_balance(v)
        self.assertIsNone(r["summary"]["supported_balance"])
        self.assertIsNone(r["summary"]["conditional_balance"])
        self.assertEqual(r["summary"]["blocked_hours"],1)
        self.assertIsNone(r["spans"][0]["balance"])

    def test_reject_missing_duplicate_overlapping_or_mismatched(self):
        v=streams()
        for other in (v[:-1],v+[v[0]]):
            with self.assertRaises(ValueError):common_balance(other)
        other=deepcopy(v)
        other[0]["spans"]*=2
        with self.assertRaises(ValueError):common_balance(other)
        other=deepcopy(v)
        other[0]["spans"]=[]
        with self.assertRaises(ValueError):common_balance(other)

    def test_reject_inconsistent_physical_endpoint(self):
        v=streams()
        v[-1]["spans"][0]["first_read_at"]+=timedelta(seconds=1)
        with self.assertRaises(ValueError):common_balance(v)


if __name__=="__main__":unittest.main()
