"""Pure browser model contract tested with Node when available."""
import shutil
import subprocess
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]
STATIC=ROOT/"deploy/rakurs/standalone/static"

@unittest.skipUnless(shutil.which("node"),"Node unavailable")
class PairedHistoryClientTest(unittest.TestCase):
    def test_single_batch_axis_gaps_and_provenance(self):
        code=r'''
const assert=require("node:assert/strict");
const M=require(process.argv[1]);
const P=require(process.argv[2]);
const start=Date.parse("2026-12-07T12:00:00Z"),end=start+600000;
const stamp=ms=>new Date(start+ms).toISOString();
const fields=(i)=>Object.fromEntries(Object.entries({pv_power:1000*i,load_power:2000*i,grid_power:-500*i,battery_power:250*i,battery_soc:70+i}).map(([k,value])=>[k,{value,unit:k==="battery_soc"?"%":"W",observed_at_utc:stamp(i*100),frame_id:i,mapping_revision:"a".repeat(64)}]));
const point={batch_id:"v100p_"+"b".repeat(32),at:stamp(0),last_at:stamp(600),state:"available",capture_layout:"wide_v100",wire_verified:true,estimated:true,aggregation_verified:false,frame_ids:[1,2,3,4],devices:[{device_id:1,channels:fields(1)},{device_id:2,channels:fields(2)}],totals:{pv_power:3,load_power:6,grid_power:-1.5,battery_power:.75}};
const gap={batch_id:"v100p_"+"c".repeat(32),at:stamp(12000),state:"incomplete_batch",devices:[],totals:null,aggregation_verified:false};
const report={scope:"physical_paired_history",method:"physical_batch_v1",time_axis:"first_request_utc",aggregation_verified:false,physical_loss_verified:false,estimated:true,state:"available",start:stamp(0),end:stamp(600000),points:[point,gap],complete_points:1,excluded_batches:1};
(async()=>{
 const r=await M.loadPairedHistory(async()=>report,start,end);
 for(const k of Object.keys(r.series))assert.equal(r.series[k][0].timestamp,M.historyStamp(stamp(0)));
 const pair=M.archivePairAt(r,stamp(0));
 assert.equal(pair.batchId,point.batch_id);
 assert.equal(M.archivePairAt(r,stamp(12000)),null);
 assert.equal(M.archivePairAt(r,stamp(0),"prior"),null);
 assert.equal(M.archivePairAt(r,stamp(600),"prior"),pair);
 assert.equal(M.archivePairAt(r,stamp(11999),"prior"),pair);
 assert.equal(M.archivePairAt(r,stamp(12000),"prior"),null);
 assert.equal(M.archivePairAt(r,stamp(13000),"prior"),null);
 assert.equal(M.archivePairAt({...r,archivePairs:[pair]},stamp(15001),"prior"),null);
 assert.equal(M.archivePairAt({...r,archivePairs:[{...pair}]},stamp(0)),null);
 assert.equal(M.archivePairValues(pair,1).pv_power.value_decimal,1);
 assert.equal(M.archivePairValues(pair,2).pv_power.observed_at_utc,M.historyStamp(stamp(200)));
 assert.equal(M.archivePairValues(null,1),null);
 const ab=M.archivePairBalance(pair);
 assert.equal(ab.state,"available");assert.equal(ab.archive,true);
 assert.equal(ab.physical_verified,false);assert.equal(ab.totals.load_power,6);
 assert.equal(ab.residual,-3.75);
 assert.equal(M.archivePairBalance({...pair}).state,"missing");
 const devices=[1,2].map(slot=>({slot_no:slot,device_key:"deye_inverter_"+slot,kind:"inverter",values:M.archivePairValues(pair,slot)}));
 const snapshot=M.snapshot({devices,archivePair:pair,archivePairRequested:true,now:start});
 assert.equal(snapshot.archive_pair,pair);
 assert.equal(snapshot.data_state,"archive");assert.equal(snapshot.system_verified,false);
 assert.equal(snapshot.reports.load_power.comparison.status,"paired");
 assert.equal(snapshot.reports.load_power.reading.report_only,true);
 assert.equal(snapshot.reports.load_power.conflict,false);
 assert.equal(snapshot.warnings.length,0);
 // The diagram and KPI reading use exactly the signed chart total, but
 // independent branch reports and original measured timestamps survive.
 for(const key of ["load_power","battery_power","grid_power"]){
  const reading=M.overviewReading(snapshot,key),rows=M.pairedHistoryRows(r,key);
  assert.equal(reading.number,rows.points[0].value_decimal);
  assert.equal(reading.scope,"paired_archive_estimate");
  assert.equal(reading.observed_at_utc,null);
  assert.equal(reading.coordinate_at_utc,pair.at);
  assert.equal(reading.register_verified,false);
  assert.equal(reading.physical_source,false);
  assert.equal(reading.estimated,true);
  assert.deepEqual(reading.sample_times_utc,[M.historyStamp(stamp(100)),M.historyStamp(stamp(200))]);
  assert.equal(snapshot.reports[key].reading.number,point.devices[0].channels[key].value/1000);
  assert.equal(M.overviewFlow(snapshot,key).direction,"unknown");
  assert.match(M.overviewFlow(snapshot,key).label,/сума звітів/);
 }
 assert.equal(M.overviewReading(snapshot,"grid_power").number,-1.5);
 assert.equal(M.overviewReading(snapshot,"battery_soc").number,71);
 const unpaired=M.snapshot({devices,now:start});
 assert.strictEqual(M.overviewReading(unpaired,"grid_power"),unpaired.reports.grid_power.reading);
 assert.equal(M.overviewReading(unpaired,"grid_power").number,-.5);
 assert.equal(M.overviewFlow(unpaired,"grid_power").label,M.reportedFlow(unpaired,"grid_power").label);
 const mixed=M.snapshot({devices:[devices[0],{...devices[1],values:{...devices[1].values,pv_power:{...devices[1].values.pv_power}}}],archivePair:pair,now:start});
 assert.equal(mixed.archive_pair,null);assert.equal(mixed.reports.load_power.comparison.status,"unaligned");
 const read=await M.loadArchivePair(async(a,b)=>({...report,start:a,end:b,points:[point],complete_points:1,excluded_batches:0}),stamp(900));
 assert.equal(read.batchId,pair.batchId);
 assert.equal(r.series.pv1[0].number,1);
 assert.equal(r.series.pv2[0].number,2);
 assert.equal(r.series.soc[0].number,71);
 assert.equal(r.series.grid[0].number,-1.5);
 assert.equal(r.series.pv[1].number,null);
 assert.equal(M.historyPoint({paired:true,points:r.series.pv},stamp(12000),()=>{throw Error("prior lookup");}),null);
 assert.equal(M.historyPoint({paired:true,points:r.series.pv},stamp(5000),()=>{throw Error("prior lookup");}),null);
 const rows=M.pairedHistoryRows(r,"grid_power");
 assert.equal(rows.points[0].sample_times_utc[1],M.historyStamp(stamp(200)));
 assert.equal(rows.points[0].source_kind,"physical_batch_coordinate");
 const csv=P.seriesCSV([{label:"grid",key:"grid_power",points:rows.points}],"кВт");
 assert(csv.includes("coordinate_utc")&&csv.includes("batch_id")&&csv.includes("sample_times_utc"));
 await assert.rejects(()=>M.loadPairedHistory(async()=>({...report,points:[{...point,totals:{...point.totals,pv_power:99}},gap]}),start,end));
 await assert.rejects(()=>M.loadPairedHistory(async()=>({...report,points:[point,{...gap,totals:{}}]}),start,end));
 const boundary={...gap,batch_id:"v100p_"+"d".repeat(32),at:stamp(-500),state:"boundary_incomplete"};
 const bounded=await M.loadPairedHistory(async()=>({...report,points:[boundary,point,gap],excluded_batches:2}),start,end);
 assert.equal(bounded.series.pv.length,2);
 const empty=await M.loadPairedHistory(async()=>({...report,state:"unavailable",points:[],complete_points:0,excluded_batches:0}),start,end);
 assert(empty.empty);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
        subprocess.run(["node","-e",code,str(STATIC/"rakurs-v7-model.js"),str(STATIC/"rakurs-product-charts.js")],check=True,timeout=10)

if __name__=="__main__":
    unittest.main()
