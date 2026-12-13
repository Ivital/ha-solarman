"use strict";
const assert=require("node:assert/strict");
const M=require("../deploy/rakurs/standalone/static/rakurs-v7-model.js");
const lo=Date.parse("2026-12-11T22:00:00Z"),stamp=i=>new Date(lo+i*300000).toISOString();
const scopes=["native_branch_sum","master_external_ct"];
function bucket(i,ct){
  const channels={};
  for(const ch of ["pv","load","grid","battery","generator"]){
    channels[ch]={positive_kwh:"0",negative_kwh:"0",mean_kw:i===1?null:"0"};
  }
  if(i===0){
    channels.grid=ct?{positive_kwh:"0",negative_kwh:"0.1",mean_kw:"-1.2"}:
      {positive_kwh:"0.2",negative_kwh:"0",mean_kw:"2.4"};
  }
  return {start:stamp(i),end:stamp(i+1),channels,state:i===1?"partial":"full",expected_seconds:300,
    covered_seconds:i===1?299:300,incoming_kwh:i===0&&!ct?"0.2":"0",outgoing_kwh:i===0&&ct?"0.1":"0",
    residual_kwh:i===0?(ct?"-0.1":"0.2"):"0E-19"};
}
const raw={source_signature:"a".repeat(64),data_revision:"b".repeat(64),source_cutoff_utc:stamp(6),
  method:"site_common_utc5_barrier_v2",timezone:"UTC",interval:"half_open",bucket_seconds:300,power_unit:"kW",
  energy_unit:"kWh",generator_source:"master_only",sign_verified:false,aggregation_verified:false,start:stamp(0),end:stamp(3),
  scenarios:Object.fromEntries(scopes.map((s,j)=>[s,{grid_source:s,buckets:[0,1,2].map(i=>bucket(i,j))}]))};
(async()=>{
  for(const scope of scopes){
    let calls=0;
    const site=await M.loadSiteHistory(async()=>{calls++;return raw;},scope,lo,lo+900000);
    const view=M.siteGridComparison(site);
    assert.deepEqual(view.totals,["0.2","-0.1","0.2","-0.1","0.3","0.3"]);
    assert.equal(view.matched,2);assert.equal(view.seconds,"600");assert.equal(view.excluded,"300");
    assert.equal(view.drift,0);
    const lines=M.siteGridCsv(view).trim().split("\r\n");
    assert.equal(lines.length,4);assert(lines[2].includes('"excluded","299","299"'));
    assert(lines[2].endsWith(',"",""'));assert(lines[3].endsWith(',"0","0"'));
    assert.equal(calls,1);
    for(const change of [r=>r.data_revision=null,r=>r.scenarios.master_external_ct.buckets[0].end=stamp(2),
        r=>r.scenarios.master_external_ct.buckets[0].snapshot_cutoff_utc=stamp(5),
        r=>r.scenarios.master_external_ct.buckets[0].incoming_kwh="0.1",r=>r.source_signature="f".repeat(64)]){
      const broken=structuredClone(site);change(broken.chunks[0].report);
      assert.throws(()=>M.siteGridComparison(broken));
    }
    const shifted=structuredClone(site),b=shifted.chunks[0].report.scenarios.master_external_ct.buckets[2];
    b.channels.pv.positive_kwh="0.25";b.channels.pv.mean_kw="3";b.incoming_kwh=b.residual_kwh="0.25";
    assert.equal(M.siteGridComparison(shifted).drift,1);
  }
  const gaps=structuredClone(raw);
  for(const scope of scopes)for(const b of gaps.scenarios[scope].buckets){
    b.covered_seconds=0;b.state="missing";b.incoming_kwh=b.outgoing_kwh=b.residual_kwh=null;
    for(const channel of Object.values(b.channels))channel.mean_kw=channel.positive_kwh=channel.negative_kwh=null;
  }
  const empty=M.siteGridComparison(await M.loadSiteHistory(async()=>gaps,scopes[0],lo,lo+900000));
  assert(empty.totals.every(x=>x===null));assert.equal(empty.matched,0);
  console.log("V166 common grid periods, excluded partials, signed export and source checks PASS");
})().catch(e=>{console.error(e);process.exitCode=1;});
