"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-equipment-routes.js"),"utf8"),{window});
const {sitePhaseMatrix}=window.RakursEquipmentRoutes;
const at="2026-12-14T08:00:00.000Z",now=Date.parse(at)+10000;
const record=(v,frame)=>({value:String(v),unit:"W",frame_id:frame,observed_at_utc:at});
const group=(vals,frame)=>({phases:vals.slice(0,3).map(v=>record(v,frame)),total:record(vals[3],frame),same_frame:true});
const make=(slot,frame)=>({slot,groups:{
  load_consumption:group([100,200,300,601],frame),
  output:group([10,-20,30,20],frame),ups:group([101,201,301,603],frame),
  grid:group([100,-200,300,200],frame),internal_ct:group([100,-200,300,201],frame),
  external_ct:group([100,100,-200,0],frame)}});
const site={state:"available",contract_version:1,batch_id:"batch",devices:[make(1,10),make(2,11)]};
const load=sitePhaseMatrix(site,"load",now),grid=sitePhaseMatrix(site,"grid",now);
assert.equal(load.length,6);assert.equal(grid.length,5);
assert.equal(grid.filter(x=>x.name==="external_ct").length,1);
assert.equal(grid.find(x=>x.name==="external_ct").slot,1);
assert.equal(grid.find(x=>x.name==="external_ct").sum,0);
assert.ok(load.every(x=>x.state==="available"));
assert.ok(Math.abs(load.find(x=>x.name==="load_consumption").residual+.001)<1e-12);
assert.ok(Math.abs(load.find(x=>x.name==="output").sum-.02)<1e-12);
assert.equal(sitePhaseMatrix(site,"load",Date.parse(at)+120001).filter(x=>x.state==="stale").length,6);
site.devices[1].groups.load_consumption.phases[2].frame_id=100;
const bad=sitePhaseMatrix(site,"load",now).find(x=>x.slot===2&&x.name==="load_consumption");
assert.equal(bad.state,"unaligned");assert.equal(bad.sum,undefined);
delete site.devices[1].groups.ups;
assert.equal(sitePhaseMatrix(site,"load",now).find(x=>x.slot===2&&x.name==="ups").state,"incomplete");
assert.equal(sitePhaseMatrix(null,"grid",now).filter(x=>x.state==="incomplete").length,5);
console.log("V166_PHASE_SOURCE=PASS");
