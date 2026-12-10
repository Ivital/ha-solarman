"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const w={};const ctx={window:w};
for(const name of ["rakurs-v7-model.js","rakurs-equipment-routes.js"])
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static",name),"utf8"),ctx);
const current=w.RakursEquipmentRoutes.sharedLiveReports,now=Date.parse("2026-12-06T17:09:25Z");
const first=new Date(now-4000).toISOString(),at=new Date(now-1000).toISOString();
function pair(){
  const p={state:"available",wire_verified:true,aggregation_verified:false,physical_loss_verified:false,
    batch_id:"v96p_"+"a".repeat(32),device_keys:["deye_inverter_1","deye_inverter_2"],frame_ids:[1,2,3,4,5,6,7,8],
    first_at:first,at,span_seconds:3,battery_bms_skew_seconds:.8,
    pair_skew_seconds:{battery:.4,bms:.4,ac:.4,load:.4},
    provisional_balance:{state:"available",estimated:true,physical_verified:false,source_count:2,
      method:"paired_physical_branch_sum_hypothesis",grid_source:"native_grid_report",first_at:first,at,span_seconds:3,
      totals:{pv_power:0,battery_power:2.5,grid_power:0,load_power:2.4},
      incoming:2.5,outgoing:2.4,residual:.1,threshold:.2},
    battery:{state:"available",current_a:"48",local:[{device_id:1,current_a:"24.2"},{device_id:2,current_a:"23.8"}]}};
  installEvidence(p);
  return [1,2].map(n=>({slot_no:n,device_key:"deye_inverter_"+n,paired_snapshot:p,values:{battery_power:{value_decimal:1.25}}}));
}
function installEvidence(p){
  const wide=p.capture_layout==="wide_v100";
  const rows=[{pv_power:0,load_power:1200,battery_power:1250,grid_power:0,battery_soc:80,battery_current:24.2},
              {pv_power:0,load_power:1200,battery_power:1250,grid_power:0,battery_soc:81,battery_current:23.8}];
  const keys={pv_power:"p3_0220",load_power:"p3_0211",battery_power:"p3_0156",grid_power:"p3_0168",battery_soc:"p3_0155",battery_current:"p3_0160"};
  p.devices=rows.map((row,i)=>({device_id:i+1,fields:Object.fromEntries(Object.entries(row).map(([key,value])=>{
    const offset=wide?0:key==="load_power"?6:["pv_power","grid_power"].includes(key)?4:0;
    return [keys[key],{value,unit:key==="battery_soc"?"%":key==="battery_current"?"A":"W",signal_key:key,
      observed_at_utc:i?p.provisional_balance.at:p.first_at,frame_id:p.frame_ids[offset+i],mapping_revision:"a".repeat(64)}];
  }))}));
}
const get=(d,active=true,t=now)=>current(d,active,t,w.RakursV7Model);
let d=pair(),r=get(d);
assert.equal(r.battery_power.value_decimal,2.5);
assert.equal(r.battery_current.value_decimal,48);
assert.equal(r.grid_power.value_decimal,0);
assert.equal(r.load_power.value_decimal,2.4);
assert.equal(r.battery_power.aggregation_verified,false);
assert.equal(r.battery_power.paired_estimate,true);
assert.equal(r.battery_soc.value_decimal,80);
assert.equal(r.battery_soc.master_pair_report,true);
assert.equal(r.battery_power.observed_at_utc,null);
assert.equal(Date.parse(r.battery_power.coordinate_at_utc),Date.parse(first));
assert.equal(d[0].values.battery_power.value_decimal,1.25);
assert.equal(get([...d].reverse()).load_power.value_decimal,2.4);
assert.equal(Object.keys(get(d,false)).length,0);
assert.equal(Object.keys(get(d,true,now+121000)).length,0);
assert.equal(Object.keys(get([d[0]])).length,0);
d[1].telemetry_error=true;assert.equal(Object.keys(get(d)).length,0);
d=pair();d[1].paired_snapshot=null;assert.equal(Object.keys(get(d)).length,0);
d=pair();d[0].paired_snapshot.provisional_balance.residual=0;assert.equal(Object.keys(get(d)).length,0);
d=pair();d[0].paired_snapshot.battery.current_a=47;assert.equal(get(d).battery_current,undefined);
d=pair();d[0].paired_snapshot.battery.local[1].current_a=null;assert.equal(get(d).battery_current,undefined);
d=pair();d[0].paired_snapshot.battery.state="missing";assert.equal(get(d).battery_current,undefined);
const reference=w.RakursEquipmentRoutes.sharedReferenceDevice;
const custom=[{slot_no:2,device_key:"integration_deye_2"},{slot_no:1,device_key:"integration_deye_1"}];
assert.equal(reference(custom).device_key,"integration_deye_1");
assert.equal(reference([custom[0]]),null);
assert.equal(reference([custom[1],{slot_no:1,device_key:"other"}]),null);
assert.equal(reference([custom[1],{slot_no:2,device_key:custom[1].device_key}]),null);
assert.equal(reference([{slot_no:1,device_key:""}]),null);
console.log("SHARED_LIVE_REPORTS=PASS");

// Current production V100 format. All three shared equipment cards must
// use the same verified core, not the later BMS frame or one Deye alone.
d=pair();const wide=d[0].paired_snapshot,core=new Date(now-3500).toISOString();
Object.assign(wide,{batch_id:"v100p_"+"c".repeat(32),capture_layout:"wide_v100",frame_ids:[1,2,3,4],core_span_seconds:.5,battery_bms_skew_seconds:2.5,pair_skew_seconds:{battery:.5,bms:.5,ac:.5,load:.5}});
Object.assign(wide.provisional_balance,{at:core,span_seconds:.5});
installEvidence(wide);
r=get(d);assert.equal(r.battery_power.value_decimal,2.5);assert.equal(r.battery_current.value_decimal,48);assert.equal(r.grid_power.value_decimal,0);assert.equal(r.load_power.value_decimal,2.4);
for(const key of ["battery_power","grid_power","load_power","battery_current"]){
  assert.equal(r[key].observed_at_utc,null);
  assert.equal(Date.parse(r[key].coordinate_at_utc),Date.parse(first));
  assert.equal(Date.parse(r[key].sample_times_utc[0]),Date.parse(first));
  assert.equal(Date.parse(r[key].sample_times_utc[1]),Date.parse(core));
}
delete wide.devices[0].fields.p3_0160;
assert.equal(get(d).battery_current,undefined);
assert.equal(get(d).battery_power.value_decimal,2.5);
installEvidence(wide);
delete wide.devices[1].fields.p3_0211;
assert.equal(Object.keys(get(d)).length,0);
installEvidence(wide);
wide.frame_ids.pop();assert.equal(Object.keys(get(d)).length,0);
console.log("RAKURS_V105_WIDE_EQUIPMENT_CARDS=PASS");
