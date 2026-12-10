"use strict";
const assert=require("node:assert/strict");
const M=require("../deploy/rakurs/standalone/static/rakurs-v7-model.js");
const start=Date.parse("2026-12-10T10:00:00Z"),end=start+600000;
const channels=["pv","load","battery","grid","generator"];
const b=(offset,state)=>({start:new Date(start+offset).toISOString(),end:new Date(start+offset+300000).toISOString(),covered_seconds:state==="full"?"300":"200",expected_seconds:"300",state,channels:Object.fromEntries(channels.map((ch,i)=>[ch,{mean_kw:state==="full"?String(i===4?0:i):null,covered_min_kw:"0",covered_max_kw:"4",positive_kwh:"0.000000000000000001",negative_kwh:"0"}]))});
const report={method:"site_common_utc5_barrier_v2",timezone:"UTC",interval:"half_open",bucket_seconds:300,power_unit:"kW",energy_unit:"kWh",generator_source:"master_only",sign_verified:false,aggregation_verified:false,source_signature:"a".repeat(64),start:new Date(start).toISOString(),end:new Date(end).toISOString(),scenarios:{native_branch_sum:{grid_source:"native_branch_sum",buckets:[b(0,"full"),b(300000,"partial")]}}};
const v=M.siteHistory(report,"native_branch_sum",start,end);
const gen=M.siteHistoryRows(v,"generator_power").points;
assert.equal(gen[0].value_decimal,"0");assert.equal(gen[1].value_decimal,null);
assert.deepEqual(gen.map(x=>x.observed_at_utc),M.siteHistoryRows(v,"grid_power").points.map(x=>x.observed_at_utc));
const soc=M.siteHistoryRows(v,"battery_soc",[{interval_start_utc:report.start,interval_end_utc:new Date(start+300000).toISOString(),value_decimal:"81"}]).points;
assert.equal(soc[0].value_decimal,"81");assert.equal(soc[1].value_decimal,null);
const csv=M.siteHistoryCsv(v);
assert.equal(csv.trimEnd().split("\r\n").length,11);assert(csv.includes("0.000000000000000001"));
assert.throws(()=>M.siteHistory(report,"master_external_ct",start,end));
const broken=structuredClone(report);broken.scenarios.native_branch_sum.buckets[1].channels.generator.mean_kw="0";
assert.throws(()=>M.siteHistory(broken,"native_branch_sum",start,end));
console.log("V172 site history: scope, axis, gaps, zero GEN, independent SOC, exact CSV PASS");

(async()=>{
  const a=Date.parse("2026-12-09T18:39:00Z"),z=a+24*3600000;
  let calls=0;
  function response(lo,hi,signature="a".repeat(64)){
    const buckets=[];
    for(let t=lo;t<hi;){
      const end=Math.min(hi,(Math.floor(t/300000)+1)*300000),duration=(end-t)/1000;
      const missing=t===Date.parse("2026-12-10T00:05:00Z");
      const full=!missing;
      const channels=Object.fromEntries(["pv","load","battery","grid","generator"].map((ch,i)=>{
        const n=[1,2,0,1,0][i],p=String(n*duration/3600);
        return [ch,{mean_kw:full?(n===0?"0E-19":String(n)):null,covered_min_kw:full?String(n):null,covered_max_kw:full?String(n):null,positive_kwh:full?p:null,negative_kwh:full?"0":null}];
      }));
      buckets.push({start:new Date(t).toISOString(),end:new Date(end).toISOString(),state:full?"full":"missing",covered_seconds:full?duration:0,expected_seconds:duration,channels,incoming_kwh:full?2*duration/3600:null,outgoing_kwh:full?2*duration/3600:null});
      t=end;
    }
    return {...report,start:new Date(lo).toISOString(),end:new Date(hi).toISOString(),source_signature:signature,scenarios:{native_branch_sum:{grid_source:"native_branch_sum",buckets}}};
  }
  const loader=async(s,e)=>{calls++;const lo=Date.parse(s),hi=Date.parse(e);assert(hi-lo<=12*3600000);return response(lo,hi);};
  const v=await M.loadSiteHistory(loader,"native_branch_sum",a,z);
  assert.equal(calls,3);assert.equal(v.series.pv.length,289);
  assert.equal(v.series.generator.filter(p=>p.value_decimal===null).length,1);
  const sum=M.siteEnergySummary(v.scenario.buckets);
  assert.equal(sum.elapsed,86400);assert.equal(sum.covered,86100);assert.equal(sum.residual,0);
  assert.equal(M.siteHourly(v).length,25);
  assert.equal(M.siteHistoryCsv(v).trimEnd().split("\r\n").length,1446);
  let retry=0;
  await M.loadSiteHistory(async(s,e)=>{if(retry++===0)return {reason:"archive_read_or_budget_unavailable"};return response(Date.parse(s),Date.parse(e));},"native_branch_sum",a,a+3*3600000);
  assert(retry>=3);
  let mixed=0;
  await assert.rejects(()=>M.loadSiteHistory(async(s,e)=>response(Date.parse(s),Date.parse(e),(mixed++?"b":"a").repeat(64)),"native_branch_sum",a,z),/Mixed/);
  console.log("V172.2 clipped real-shape day, bounded reads, gap, retry, shared hourly sums and CSV PASS");
})().catch(e=>{console.error(e);process.exitCode=1;});
