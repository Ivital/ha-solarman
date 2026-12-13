"use strict";
const assert=require("node:assert/strict");
const {installedMppt,mpptAtCursor}=require("../deploy/rakurs/standalone/static/rakurs-v7-model.js");
const trackers=[[1,1,1],[1,2,1],[2,1,2],[2,2,0]].map(([slot,mppt,strings])=>({slot,mppt,strings}));
const topology={state:"configured",trackers};
assert.deepEqual([...installedMppt(topology)],["1-1","1-2","2-1"]);
assert.deepEqual([...installedMppt({...topology,trackers:trackers.map(t=>({...t,slot:3-t.slot}))})],
  ["2-1","2-2","1-1"]);
for(const invalid of [undefined,{}, {...topology,state:"missing"},{...topology,trackers:trackers.slice(1)},
  {...topology,trackers:[trackers[0],...trackers.slice(0,3)]},
  {...topology,trackers:trackers.map(t=>({...t,strings:"1"}))}])assert.equal(installedMppt(invalid),null);

const at="2026-12-13T11:18:01.000002Z",sample="2026-12-13T11:18:00.999999Z";
const device={slot_no:1,device_key:"D1"};
const values={};
for(const [k,unit,v] of [["power","кВт","0"],["voltage","В","321"],["current","А","0"]]){
  const key="pv2_"+k;
  values[key]={signal_key:key,unit,value_decimal:v,quality:"good",archive_evidence_state:"recorded",
    ingest_source:"rakurs_verified_decoder",observed_at_utc:sample,cursor_lag_us:3};
}
const frame={at,data_source:"mysql",frame_mode:"prior",devices:[{...device,values}]};
const read=f=>mpptAtCursor(f,device,2,at);
assert.equal(read(frame).power.value_decimal,"0");
for(const delta of [{cursor_lag_us:4},{observed_at_utc:"2026-12-13T11:18:00.999998Z",cursor_lag_us:4},
    {unit:"W"},{quality:"bad"},{signal_key:"pv1_power"},{archive_evidence_state:"unknown"},
    {ingest_source:"import"},{value_decimal:null},{value_decimal:""},{value_decimal:"-1"}]){
  const f=structuredClone(frame);
  Object.assign(f.devices[0].values.pv2_power,delta);
  assert.equal(read(f),null);
}
for(const [ts,lag,ok] of [["2026-12-13T11:16:31.000002Z",90000000,true],
    ["2026-12-13T11:16:31.000001Z",90000001,false],["2026-12-13T11:18:01.000003Z",-1,false]]){
  const f=structuredClone(frame);
  Object.values(f.devices[0].values).forEach(v=>Object.assign(v,{observed_at_utc:ts,cursor_lag_us:lag}));
  assert.equal(!!read(f),ok);
}
assert.equal(read({...frame,devices:[...frame.devices,{slot_no:1,device_key:"other"}]}),null);
assert.equal(read({...frame,at:sample}),null);
assert.equal(mpptAtCursor(frame,device,1,at),null);
console.log("V173_MPPT_PASSPORT_AND_CURSOR=PASS");
