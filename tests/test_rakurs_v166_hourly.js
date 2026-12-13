"use strict";
const assert=require("node:assert/strict");
const M=require("../deploy/rakurs/standalone/static/rakurs-v7-model.js");
const base=Date.parse("2026-10-25T00:00:00Z");
const at=i=>new Date(base+i*300000).toISOString();
function bucket(i){
  const channels={};
  for(const ch of ["pv","grid","generator","battery","load"])channels[ch]={positive_kwh:"0",negative_kwh:"0E-19"};
  channels.generator={positive_kwh:"1.0000000000000000001",negative_kwh:"0.025"};
  channels.load.positive_kwh="1";
  return {start:at(i),end:at(i+1),covered_seconds:"300",expected_seconds:"300",channels,
    incoming_kwh:"1.0000000000000000001",outgoing_kwh:"1.025",residual_kwh:"-0.0249999999999999999"};
}
function gap(i){
  const b=bucket(i);
  for(const ch of Object.values(b.channels))ch.positive_kwh=ch.negative_kwh=null;
  return {...b,covered_seconds:"0",incoming_kwh:null,outgoing_kwh:null,residual_kwh:null};
}
const scope="master_external_ct",buckets=Array.from({length:25},(_,i)=>i>=24||i===1?gap(i):bucket(i));
const site={scope,signature:"e".repeat(64),scenario:{grid_source:scope,buckets}};
const h=M.siteHourly(site);
assert.deepEqual(h.map(x=>x.state),["partial","full","missing"]);
assert.deepEqual(h.map(x=>x.covered),[3300,3600,0]);
assert.deepEqual(h.map(x=>x.elapsed),[3600,3600,300]);
assert.equal(h[1].exact[3],"12.0000000000000000012");
assert.equal(h[1].exact[7],"0.3");
assert.equal(h[1].exact[10],"-0.2999999999999999988");
assert.equal(h[1].values[0],0);
assert(h[2].exact.every(x=>x===null));
assert.equal(M.siteEnergySummary(buckets).exact[3],"23.0000000000000000023");
const csv=M.siteHourlyCsv(site).trim().split("\r\n");
assert.equal(csv.length,4);
assert(csv[1].includes("03:00 GMT+03:00")&&csv[2].includes("03:00 GMT+02:00"));
assert(csv[2].includes('"master_external_ct","master_only"')&&csv[2].includes('"12.0000000000000000012"'));
assert(csv[3].endsWith(',""'.repeat(11)));
assert.throws(()=>M.siteHourlyCsv({...site,scope:"native_branch_sum"}));
for(const change of [b=>b[1].channels.pv.positive_kwh="0",b=>b[0].residual_kwh="0",
  b=>b[0].channels.generator.negative_kwh=null,b=>b[0].channels.pv.negative_kwh="1",
  b=>b[0].incoming_kwh="2",b=>b[0].end=at(2),b=>b.splice(2,1)]){
  const broken=structuredClone(site);change(broken.scenario.buckets);assert.throws(()=>M.siteHourlyCsv(broken));
}
console.log("V166 hourly: signed GEN, exact decimals, gaps, DST, scope and balance PASS");
