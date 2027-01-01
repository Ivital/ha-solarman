"use strict";
const assert=require("node:assert/strict");
const M=require("../deploy/rakurs/standalone/static/rakurs-v7-model.js");
const first="2026-12-06T11:24:09.218238Z",last="2026-12-06T11:24:12.009260Z";
const now=Date.parse(last)+1000;
function fixture(){
  return {state:"available",batch_id:"v96p_"+"a".repeat(32),
    wire_verified:true,aggregation_verified:false,physical_loss_verified:false,
    device_keys:["deye_inverter_1","deye_inverter_2"],frame_ids:[1,2,3,4,5,6,7,8],
    first_at:first,at:last,span_seconds:2.791022,battery_bms_skew_seconds:.8,
    pair_skew_seconds:{battery:.499786,bms:.255496,ac:.478633,load:.254758},
    provisional_balance:{state:"available",estimated:true,physical_verified:false,
      method:"paired_physical_branch_sum_hypothesis",grid_source:"native_grid_report",source_count:2,
      first_at:first,at:last,span_seconds:2.791022,
      totals:{pv_power:"3.186",battery_power:"-.106",load_power:"2.874",grid_power:".098"},
      incoming:"3.284",outgoing:"2.98",residual:".304",threshold:".2",review:true}};
}
function snap(p=fixture(),clock=now){
  return {paired_mode:true,paired_snapshot:p,now_utc_ms:clock,data_state:"live",
    devices:[1,2].map(n=>({device_key:"deye_inverter_"+n,slot_no:n}))};
}
let out=M.pairedBalance(snap());
assert.equal(out.state,"available");
assert.equal(out.estimated,true);
assert.equal(out.physical_verified,false);
assert.equal(out.paired,true);
assert.ok(Math.abs(out.residual-.304)<1e-10);
assert.equal(out.review,true);
for(const edit of [
  p=>p.state="incomplete_batch",p=>p.wire_verified=false,p=>p.aggregation_verified=true,
  p=>p.physical_loss_verified=true,p=>p.device_keys.reverse(),p=>p.frame_ids[0]=2,
  p=>p.provisional_balance.state="unavailable",p=>p.provisional_balance.incoming=42,
  p=>p.provisional_balance.physical_verified=true,p=>p.provisional_balance.totals.pv_power=null,
  p=>p.provisional_balance.grid_source="unknown",p=>p.pair_skew_seconds.ac=2.1,
  p=>p.span_seconds=5.1,p=>p.provisional_balance.at=first
]){
  const p=fixture();edit(p);
  assert.notEqual(M.pairedBalance(snap(p)).state,"available");
}
assert.notEqual(M.pairedBalance(snap(null)).state,"available");
assert.notEqual(M.pairedBalance(snap(fixture(),Date.parse(first)+120001)).state,"available");
assert.notEqual(M.pairedBalance(snap(fixture(),Date.parse(last)-1)).state,"available");
assert.notEqual(M.pairedBalance({...snap(),data_state:"archive"}).state,"available");
assert.notEqual(M.pairedBalance({...snap(),devices:[{device_key:"deye_inverter_1"}]}).state,"available");
const p=fixture(),devices=[1,2].map(n=>({device_key:"deye_inverter_"+n,slot_no:n,paired_snapshot:p}));
let view=M.snapshot({devices,now});
assert.equal(view.paired_mode,true);
assert.equal(view.paired_snapshot,p);
view=M.snapshot({devices:[devices[0],{...devices[1],paired_snapshot:fixture()}],now});
assert.equal(view.paired_snapshot,null);
view=M.snapshot({devices:devices.map(({paired_snapshot,...d})=>d),now});
assert.equal(view.paired_mode,false);
console.log("V96.6 paired balance validation and archive isolation PASS");

// V100 four-frame batch: core power has a different timestamp than BMS tail.
function wideFixture(){
 const p=fixture(),core="2026-12-06T11:24:09.718238Z";
 return {...p,batch_id:"v100p_"+"b".repeat(32),capture_layout:"wide_v100",frame_ids:[1,2,3,4],
  core_span_seconds:.5,battery_bms_skew_seconds:2.5,pair_skew_seconds:{battery:.5,ac:.5,load:.5,bms:.291022},
  provisional_balance:{...p.provisional_balance,at:core,span_seconds:.5}};
}
const wide=wideFixture(),w=M.pairedBalance(snap(wide));
assert.equal(w.state,"available");assert.equal(w.at,wide.provisional_balance.at);assert.equal(w.span_seconds,.5);
for(const edit of [p=>p.frame_ids.push(5),p=>p.capture_layout="legacy_v96",p=>p.core_span_seconds=2.1,p=>p.provisional_balance.at=p.at,p=>p.pair_skew_seconds.load=.6,p=>p.battery_bms_skew_seconds=.1,p=>p.wire_verified=false,p=>p.provisional_balance.totals.grid_power=null]){
 const p=wideFixture();edit(p);assert.notEqual(M.pairedBalance(snap(p)).state,"available");
}
console.log("RAKURS_V105_WIDE_LIVE_VALIDATION=PASS");

function fullWideFixture(){
 const p=wideFixture(),b=p.provisional_balance;
 const vals=[{pv_power:1500,load_power:1400,battery_power:-50,grid_power:50,battery_soc:80},
 {pv_power:1686,load_power:1474,battery_power:-56,grid_power:48,battery_soc:81}];
 const map={pv_power:"p3_0220",load_power:"p3_0211",battery_power:"p3_0156",grid_power:"p3_0168",battery_soc:"p3_0155"};
 p.devices=vals.map((row,i)=>({device_id:i+1,fields:Object.fromEntries(Object.entries(row).map(([k,value])=>[map[k],{value,unit:k==="battery_soc"?"%":"W",signal_key:k,observed_at_utc:i?b.at:p.first_at,frame_id:i+1,mapping_revision:"a".repeat(64)}]))}));
 return p;
}
function liveView(p=fullWideFixture(),clock=now,active=true){
 const devices=[1,2].map(n=>({device_key:"deye_inverter_"+n,slot_no:n,kind:"inverter",paired_snapshot:p,
  values:Object.fromEntries(["pv_power","load_power","battery_power","grid_power","battery_soc"].map(k=>[k,{value_decimal:k==="battery_soc"?77:9,unit:k==="battery_soc"?"%":"кВт",observed_at_utc:last,quality:"good",ingest_source:"rakurs_verified_decoder",register_verified:true,report_only:k!=="pv_power"&&k!=="battery_soc"}]))}));
 return M.snapshot({devices,status:{collector_active:active},now:clock});
}
const live=liveView();
assert.ok(live.live_pair);
assert.equal(live.data_state,"live");
assert.equal(live.system_verified,false);
assert.equal(live.warnings.length,0);
assert.equal(live.latest_devices[0].values.load_power.value_decimal,9);
assert.equal(live.reports.load_power.reports[0].number,1.4);
assert.equal(live.sources[1].reading.number,1.686);
assert.equal(live.reports.battery_soc.reading.number,80);
assert.equal(live.reports.battery_soc.reports[1].number,81);
for(const key of ["load_power","battery_power","grid_power"]){
 const r=M.overviewReading(live,key);
 assert.equal(r.number,M.pairedBalance(live).totals[key]);
 assert.equal(r.scope,"paired_live_estimate");
 assert.equal(r.observed_at_utc,null);
 assert.equal(r.register_verified,false);
 assert.equal(r.estimated,true);
 assert.equal(live.reports[key].comparison.status,"paired");
 assert.deepEqual(r.sample_times_utc,[first,fullWideFixture().provisional_balance.at]);
}
assert.equal(M.overviewFlow(live,"battery_power").direction,"forward");
assert.equal(M.overviewFlow(live,"grid_power").direction,"reverse");
assert.equal(M.overviewFlow(live,"load_power").direction,"forward");
for(const edit of [p=>delete p.devices[0].fields.p3_0155,p=>p.devices[1].fields.p3_0211.value=999,p=>p.devices[0].fields.p3_0220.frame_id=2,p=>p.devices[0].fields.p3_0168.mapping_revision="bad",p=>p.devices[1].fields.p3_0155.value=101,p=>p.state="incomplete_batch"]){
 const p=fullWideFixture();edit(p);const invalid=liveView(p);
 assert.equal(invalid.live_pair,null);
 assert.notEqual(M.overviewReading(invalid,"load_power").scope,"paired_live_estimate");
}
assert.equal(liveView(fullWideFixture(),Date.parse(first)+120002).live_pair,null);
assert.equal(liveView(fullWideFixture(),now,false).live_pair,null);
console.log("RAKURS_V114_LIVE_PAIR_OVERVIEW=PASS");

function genFixture(){
 const p=fullWideFixture(),b=p.provisional_balance;
 const gen={value:1000,unit:"W",frame_id:1,observed_at_utc:first,mapping_revision:"a".repeat(64)};
 p.devices[0].fields.p3_0219=gen;
 p.devices[1].fields.p3_0219={...gen,value:9000,frame_id:2,observed_at_utc:b.at};
 p.topology_balance={state:"available",method:"paired_master_gen_grid_hypotheses_v1",estimated:true,
  physical_verified:false,sign_verified:false,generator_source:"master_only",first_at:first,at:b.at,span_seconds:b.span_seconds,
  scenarios:{native:{state:"available",grid_source:"native_branch_sum",totals:{...b.totals,generator_power:1},
   incoming:4.284,outgoing:2.98,residual:1.304,threshold:.2142}}};
 return p;
}
const genLive=genFixture();
assert.equal(M.topologyBalance(snap(genLive)).state,"available");
assert.equal(M.topologyBalance(snap(genLive)).totals.generator_power,1);
for(const edit of [p=>delete p.devices[0].fields.p3_0219,p=>p.devices[0].fields.p3_0219.frame_id=2,
 p=>p.devices[0].fields.p3_0219.observed_at_utc=p.provisional_balance.at,p=>p.topology_balance.scenarios.native.incoming=99,
 p=>p.topology_balance.scenarios.native.totals.generator_power=9,p=>delete p.topology_balance]){
 const p=genFixture();edit(p);
 assert.equal(M.topologyBalance(snap(p)).state,"missing");
 assert.equal(M.pairedBalance(snap(p)).state,"available");
}
(async()=>{
 const p=genFixture(),lo=Date.parse(first)-1000,hi=Date.parse(last)+1000;
 const channels=p.devices.map(d=>({device_id:d.device_id,channels:Object.fromEntries(
  Object.values(d.fields).filter(f=>["pv_power","load_power","grid_power","battery_power","battery_soc"].includes(f.signal_key)).map(f=>[f.signal_key,f]))}));
 const report={scope:"physical_paired_history",method:"physical_batch_v1",time_axis:"first_request_utc",
 aggregation_verified:false,physical_loss_verified:false,estimated:true,state:"available",start:new Date(lo).toISOString(),
 end:new Date(hi).toISOString(),complete_points:1,excluded_batches:0,points:[{batch_id:p.batch_id,at:first,last_at:last,
 state:"available",capture_layout:p.capture_layout,wire_verified:true,estimated:true,aggregation_verified:false,
 devices:channels,frame_ids:p.frame_ids,totals:p.provisional_balance.totals,generator_power_master:p.devices[0].fields.p3_0219}]};
 let parsed=await M.loadPairedHistory(async()=>report,lo,hi);
 assert.equal(M.archiveTopologyBalance(parsed.archivePairs[0]).totals.generator_power,1);
 delete report.points[0].generator_power_master;
 parsed=await M.loadPairedHistory(async()=>report,lo,hi);
 assert.equal(M.archivePairBalance(parsed.archivePairs[0]).state,"available");
 assert.equal(M.archiveTopologyBalance(parsed.archivePairs[0]).state,"missing");
 console.log("RAKURS_V164_7_MASTER_GEN_BALANCE=PASS");
 // Archived p3_0195: both devices, this batch's frames, inside its span.
 assert.equal(M.archivePairLosses(parsed.archivePairs[0]),null);
 const rev="c".repeat(64),lossRow=(i,v)=>({value:v,unit:"W",frame_id:p.frame_ids[i],observed_at_utc:i?last:first,mapping_revision:rev});
 report.points[0].inverter_losses=[lossRow(0,166),lossRow(1,151)];
 parsed=await M.loadPairedHistory(async()=>report,lo,hi);
 const archived=M.archivePairLosses(parsed.archivePairs[0]);
 assert.ok(Math.abs(archived.kw-.317)<1e-9);
 assert.deepEqual([...archived.parts],[.166,.151]);
 assert.equal(M.archivePairLosses({...parsed.archivePairs[0]}),null);
 for(const edit of [l=>l[1]=null,l=>l[0].frame_id=999,l=>l[0].unit="kW",l=>l[1].observed_at_utc="2020-01-01T00:00:00Z",l=>l.pop()]){
  const copy=structuredClone(report);edit(copy.points[0].inverter_losses);
  const again=await M.loadPairedHistory(async()=>copy,lo,hi);
  assert.equal(again.archivePairs[0].state,"available");
  assert.equal(M.archivePairLosses(again.archivePairs[0]),null);
 }
 console.log("RAKURS_ARCHIVE_PAIR_LOSSES=PASS");
})().catch(e=>{console.error(e);process.exitCode=1});

// A newer independent MPPT row must not leak into the paired diagram.
{
 const p=fullWideFixture(),f=p.devices[0].fields,base=f.p3_0220;
 f.p3_0221={...base,value:"0",signal_key:"pv1_power"};
 f.p3_0225={...base,value:"315.5",unit:"V",signal_key:"pv1_voltage"};
 f.p3_0226={...base,value:"2.3",unit:"A",signal_key:"pv1_current"};
 f.p3_0222={...base,value:"1250",signal_key:"pv2_power"};
 const devices=liveView(p).latest_devices;
 devices[0].values.pv1_power={value_decimal:9,observed_at_utc:last};
 const take=()=>M.snapshot({devices,status:{collector_active:true},now}).sources[0].device.values;
 assert.equal(take().pv1_power.value_decimal,0);
 assert.equal(take().pv2_power.value_decimal,1.25);
 assert.equal(take().pv1_voltage.value_decimal,315.5);
 assert.equal(take().pv1_current.value_decimal,2.3);
 assert.equal(take().pv1_power.observed_at_utc,first);
 assert.equal(devices[0].values.pv1_power.value_decimal,9);
 for(const edit of [{frame_id:2},{observed_at_utc:last},{unit:"kW"},{value:null},{value:-10},{mapping_revision:""}]){
   f.p3_0221={...base,...edit};
   assert.equal(take().pv1_power,null);
 }
 delete f.p3_0221;
 assert.equal(take().pv1_power,null);
}

// Shared runtime uses signed net discharge, not either branch or a later SOC.
function batteryPair(w1=2500,w2=-500){
 const p=fullWideFixture(),b=p.provisional_balance;
 const kw=(w1+w2)/1000;
 b.totals.battery_power=kw;
 b.incoming=3.284+Math.max(0,kw);b.outgoing=2.874+Math.max(0,-kw);
 b.residual=b.incoming-b.outgoing;b.threshold=Math.max(.2,.05*Math.max(b.incoming,b.outgoing));
 p.devices.forEach((d,i)=>{
   const f=d.fields,watts=i?w2:w1;
   f.p3_0156.value=watts;
   f.p3_0154={...f.p3_0156,unit:"V",value:50};
   f.p3_0160={...f.p3_0156,unit:"A",value:watts/50};
 });
 for(const [id,unit,value] of [["0118","V",52],["0115","A",0],["0116","A",100],["0119","A",41]]){
   p.devices[0].fields["p3_"+id]={unit,value,frame_id:3,observed_at_utc:"2026-12-06T11:24:11.718238Z",mapping_revision:"b".repeat(64)};
 }
 return p;
}
{
 const estimate=(p,capacity=20,reserve=20,time=now)=>M.batteryEstimate({battery_soc:{value_decimal:90,unit:"%"}},capacity,reserve,liveView(p),time);
 const both=batteryPair(),result=estimate(both);
 assert.equal(result.energyKwh,12);assert.equal(result.hours,6);assert.equal(result.powerKw,2);
 assert.equal(estimate(both,20,80).hours,0);
 assert.equal(estimate(both,20,0).hours,8);
 assert.equal(estimate(batteryPair(-500,500)).state,"idle");
 assert.equal(estimate(batteryPair(-501,500)).hours,null);
 assert.equal(estimate(both,20,20,Date.parse(first)+120001).hours,null);
 for(const edit of [p=>p.devices[0].fields.p3_0156.frame_id=8,p=>p.devices[1].fields.p3_0156.value=0,
     p=>delete p.devices[1].fields.p3_0156,p=>p.devices[0].fields.p3_0155.observed_at_utc=last]){
   const p=batteryPair();edit(p);assert.equal(estimate(p).hours,null);
 }
 assert.equal(M.batteryEstimate({},20,20,liveView(both,now,false),now).hours,null);
 assert.deepEqual(M.batteryEvidence(liveView(both),now),{charge:0,discharge:5.2,current:40,bmsCurrent:41,residuals:[0,0]});
 both.devices[0].fields.p3_0115.observed_at_utc=last;
 both.devices[1].fields.p3_0160.frame_id=1;
 both.devices[0].fields.p3_0119.value=-1;
 assert.deepEqual(M.batteryEvidence(liveView(both),now),{charge:null,discharge:5.2,current:null,bmsCurrent:null,residuals:null});
}
console.log("V166_BATTERY_RUNTIME_AND_BMS=PASS");

// Deye 2 reports 9 kW GEN. Only Deye 1's 1 kW input belongs to live balance.
function pairedSite(){
 const p=genFixture();
 for(const [i,v] of [[0,[700,0,700]],[1,[300,500,674]]]){
   const f=p.devices[i].fields;
   v.forEach((value,j)=>f["p3_0"+(208+j)]={...f.p3_0211,value});
 }
 const f=p.devices[0].fields;
 f.p3_0179={...f.p3_0211,value:-100};
 p.topology_balance.scenarios.master_ct={state:"available",grid_source:"master_external_ct",
   totals:{...p.topology_balance.scenarios.native.totals,grid_power:-.1},incoming:4.186,outgoing:3.08,residual:1.106};
 return p;
}
{
 const site=p=>M.siteDiagnostics(liveView(p),now);
 const a=site(pairedSite());
 assert.deepEqual(a.office.phases,[1,.5,1.374]);
 assert.ok(Math.abs(a.office.residual)<1e-9);
 assert.equal(a.genKw,1);
 assert.equal(a.ctKw,-.1);
 assert.ok(Math.abs(a.nativeResidual-1.304)<1e-9&&Math.abs(a.ctResidual-1.106)<1e-9);
 const p=pairedSite();
 p.devices[1].fields.p3_0208.observed_at_utc="2026-12-06T11:24:09.718239Z";
 assert.equal(site(p).office,null);
 p.topology_balance.scenarios.master_ct.residual=1.304;
 assert.equal(site(p).ctResidual,null);
 p.devices[0].fields.p3_0179.frame_id=2;
 assert.equal(site(p).ctKw,null);
 delete p.devices[0].fields.p3_0219;
 assert.equal(site(p).genKw,null);
 assert.equal(site(p).nativeResidual,null);
 assert.equal(M.siteDiagnostics(liveView(p),now+121000),null);
}
console.log("RAKURS_V166_SITE_OFFICE_GRID_CT_GEN=PASS");

// p3_0195 from the two first frames of the same batch; any mismatch hides it.
{
  const rev="b".repeat(64);
  const p=fixture();
  p.devices=[{device_id:1,fields:{p3_0195:{value:"89",unit:"W",frame_id:1,observed_at_utc:first,mapping_revision:rev}}},
             {device_id:2,fields:{p3_0195:{value:"124",unit:"W",frame_id:2,observed_at_utc:"2026-12-06T11:24:09.718024Z",mapping_revision:rev}}}];
  const loss=M.pairedLosses(snap(p));
  assert.ok(Math.abs(loss.kw-.213)<1e-9);
  assert.deepEqual([...loss.parts],[.089,.124]);
  const wrongFrame=structuredClone(p);wrongFrame.devices[1].fields.p3_0195.frame_id=4;
  assert.equal(M.pairedLosses(snap(wrongFrame)),null);
  const missing=structuredClone(p);delete missing.devices[0].fields.p3_0195;
  assert.equal(M.pairedLosses(snap(missing)),null);
  const outside=structuredClone(p);outside.devices[0].fields.p3_0195.observed_at_utc="2026-12-06T11:20:00Z";
  assert.equal(M.pairedLosses(snap(outside)),null);
  const kw=structuredClone(p);kw.devices[0].fields.p3_0195.unit="kW";
  assert.equal(M.pairedLosses(snap(kw)),null);
}
