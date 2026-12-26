"use strict";
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm"),assert=require("node:assert/strict");
const win={localStorage:{getItem:()=>null,setItem(){}},matchMedia:()=>({matches:false,addEventListener(){},addListener(){}})};
const context={window:win,document:{},navigator:{},console};vm.createContext(context);
const read=f=>fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static",f),"utf8");
vm.runInContext(read("rakurs-v7-model.js"),context);
vm.runInContext(read("rakurs-v7.js"),context);
const V7=win.RakursV7;
assert.ok(V7&&typeof V7.centralStatus==="function","centralStatus is exported");
const sample=raw=>({metadata_report:true,quality:"good",ingest_source:"rakurs_verified_decoder",freshness_state:"online",raw_value:raw});
const device=(n,fault,alarm,status)=>({device_key:"deye_inverter_"+n,values:{
  ...(fault===undefined?{}:{inverter_fault:sample(fault)}),...(alarm===undefined?{}:{inverter_alarm:sample(alarm)}),
  ...(status===undefined?{}:{inverter_status:sample(status)})}});
const F0="0x0000000000000000",A0="0x00000000",N="Код: 2";
const status=(...d)=>V7.centralStatus({devices:d});
// Normal only when both masks are clear and both devices report state Normal.
let r=status(device(1,F0,A0,N),device(2,F0,A0,N));assert.deepEqual([r.state,r.text],["on","ON"]);
// Missing device state or missing alarm mask is never read as normal.
r=status(device(1,F0,A0),device(2,F0,A0));assert.deepEqual([r.state,r.text],["unknown","—"]);
r=status(device(1,F0,undefined,N),device(2,F0,A0,N));assert.deepEqual([r.state,r.text],["unknown","—"]);
// Standby / self-check are shown as such, not as ON.
r=status(device(1,F0,A0,"Код: 0"),device(2,F0,A0,N));assert.deepEqual([r.state,r.text],["unknown","STB"]);
r=status(device(1,F0,A0,"Код: 1"),device(2,F0,A0,N));assert.equal(r.text,"CHK");
// Fault > alarm; the recorded 2026-12-08 alarm (mask bit 31, state 3).
r=status(device(1,F0,"0x80000000","Код: 3"),device(2,F0,A0,N));assert.deepEqual([r.state,r.text],["alarm","AL"]);
r=status(device(1,"0x0000000000000001","0x80000000","Код: 3"),device(2,F0,A0,N));assert.deepEqual([r.state,r.text],["fault","F01"]);
// State register alone can raise alarm/fault even if the masks are clear.
r=status(device(1,F0,A0,"Код: 4"),device(2,F0,A0,N));assert.deepEqual([r.state,r.text],["fault","ERR"]);
r=status(device(1,F0,A0,"Код: 3"),device(2,F0,A0,N));assert.deepEqual([r.state,r.text],["alarm","AL"]);
// Stale data is not accepted.
const stale=device(1,F0,A0,N);stale.values.inverter_status.freshness_state="stale";
r=status(stale,device(2,F0,A0,N));assert.equal(r.state,"unknown");
assert.equal(V7.centralStatus({devices:[device(1,F0,A0,N)]}).state,"unknown");
console.log("RAKURS_CENTRAL_STATUS_PRIORITY=PASS");
