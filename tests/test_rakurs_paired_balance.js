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
