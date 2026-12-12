"""V166 #194: exact complete interval attribution, unknown is never outage."""
from datetime import datetime,timedelta
from decimal import Decimal
import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.common_load_profile import grid_state_report,voltage_state,GRID_FIELDS,grid_evidence_rows


class GridStateLoadTests(unittest.TestCase):
    def test_classification(self):
        def check(v,h):
            return voltage_state(dict(zip(GRID_FIELDS,(*v,h))))
        self.assertEqual(check((230,231,229),50),"normal_window")
        self.assertEqual(check((0,2,30),0),"all_low")
        self.assertEqual(check((0,230,230),50),"partial_low")
        self.assertEqual(check((100,230,230),50),"outside_window")
        self.assertEqual(check((230,230,230),42),"outside_window")
        self.assertEqual(check((-1,230,230),50),"unknown")
        self.assertEqual(check((230,230,230),"NaN"),"unknown")

    def test_intervals(self):
        lo=datetime(2026,12,12)
        step=timedelta(minutes=5)
        hi=lo+4*step
        def at(s):return lo+timedelta(seconds=s)
        records=[]
        def frame(s,v,h):
            for k,x in zip(GRID_FIELDS,(*v,h)):
                records.append(dict(frame_id=s,at_utc=at(s),field_key=k,unit=GRID_FIELDS[k],value_decimal=x))
        for s in range(0,301,10):frame(s,(0,0,0),0)
        for s in range(310,601,10):frame(s,(230,230,230),50)
        for s in range(610,1201,10):frame(s,(230,230,230),50)
        hist={"buckets":[{"start":lo+i*step,"end":lo+(i+1)*step,
                         "state":"full" if i!=2 else "missing",
                         "channels":{"load":{"mean_kw":12 if i!=2 else None}}} for i in range(4)]}
        r=grid_state_report(records,hist,lo,hi,hi)
        self.assertEqual(r["states"]["all_low"]["energy_kwh"],Decimal(1))
        self.assertEqual(r["states"]["unknown"]["energy_kwh"],Decimal(1))
        self.assertEqual(r["states"]["normal_window"]["seconds"],600)
        self.assertEqual(r["states"]["normal_window"]["load_seconds"],300)
        self.assertEqual(r["states"]["normal_window"]["energy_kwh"],Decimal(1))
        self.assertEqual(sum(v["seconds"] for v in r["states"].values()),1200)
        self.assertFalse(r["outage_verified"])
        # A new gap must never become an outage, and future time is excluded.
        r=grid_state_report([x for x in records if not 100<x["frame_id"]<180],hist,lo,hi,at(350))
        self.assertEqual(r["states"]["all_low"]["seconds"],0)
        self.assertEqual(r["states"]["unknown"]["seconds"],350)
        self.assertEqual(r["elapsed_seconds"],350)

    def test_indexed_reader_retains_invalid_frame(self):
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        calls=[]
        keys=list(GRID_FIELDS)
        def query(sql,args):
            calls.append(sql)
            if len(calls)==1:
                return [dict(field_id=i+1,mapping_revision="a"*64,signal_id=None,
                    start_address=address,word_count=1,field_key=k,unit=GRID_FIELDS[k])
                    for i,(k,address) in enumerate(zip(keys,(598,599,600,609)))]
            return [dict(frame_id=None,at_utc=lo,value_decimal=0)]
        data=grid_evidence_rows(query,"serial",lo,hi)
        self.assertEqual(len(calls),5)
        self.assertTrue(all("FORCE INDEX (PRIMARY)" in s and "LEFT JOIN" in s for s in calls[1:]))
        self.assertEqual(len(data),4)
        self.assertTrue(all(r["frame_id"] is None for r in data))
        r=grid_state_report(data,{"buckets":[]},lo,hi,hi)
        self.assertEqual(r["states"]["unknown"]["seconds"],300)
        self.assertEqual(r["states"]["all_low"]["seconds"],0)

    def test_no_evidence_and_true_zero(self):
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        hist={"buckets":[{"start":lo,"end":hi,"state":"full","channels":{"load":{"mean_kw":0}}}]}
        r=grid_state_report([],hist,lo,hi,hi)
        self.assertEqual(r["state"],"unavailable")
        self.assertEqual(r["states"]["unknown"]["energy_kwh"],Decimal(0))
        self.assertIsNone(r["states"]["all_low"]["energy_kwh"])


if __name__=="__main__":
    unittest.main()
