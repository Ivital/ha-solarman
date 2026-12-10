"""V166 plan G5: exact V2 bucket persistence and guarded reuse.

Only deterministic fixtures; no MySQL or equipment access.
"""
from datetime import date,timedelta
from decimal import Decimal as D
from pathlib import Path
import copy
import sys
import unittest
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import site_history as h
from standalone import site_history_materialized as m
from standalone import site_rollup as r
from standalone import site_rollup_store as store

DAY=date(2026,12,10)
LO=r.utc_midnight(DAY)
HI=LO+timedelta(hours=2)
SIG="a"*64

def inputs():
    keys=[(slot,ch) for slot in (1,2) for ch in ("pv","load","battery","grid")]+[(1,"generator"),(1,"external_ct")]
    return {key:[(LO+timedelta(seconds=i),D((i//60+j)%9-4 if key[1] not in ("pv","load") else (i//60+j)%9)/10)
                 for i in range(-120,7600,30)] for j,key in enumerate(keys)}

def report(streams=None):
    x=h.build(inputs() if streams is None else streams,LO,HI)
    return dict(x,source_signature=SIG,source_cutoff_utc=HI)

class MaterializedTests(unittest.TestCase):
    def test_roundtrip_all_numeric_fields_and_summary(self):
        x=report()
        row=r.record(DAY,x)
        self.assertIn("history_buckets",row)
        restored=m.decode(row)
        for scope in h.SCOPES:
            self.assertEqual(restored[scope],x["scenarios"][scope]["buckets"])
            self.assertEqual(m.summarize(scope,restored[scope],LO,HI),x["scenarios"][scope])
        prepared=store.prepare({"schema":r.SCHEMA,"records":[row]})
        self.assertEqual(len(prepared),1)
        self.assertLess(len(prepared[0][-1].encode()),store.MAX_BUNDLE_BYTES)
    def test_gap_nulls_and_expiration(self):
        streams=inputs()
        streams[1,"generator"]=[(t,D("NaN") if LO+timedelta(minutes=20)<=t<LO+timedelta(minutes=30) else v)
                                  for t,v in streams[1,"generator"]]
        x=report(streams)
        row=r.record(DAY,x)
        restored=m.decode(row)
        for scope in h.SCOPES:
            self.assertEqual(restored[scope],x["scenarios"][scope]["buckets"])
            self.assertTrue(any(b["state"]!="full" for b in restored[scope]))
        self.assertEqual(m.materialized([row],LO,HI,HI+m.MAX_AGE+timedelta(seconds=1)),{})
        cached=m.materialized([row],LO,HI,HI+timedelta(minutes=1))
        self.assertEqual(len(cached),23) # final 5-minute bucket lacks right bracket maturity
        self.assertNotIn(HI-m.STEP,cached)
    def test_corrupt_payload_and_summary_rejected(self):
        row=r.record(DAY,report())
        broken=copy.deepcopy(row)
        broken["history_buckets"]["sha256"]="0"*64
        with self.assertRaises(ValueError):m.decode(broken)
        broken=copy.deepcopy(row)
        broken["scenarios"][h.SCOPES[0]]["totals"]["generator"]["positive_kwh"]+=D(1)
        with self.assertRaises(ValueError):m.decode(broken)
    def test_replay_dirty_row_and_summary_only_compatibility(self):
        row=r.record(DAY,report())
        raw=dict(local_day=DAY,snapshot_utc=HI,window_start_utc=LO,window_end_utc=HI,
                 source_signature=SIG,report_json=store.canonical(row),replay_dirty=True)
        q=MagicMock(return_value=[raw])
        rows,dirty=store.read_records(q,DAY,DAY+timedelta(days=1),HI+timedelta(minutes=1),SIG,include_history=True)
        self.assertEqual(rows,[])
        self.assertEqual(dirty,[DAY.isoformat()])
        self.assertIn("e.replayed_at_utc>=r.snapshot_utc",q.call_args.args[0])
        del row["history_buckets"]
        raw.update(report_json=store.canonical(row),replay_dirty=False)
        rows,dirty=store.read_records(q,DAY,DAY+timedelta(days=1),HI+timedelta(minutes=1),SIG)
        self.assertEqual(m.materialized(rows,LO,HI,HI+timedelta(minutes=1)),{})
        self.assertIn("JSON_REMOVE",q.call_args.args[0])
    def test_clipped_edges_use_original_algorithm(self):
        streams=inputs()
        row=r.record(DAY,report(streams))
        a,b=LO+timedelta(seconds=13),HI-timedelta(seconds=21)
        now=HI+timedelta(minutes=2)
        cached=m.materialized([row],a,b,now)
        parts=m.partition(h.bounds(a,b),cached)
        self.assertIsNone(parts[0][2])
        self.assertIsNone(parts[-1][2])
        self.assertEqual(sum(p[2] is None for p in parts),2)
        assembled={scope:[] for scope in h.SCOPES}
        for left,right,item in parts:
            if item is None:
                raw=h.build(streams,left,right)
                for scope in h.SCOPES:assembled[scope].extend(raw["scenarios"][scope]["buckets"])
            else:
                for scope in h.SCOPES:assembled[scope].append(item[0][scope])
        expected=h.build(streams,a,b)
        for scope in h.SCOPES:
            self.assertEqual(m.summarize(scope,assembled[scope],a,b),expected["scenarios"][scope])
    def test_load_uses_exact_edges_with_same_transaction_and_csv(self):
        streams=inputs()
        row=r.record(DAY,report(streams))
        a,b=LO+timedelta(seconds=13),HI-timedelta(seconds=21)
        now=HI+timedelta(minutes=2)
        db=MagicMock()
        db.cursor.return_value.__enter__.return_value.fetchall.return_value=[{"utc":now}]
        bindings={k:dict(key=k,field_key=str(k),mapping_revision=SIG) for k in streams}
        def query_points(q,binding,*args,**kwargs):return streams[binding["key"]]
        with patch.object(h,"physical_pair",return_value={1:{},2:{}}),patch.object(h,"select_bindings",return_value=bindings),patch.object(h,"source_signature",return_value=SIG),patch.object(h,"query_common_points",side_effect=query_points) as read,patch.object(store,"read_records",return_value=([row],[])):
            got=h.load(lambda:db,[],a,b,use_materialized=True)
        self.assertEqual(got["history_origin"],"persisted_v2_with_exact_raw_edges")
        self.assertEqual(got["performance"]["raw_parts"],2)
        self.assertEqual(read.call_count,20)
        expected=h.build(streams,a,b)
        for scope in h.SCOPES:
            buckets=got["scenarios"][scope]["buckets"]
            for bucket in buckets:
                self.assertIn(bucket.pop("history_origin"),("raw","materialized"))
                self.assertLessEqual(bucket.pop("snapshot_cutoff_utc"),now)
            self.assertEqual(got["scenarios"][scope],expected["scenarios"][scope])
        db.rollback.assert_called_once()
        db.close.assert_called_once()
        csv=h.csv_rows(got)
        self.assertIn("history_origin,snapshot_cutoff_utc",csv)

if __name__=="__main__":
    unittest.main()
