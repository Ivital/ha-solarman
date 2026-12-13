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
      buckets.push({start:new Date(t).toISOString(),end:new Date(end).toISOString(),state:full?"full":"missing",covered_seconds:full?duration:0,expected_seconds:duration,channels,incoming_kwh:full?2*duration/3600:null,outgoing_kwh:full?2*duration/3600:null,residual_kwh:full?"0":null});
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


function rollupFixture(day,gen="1.000000000000000001",covered=86400,signature="a".repeat(64)){
 const lo=Date.parse(day+"T00:00:00+02:00"),hi=lo+86400000;
 const scope="native_branch_sum";
 const totals={pv:{positive_kwh:"4",negative_kwh:"0"},grid:{positive_kwh:"2",negative_kwh:"0"},battery:{positive_kwh:"1",negative_kwh:"0"},generator:{positive_kwh:gen,negative_kwh:"0"},load:{positive_kwh:"8",negative_kwh:"0"}};
 const incoming=String(7+Number(gen));
 return {schema:"rakurs-site-daily-rollup-v2",cache:"persisted_v2",method:"site_common_utc5_barrier_v2",period:"day",date:day,source_signature:signature,first:new Date(lo).toISOString(),last:new Date(hi).toISOString(),period_end:new Date(hi).toISOString(),elapsed_seconds:86400,sign_verified:false,aggregation_verified:false,physical_loss_verified:false,scenarios:{[scope]:{state:covered?"estimated":"unavailable",covered_seconds:covered,excluded_seconds:86400-covered,coverage_pct:covered/864,totals:covered?totals:null,incoming_kwh:covered?incoming:null,outgoing_kwh:covered?"8":null,residual_kwh:covered?String(Number(incoming)-8):null,days:[{date:day,state:covered?"estimated":"missing",covered_seconds:covered,elapsed_seconds:86400,data_end_utc:covered?new Date(hi).toISOString():null,snapshot_utc:covered?new Date(hi+1000).toISOString():null}]}}};
}
{
 const scope="native_branch_sum",a=M.siteRollupView(rollupFixture("2026-12-09"),scope),b=M.siteRollupView(rollupFixture("2026-12-08","2"),scope);
 assert.equal(a.complete,true);
 const delta=M.siteRollupComparison(a,b);
 assert.equal(delta.comparable,true);assert.equal(delta.rows.find(x=>x.key==="generator.positive_kwh").delta,-1);
 assert.equal(delta.rows.find(x=>x.key==="generator.negative_kwh").percent,null);
 assert.equal(M.siteRollupComparison(a,M.siteRollupView(rollupFixture("2026-12-08","2",86399),scope)).comparable,false);
 assert.equal(M.siteRollupComparison(a,M.siteRollupView(rollupFixture("2026-12-08","2",86400,"b".repeat(64)),scope)).comparable,false);
 assert(M.siteRollupComparison(a,M.siteRollupView(rollupFixture("2026-12-08","2",0),scope)).rows.every(r=>r.delta===null&&r.percent===null));
 const exported=M.siteRollupCsv(a);assert(exported.includes('"generator.positive_kwh","1.000000000000000001"'));assert(exported.includes('"master_only"'));assert(exported.includes('"coverage"'));assert.equal(exported.trimEnd().split("\r\n").length,13);
 const bad=rollupFixture("2026-12-09");bad.scenarios[scope].residual_kwh="99";assert.throws(()=>M.siteRollupView(bad,scope),/Invalid V2 rollup balance/);
}
console.log("RAKURS_V166_V2_PERIOD_COMPARISON_AND_EXACT_CSV=PASS");

(async()=>{
 const revision="c".repeat(64);
 const exact=await M.loadSiteHistory(async()=>({...report,data_revision:revision}),"native_branch_sum",start,end);
 assert.equal(exact.chunks[0].data_revision,revision);
 assert.equal(M.siteHistoryCsv(exact).trimEnd().split("\r\n").length,11);
 await assert.rejects(()=>M.loadSiteHistory(async()=>({...report,data_revision:"invalid"}),"native_branch_sum",start,end),/Invalid site data revision/);
 console.log("V172 exact graph CSV and revision provenance PASS");
})().catch(e=>{console.error(e);process.exitCode=1;});
