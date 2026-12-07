"""The system chart axis is one bounded interval grid, including SOC and PV branches."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
import shutil
import subprocess
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.common_power_history import build_history, KEYS

class AlignedHistoryTest(unittest.TestCase):
    def test_aligned_loader_parameterizes_percent_unit(self):
        from unittest.mock import patch
        from standalone import common_power_history as m
        lo=datetime(2026,12,7)
        hi=lo+timedelta(minutes=5)
        devices=[dict(id=i,slot_no=i,modbus_address=i,kind="inverter",
                      member_verified=1,transport_verified=1,
                      serial_number=str(i),device_key="d"+str(i)) for i in (1,2)]
        bindings={k:dict(field_key=k[1],mapping_revision="r1") for k in KEYS}
        class Cursor:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def execute(self,sql,args=None):
                # PyMySQL applies percent formatting even for an empty tuple.
                rendered=sql if args is None else sql % tuple(repr(v) for v in args)
                if "UTC_TIMESTAMP" in rendered:
                    self.rows=[{"utc":hi+timedelta(seconds=25)}]
                elif "rakurs_decoder_bindings" in rendered:
                    if args!=("p3_0155","%"):
                        raise AssertionError("SOC field and unit must be bound parameters")
                    self.rows=[dict(device_id=i,field_id=155,mapping_revision="r1",
                                    signal_id=i,source_serial=str(i),
                                    field_key="p3_0155",unit="%") for i in (1,2)]
                else:
                    self.rows=[]
            def fetchall(self): return self.rows
        class DB:
            def cursor(self): return Cursor()
            def rollback(self): pass
            def close(self): pass
        def points(query,b,lo,hi,now):
            value=D(71) if b.get("unit")=="%" else D(2)
            return [(lo+timedelta(seconds=i),value) for i in range(0,301,30)]
        with patch.object(m,"select_bindings",return_value=bindings), \
             patch.object(m,"query_common_points",side_effect=points):
            result=m.load_history(DB,devices,lo,hi,aligned=True)
        self.assertEqual(result["state"],"estimated")
        self.assertEqual(result["buckets"][0]["aligned_values"]["soc"],D(71))
        self.assertEqual(result["buckets"][0]["aligned_values"]["soc-other"],D(71))
        self.assertEqual(len(result["soc_sources"]),2)
    def test_constant_segment_preserves_decimal_context_rounding(self):
        from decimal import localcontext
        from standalone.energy_common_window import _SegmentCursor
        from standalone.energy_integral_audit import seconds
        lo=datetime(2026,12,7)
        hi=lo+timedelta(seconds=10,microseconds=123)
        left=lo+timedelta(seconds=2,microseconds=19)
        right=lo+timedelta(seconds=7,microseconds=21)
        value=D("1.234567890123456789")
        points=[(lo,value),(hi,value)]
        with localcontext() as ctx:
            ctx.prec=12
            cursor=_SegmentCursor(points,[lo,hi],True)
            expected=tuple(value+(value-value)*seconds(t-lo)/seconds(hi-lo)
                           for t in (left,right))
            self.assertEqual(cursor.pair(left,right),expected)
            self.assertNotEqual(expected[0],value)
    def test_slim_history_matches_full_decimal_integrals(self):
        from standalone.energy_common_window import estimate_window
        lo=datetime(2026,12,7)
        hi=lo+timedelta(minutes=5)
        for seed in range(12):
            streams={}
            for did,ch in KEYS:
                offset=(seed+did*3+len(ch))%9
                vals=[]
                for i in range(-1,33):
                    t=lo+timedelta(seconds=10*i+offset)
                    v=D((i*17+did*13+seed)%49-24)/D(7)
                    if ch in ("pv","load"): v=abs(v)
                    if seed%3==0 and ch=="pv": v=D(0)
                    if seed%4==0 and ch=="grid" and 8<=i<=22: continue
                    vals.append((t,v))
                streams[did,ch]=vals
            full=estimate_window(streams,lo,hi)
            slim=estimate_window(streams,lo,hi,branch_channels=("pv",))
            self.assertEqual(slim["covered_seconds"],full["covered_seconds"])
            self.assertEqual(slim["net"],full["net"])
            if full["branches"] is not None:
                for did in ("1","2"):
                    self.assertEqual(slim["branches"][did]["pv"],full["branches"][did]["pv"])
            result=build_history(streams,lo,hi,soc_streams={})
            self.assertEqual(result["covered_seconds"],full["covered_seconds"])
            for ch in ("pv","load","grid","battery"):
                if full["net"] is not None:
                    self.assertEqual(result["buckets"][0]["channels"][ch]["positive_kwh"],full["net"][ch]["positive_kwh"])
                    self.assertEqual(result["buckets"][0]["channels"][ch]["negative_kwh"],full["net"][ch]["negative_kwh"])
    def test_power_soc_same_intervals(self):
        lo=datetime(2026,12,7)
        hi=lo+timedelta(minutes=15)
        def stream(value):
            return [(lo+timedelta(seconds=i),D(value)) for i in range(0,901,30)]
        sources={(d,ch):stream(d if ch=="pv" else 3) for d,ch in KEYS}
        r=build_history(sources,lo,hi,soc_streams={1:stream(71),2:stream(72)})
        self.assertEqual(len(r["buckets"]),3)
        for i,b in enumerate(r["buckets"]):
            self.assertEqual(b["start"],lo+timedelta(minutes=5*i))
            self.assertEqual(b["channels"]["pv"]["mean_kw"],D(3))
            self.assertEqual(b["aligned_values"],{"pv1":D(1),"pv2":D(2),"soc":D(71),"soc-other":D(72)})
    def test_soc_gap_does_not_erase_power(self):
        lo=datetime(2026,12,7)
        hi=lo+timedelta(minutes=5)
        points=[(lo+timedelta(seconds=i),D(2)) for i in range(0,301,30)]
        r=build_history({key:points for key in KEYS},lo,hi,soc_streams={})
        b=r["buckets"][0]
        self.assertEqual(b["state"],"full")
        self.assertIsNone(b["aligned_values"]["soc"])
        self.assertEqual(b["aligned_values"]["pv1"],D(2))
    def test_power_gap_and_invalid_soc_not_zero(self):
        lo=datetime(2026,12,7)
        hi=lo+timedelta(minutes=5)
        points=[(lo+timedelta(seconds=i),D(2)) for i in range(0,301,30)]
        sources={key:points for key in KEYS}
        sources[2,"grid"]=[]
        r=build_history(sources,lo,hi,soc_streams={1:[(t,D(101)) for t,v in points],2:points})
        b=r["buckets"][0]
        self.assertIsNone(b["aligned_values"]["pv1"])
        self.assertIsNone(b["aligned_values"]["soc"])
        self.assertEqual(b["aligned_values"]["soc-other"],D(2))
    @unittest.skipUnless(shutil.which("node"),"Node required")
    def test_client_multiday_grid_and_gap(self):
        model=Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone/static/rakurs-v7-model.js"
        code=r"""
const assert=require("node:assert/strict"),M=require(process.argv[1]);
const start=Date.parse("2026-12-01T00:00:00Z"),end=start+3*86400000;
let calls=0;
async function loader(a,b){
 calls++;
 const buckets=[];
 for(let t=Date.parse(a);t<Date.parse(b);t+=300000){
  const missing=buckets.length===1;
  buckets.push({start:new Date(t).toISOString(),end:new Date(t+300000).toISOString(),
  covered_seconds:missing?0:300,expected_seconds:300,state:missing?"missing":"full",
  channels:Object.fromEntries(["pv","load","grid","battery"].map(k=>[k,{mean_kw:missing?null:3}])),
  aligned_values:{pv1:missing?null:1,pv2:missing?null:2,soc:missing?null:71,"soc-other":72}});
 }
 return {scope:"common_eight_stream_history",method:"common_covered_linear_segments_signed_sum_before_direction_split_bracket_v2",estimated:true,aggregation_verified:false,physical_loss_verified:false,resolution:"common_bucket_mean",bucket_seconds:300,source_signature:"a".repeat(64),state:"estimated",first:a,last:b,buckets,aligned_axis:"interval_midpoint_utc_v1",soc_method:"bounded_interval_mean",aligned_channels:["pv1","pv2","pv","load","battery","grid","soc","soc-other"]};
}
(async()=>{
 const r=await M.loadAlignedHistory(loader,start,end);
 assert.equal(calls,3);
 for(const k of Object.keys(r))assert.deepEqual(r[k].map(p=>p.timestamp),r.pv1.map(p=>p.timestamp));
 assert.equal(r.pv1.length,864);
 assert.equal(r.pv1[1].number,null);
 assert.equal(r.soc[1].number,null);
 assert.equal(M.commonHistoryRows(r,"battery_soc").points[0].unit,"%");
 assert.equal(M.historyPoint({common:true,points:r.pv1},r.pv1[1].timestamp,()=>{throw Error("raw fallback")}),null);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(["node","-e",code,str(model)],cwd=model.parent,check=True,timeout=15)
if __name__=="__main__":
    unittest.main()
