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
