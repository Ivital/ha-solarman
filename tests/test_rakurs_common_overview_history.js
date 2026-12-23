"use strict";
const assert=require("node:assert/strict");
const test=require("node:test");
const M=require("../deploy/rakurs/standalone/static/rakurs-v7-model.js");
globalThis.RakursV7Model=M;
const Chart=require("../deploy/rakurs/standalone/static/rakurs-chart.js");
const T=Date.parse("2026-12-06T00:00:00Z"),DAY=86400000;
const method="common_covered_linear_segments_signed_sum_before_direction_split_bracket_v2";
function report(start,end,missing=-1,partial=-1){
 const lo=Date.parse(start),hi=Date.parse(end),buckets=[];
 for(let t=lo,i=0;t<hi;t+=300000,i++){
  const e=Math.min(t+300000,hi),expected=(e-t)/1000;
  const state=i===missing?"missing":i===partial?"partial":"full";
  const covered=state==="full"?expected:state==="partial"?expected/2:0;
  const channels=Object.fromEntries(Object.entries({pv:4,load:6,battery:-2,grid:3}).map(([k,v])=>[k,{mean_kw:state==="full"?String(v):null}]));
  buckets.push({start:new Date(t).toISOString(),end:new Date(e).toISOString(),state,covered_seconds:String(covered),expected_seconds:String(expected),channels,aligned_values:{pv1:state==="full"?1.5:null,pv2:state==="full"?2.5:null,soc:state==="full"?71:null,"soc-other":state==="full"?72:null}});
 }
 return {scope:"common_eight_stream_history",method,estimated:true,aggregation_verified:false,physical_loss_verified:false,resolution:"common_bucket_mean",bucket_seconds:300,source_signature:"a".repeat(64),state:"estimated",first:start,last:end,buckets,aligned_axis:"interval_midpoint_utc_v1",soc_method:"bounded_interval_mean",aligned_channels:["pv1","pv2","pv","load","battery","grid","soc","soc-other"]};
}
test("one common request for all channels and explicit gaps",async()=>{
 let calls=0;
 const all=await M.loadCommonHistory(async(a,b)=>{calls++;return report(a,b,1,2)},T,T+1200000);
 assert.equal(calls,1);
 assert.deepEqual(all.load.map(p=>p.number),[6,null,null,6]);
 assert.deepEqual(all.battery.map(p=>p.number),[-2,null,null,-2]);
 assert.equal(all.grid[0].quality,"estimated");
 const line={common:true,points:all.load};
 const lookup=()=>{throw Error("raw fallback used")};
 const stamp=n=>new Date(T+n).toISOString();
 assert.equal(M.historyPoint(line,stamp(299999),lookup).number,6);
 assert.equal(M.historyPoint(line,stamp(300000),lookup),null);
 assert.equal(M.historyPoint(line,stamp(600000),lookup),null);
 assert.equal(M.historyPoint(line,stamp(900000),lookup).number,6);
 assert.equal(M.historyPoint(line,stamp(1200000),lookup),null);
 const rendered=Chart.lineData(all.load,Chart.micros(all.load[0].timestamp),"load");
 assert.deepEqual(rendered.data.map(p=>p[1]),[6,null,null,6]);
 assert.equal(rendered.isolated.length,2);
});
test("three, seven and 31 day ranges bounded, contiguous and no duplicate buckets",async()=>{
 for(const days of [3,7,31]){
  const calls=[];
  const all=await M.loadCommonHistory(async(a,b)=>{calls.push([Date.parse(a),Date.parse(b)]);return report(a,b)},T,T+days*DAY);
  assert.equal(calls.length,days);
  assert.equal(all.load.length,days*288);
  assert.equal(new Set(all.load.map(p=>p.timestamp)).size,days*288);
  for(let i=0;i<days;i++)assert.deepEqual(calls[i],[T+i*DAY,T+(i+1)*DAY]);
 }
 await assert.rejects(M.loadCommonHistory(()=>{throw Error("unexpected request")},T,T+32*DAY),/31 days/);
});
test("malformed data, failed chunk and changed source signature fail closed",async()=>{
 for(const mutate of [
   r=>{r.scope="device_report"},
   r=>{r.buckets[1].start=r.buckets[0].start},
   r=>{r.buckets[0].channels.load.mean_kw=null},
   r=>{r.buckets[0].channels.load.mean_kw="-1"},
   r=>{r.buckets[0].state="missing";r.buckets[0].covered_seconds="0"},
   r=>{r.buckets.pop()},
   r=>{r.source_signature="bad"},
   r=>{r.aggregation_verified=true},
 ]){
  await assert.rejects(M.loadCommonHistory(async(a,b)=>{const r=report(a,b);mutate(r);return r},T,T+600000));
 }
 let n=0;
 await assert.rejects(M.loadCommonHistory(async(a,b)=>{const r=report(a,b);if(++n===2)r.source_signature="b".repeat(64);return r},T,T+2*DAY),/Mixed/);
 await assert.rejects(M.loadCommonHistory(async()=>({state:"unavailable",buckets:[]}),T,T+600000),/unavailable/);
});
test("stale request cannot fetch next chunk",async()=>{
 let stopped=false,calls=0;
 await assert.rejects(M.loadCommonHistory(async(a,b)=>{calls++;stopped=true;return report(a,b)},T,T+7*DAY,()=>stopped),/Cancelled/);
 assert.equal(calls,1);
});
test("raw history keeps its independent lookup",()=>{
 const line={common:false,points:[{number:42}]};
 assert.equal(M.historyPoint(line,"any",(p,t)=>p[0]).number,42);
});

test("server cutoff keeps microsecond precision and no invented tail",async()=>{
 const start=new Date(T).toISOString(),end=new Date(T+300000).toISOString();
 const actual="2026-12-06T00:04:59.999321Z";
 const r=report(start,end);
 r.last=actual;
 r.buckets[0].end=actual;
 r.buckets[0].covered_seconds="299.999321";
 r.buckets[0].expected_seconds="299.999321";
 const all=await M.loadCommonHistory(async()=>r,T,T+300000);
 const line={common:true,points:all.load};
 assert.equal(M.historyPoint(line,"2026-12-06T00:04:59.999320Z",()=>null).number,6);
 assert.equal(M.historyPoint(line,actual,()=>null),null);
});
test("actual API wrapper never injects selected device into common query",async()=>{
 const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
 const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/app-parallel-twin-20261125.js"),"utf8");
 const start=source.indexOf("async function api(path, options = {})");
 const end=source.indexOf("async function performRequest(",start);
 assert.ok(start>=0&&end>start);
 const calls=[];
 const context={base:"/api/v1",state:{selectedDeviceKey:"deye_inverter_2",cycle:1,route:"history"},inFlightReads:new Map(),readControllers:new Map(),
   performRequest:async url=>{calls.push(url);return {}}};
 const policy=source.split("\n").find(line=>line.startsWith("const localDeviceRoute="));assert.ok(policy);
 context.window={RakursV7:{enabled:()=>true}};
 const request=vm.runInNewContext(policy+"\n"+source.slice(start,end)+"\napi",context);
 await request("/history/range?net=1&key=load_power&start=a&end=b");
 await request("/history/range?key=load_power&start=a&end=b&resolution=auto");
 assert.equal(calls[0],"/api/v1/history/range?net=1&key=load_power&start=a&end=b");
 assert.ok(calls[1].includes("device=deye_inverter_2"));
 assert.ok(calls[1].includes("format=compact-v1"));
 for(const route of ["overview","parallel","battery","grid","load","trends","archive","events","registers","settings","system"]){
  context.state.route=route;
  await request("/latest?keys=load_power");
  assert.ok(!calls.at(-1).includes("device="),route);
 }
 for(const route of ["pv","inverter","history","modbus"]){
  context.state.route=route;
  await request("/latest?keys=load_power");
  assert.ok(calls.at(-1).includes("device=deye_inverter_2"),route);
 }
 context.state.route="archive";await request("/history/range?device=deye_inverter_1&key=load_power");
 assert.ok(calls.at(-1).includes("device=deye_inverter_1"));assert.ok(!calls.at(-1).includes("deye_inverter_2"));
});

test("system chart rows retain signed means, gap and interval provenance",async()=>{
 const all=await M.loadCommonHistory(async(a,b)=>report(a,b,1,2),T,T+1200000);
 const Product=require("../deploy/rakurs/standalone/static/rakurs-product-charts.js");
 const result=M.commonHistoryRows(all,"battery_power");
 assert.equal(result.resolution,"common_bucket_mean");
 assert.deepEqual(result.points.map(p=>p.value_decimal),[-2,null,null,-2]);
 assert.equal(result.points[0].interval_start_utc,"2026-12-06T00:00:00.000000Z");
 assert.equal(result.points[0].interval_end_utc,"2026-12-06T00:05:00.000000Z");
 assert.equal(result.points[0].source_kind,"common_interval_mean");
 assert.equal(M.commonHistoryRows(all,"pv_power").points[0].value_decimal,4);
 assert.equal(M.commonHistoryRows(all,"grid_power").points[0].value_decimal,3);
 assert.throws(()=>M.commonHistoryRows(all,"battery_soc"),/Common channel missing/);
 const aligned=await M.loadAlignedHistory(async(a,b)=>report(a,b,1,2),T,T+1200000);
 const soc=M.commonHistoryRows(aligned,"battery_soc");
 assert.deepEqual(soc.points.map(p=>p.value_decimal),[71,null,null,71]);
 assert.ok(soc.points.every(p=>p.unit==="%"));
 assert.deepEqual(soc.points.map(p=>p.observed_at_utc),result.points.map(p=>p.observed_at_utc));
 assert.equal(M.historyStamp("2026-12-06T00:00:00.000123Z"),"2026-12-06T00:00:00.000123Z");
 assert.equal(M.historyStamp("bad"),null);
 const plot=Product.points(result.points,Product.micros(result.points[0].observed_at_utc),300000);
 assert.deepEqual(plot.data.map(p=>p[1]),[-2,null,null,-2]);
 const csv=Product.seriesCSV([{key:"battery_power",label:"АКБ",points:result.points}],"кВт");
 assert.ok(csv.includes("interval_start_utc,interval_end_utc"));
 assert.ok(csv.includes('"common_interval_mean","2026-12-06T00:00:00.000000Z","2026-12-06T00:05:00.000000Z"'));
 const raw=Product.seriesCSV([{key:"battery_soc",label:"SOC",points:[{observed_at_utc:new Date(T).toISOString(),value_decimal:80,quality:"good"}]}],"%");
 assert.ok(!raw.includes("interval_start_utc"));
 assert.ok(raw.includes('"archive_series"'));
});
test("actual system history request helper uses one net request per day",async()=>{
 const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
 const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/app-parallel-twin-20261125.js"),"utf8");
 const a=source.indexOf("async function readSystemHistory("),b=source.indexOf("async function renderTrendDeck(",a);
 assert.ok(a>=0&&b>a);
 const calls=[];
 const context={window:{RakursV7Model:M},encodeURIComponent,api:async url=>{
   calls.push(url);const q=new URLSearchParams(url.split("?")[1]);
   assert.equal(q.get("net"),"1");assert.equal(q.get("method"),"aligned-v1");assert.equal(q.has("device"),false);
   return report(q.get("start"),q.get("end"));
 }};
 const read=vm.runInNewContext(source.slice(a,b)+"\nreadSystemHistory",context);
 const all=await read({start:T,end:T+2*DAY});
 assert.equal(calls.length,2);
 assert.equal(all.load.length,576);
 assert.equal(all.pv[0].number,4);
 assert.equal(all.soc[0].number,71);
 for(const k of Object.keys(all))assert.deepEqual(all[k].map(p=>p.timestamp),all.pv.map(p=>p.timestamp));
 await assert.rejects(read({start:T,end:T+DAY},()=>true),/Cancelled/);
 assert.equal(calls.length,2);
});

test("UTC grid preserves exact range, clipped edges and all eight aligned channels",async()=>{
 const lo=T+13000,hi=T+613000;
 const make=()=>{
  const a=new Date(lo).toISOString(),b=new Date(hi).toISOString();
  const r=report(a,b);
  r.history_grid="utc5_clipped_v1";
  r.buckets=[...report(a,new Date(T+300000).toISOString()).buckets,
   ...report(new Date(T+300000).toISOString(),b).buckets];
  return r;
 };
 const all=await M.loadAlignedHistory(async()=>make(),lo,hi);
 assert.equal(all.load.length,3);
 assert.equal(all.load[0].intervalStart,lo*1000);
 assert.equal(all.load[2].intervalEnd,hi*1000);
 assert.equal(all.load[0].intervalEnd,(T+300000)*1000);
 assert.equal(all.load[2].intervalStart,(T+600000)*1000);
 assert.equal(Object.keys(all).length,8);
 for(const k of Object.keys(all))assert.deepEqual(all[k].map(p=>p.timestamp),all.load.map(p=>p.timestamp));
 await assert.rejects(M.loadAlignedHistory(async()=>{const r=make();delete r.history_grid;return r},lo,hi),/Invalid common history bucket/);
});


function minuteReport(start,end,blank=[]){
 const lo=Date.parse(start),hi=Date.parse(end),buckets=[],iso=t=>new Date(t).toISOString();
 // Like the server, clip the first and last bucket to the UTC minute grid.
 for(let t=lo,i=0;t<hi;i++){
  const e=Math.min((Math.floor(t/60000)+1)*60000,hi),expected=(e-t)/1000,full=!blank.includes(i);
  const channels=Object.fromEntries(Object.entries({pv:4,load:6,battery:-2,grid:3}).map(([k,v])=>[k,{mean_kw:full?String(v):null}]));
  buckets.push({start:iso(t),end:iso(e),state:full?"full":"missing",covered_seconds:String(full?expected:0),expected_seconds:String(expected),channels,
   aligned_values:{pv1:full?1.5:null,pv2:full?2.5:null,soc:full?71:null,"soc-other":full?72:null}});
  t=e;
 }
 return {...report(start,end),bucket_seconds:60,history_grid:"utc1_clipped_v1",buckets};
}
const noop=()=>{};
test("minute grid loads a 24 h window in six-hour chunks with exact one-minute intervals",async()=>{
 const calls=[];
 const all=await M.loadAlignedHistory(async(a,b,grid)=>{calls.push([Date.parse(a),Date.parse(b),grid]);return minuteReport(a,b);},T,T+DAY,()=>false,noop,2,"utc1");
 // The server budget is 8 s and a live minute read costs ~0.4 s per hour: never ask for more than six hours.
 assert.equal(calls.length,4);
 for(const [lo,hi,grid] of calls){assert.equal(grid,"utc1");assert.ok(hi-lo<=6*3600000+60000,"chunk longer than six hours");}
 const ordered=[...calls].sort((a,b)=>a[0]-b[0]);
 assert.equal(ordered[0][0],T);assert.equal(ordered[3][1],T+DAY);
 for(let i=1;i<ordered.length;i++)assert.equal(ordered[i][0],ordered[i-1][1],"chunks must be contiguous");
 assert.equal(all.load.length,1440);
 assert.equal(all.load[0].intervalEnd-all.load[0].intervalStart,60000000);
 assert.equal(all.load[1439].intervalEnd,(T+DAY)*1000);
 assert.equal(Object.keys(all).length,8);
 for(const k of Object.keys(all))assert.deepEqual(all[k].map(p=>p.timestamp),all.load.map(p=>p.timestamp));
 // Midpoint timestamps stay on the same axis contract as the five-minute grid.
 assert.equal(all.load[0].timestamp,new Date(T+30000).toISOString().replace("Z","000Z"));
 // Chunk seams fall on minute boundaries, so no bucket is split into two means.
 for(let i=1;i<all.load.length;i++)assert.equal(all.load[i].intervalStart,all.load[i-1].intervalEnd);
});
test("minute grid with an unaligned start still cuts chunks on minute boundaries",async()=>{
 const calls=[];
 const start=T+17000,end=start+DAY;
 const all=await M.loadAlignedHistory(async(a,b)=>{calls.push([Date.parse(a),Date.parse(b)]);return minuteReport(a,b);},start,end,()=>false,noop,2,"utc1");
 assert.equal(calls.length,4);
 const ordered=[...calls].sort((x,y)=>x[0]-y[0]);
 for(const [lo] of ordered.slice(1))assert.equal(lo%60000,0);
 assert.equal(all.load[0].intervalStart,start*1000);
 assert.equal(all.load[all.load.length-1].intervalEnd,end*1000);
});
test("a five-minute window is still read as a single day-long request",async()=>{
 const calls=[];
 await M.loadAlignedHistory(async(a,b)=>{calls.push([a,b]);return report(a,b);},T,T+DAY,()=>false,noop,1,"utc5");
 assert.equal(calls.length,1);
});
test("minute grid keeps a short outage as exact null minutes, never zero",async()=>{
 const all=await M.loadAlignedHistory(async(a,b)=>minuteReport(a,b,[10,11,12]),T,T+3600000,()=>false,noop,1,"utc1");
 assert.equal(all.load.length,60);
 for(const ch of Object.keys(all)){
  assert.deepEqual(all[ch].map((p,i)=>[10,11,12].includes(i)?p.number===null&&p.quality==="missing":Number.isFinite(p.number)),Array(60).fill(true));
 }
});
test("minute grid fails closed on a wrong grid contract and on unsupported windows",async()=>{
 for(const mutate of [r=>{r.bucket_seconds=300},r=>{delete r.history_grid},r=>{r.history_grid="utc5_clipped_v1"}])
  await assert.rejects(M.loadAlignedHistory(async(a,b)=>{const r=minuteReport(a,b);mutate(r);return r},T,T+3600000,()=>false,noop,1,"utc1"),/Common history unavailable/);
 await assert.rejects(M.loadAlignedHistory(async()=>{throw Error("unexpected request")},T,T+DAY+1,()=>false,noop,1,"utc1"),/Unsupported common history grid/);
 await assert.rejects(M.loadAlignedHistory(async()=>{throw Error("unexpected request")},T,T+600000,()=>false,noop,1,"utc2"),/Unsupported common history grid/);
 await assert.rejects(M.loadCommonHistory(async()=>{throw Error("unexpected request")},T,T+600000,()=>false,noop,false,false,1,"utc1"),/Unsupported common history grid/);
 // A five-minute report is not accepted for a minute request and the reverse.
 await assert.rejects(M.loadAlignedHistory(async(a,b)=>report(a,b),T,T+600000,()=>false,noop,1,"utc1"),/Common history unavailable/);
 await assert.rejects(M.loadAlignedHistory(async(a,b)=>minuteReport(a,b),T,T+600000),/Common history unavailable/);
});
test("default aligned requests still ask for the five-minute grid",async()=>{
 const seen=[];
 await M.loadAlignedHistory(async(a,b,grid)=>{seen.push(grid);return report(a,b);},T,T+600000);
 assert.deepEqual(seen,["utc5"]);
});
test("GEN shares the aligned UTC axis and missing evidence never becomes zero",async()=>{
 const all=await M.loadAlignedHistory(async(a,b)=>{
   const r=report(a,b,2);
   r.generator_history="verified_master_full_interval_v1";r.generator_source="master_only";
   r.buckets.forEach((v,i)=>{v.generator_mean_kw=[0,-1,null,null][i]});
   return r;
 },T,T+1200000);
 assert.deepEqual(all.generator.map(p=>p.number),[0,-1,null,null]);
 assert.deepEqual(all.generator.map(p=>p.timestamp),all.pv1.map(p=>p.timestamp));
 await assert.rejects(M.loadAlignedHistory(async(a,b)=>{
   const r=report(a,b,0);
   r.generator_history="verified_master_full_interval_v1";r.generator_source="master_only";
   r.buckets.forEach(v=>v.generator_mean_kw=0);
   return r;
 },T,T+600000),/Invalid GEN interval mean/);
});


test("coverage distinguishes returned missing intervals from unreturned tail",()=>{
  const start=Date.parse("2026-12-10T10:00:00Z"),end=start+900000;
  const points=[{intervalStart:start*1000,intervalEnd:(start+300000)*1000,number:0},
                {intervalStart:(start+300000)*1000,intervalEnd:(start+600000)*1000,number:null}];
  assert.deepEqual(M.intervalCoverage(points,start,end),{valid_seconds:300,missing_seconds:300,returned_seconds:600,unreturned_seconds:300});
  assert.equal(M.intervalCoverage([points[1]],start,end),null);
  assert.equal(M.intervalCoverage([],start,end),null);
});

test("actual request wrapper aborts obsolete GET but never POST or current-cycle GET",async()=>{
 const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
 const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/app-parallel-twin-20261125.js"),"utf8");
 const start=source.indexOf("const inFlightReads=new Map();"),end=source.indexOf("async function performRequest(",start);
 assert.ok(start>=0&&end>start);
 const calls=[],state={selectedDeviceKey:null,cycle:1,route:"history"};
 const context={base:"/api/v1",state,AbortController,performRequest:(url,options,controller)=>new Promise(resolve=>calls.push({url,options,controller,resolve}))};
 const policy=source.split("\n").find(line=>line.startsWith("const localDeviceRoute="));assert.ok(policy);
 const {api,abortObsoleteReads}=vm.runInNewContext(policy+"\n"+source.slice(start,end)+"\n({api,abortObsoleteReads})",context);
 const old=api("/history/range?key=load_power"),duplicate=api("/history/range?key=load_power"),post=api("/config",{body:{}});
 assert.equal(calls.length,2);
 state.cycle=2;
 const current=api("/history/range?key=load_power");
 assert.equal(calls.length,3);
 abortObsoleteReads(2);
 assert.equal(calls[0].controller.signal.aborted,true);
 assert.equal(calls[1].controller.signal.aborted,false);
 assert.equal(calls[2].controller.signal.aborted,false);
 for(const c of calls)c.resolve({});
 await Promise.all([old,duplicate,post,current]);
 const next=api("/history/range?key=load_power");
 assert.equal(calls.length,4);
 calls[3].resolve({});await next;
});

test("actual trend helper shares exact chunks across independently validated branch and system views",async()=>{
 const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
 const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/app-parallel-twin-20261125.js"),"utf8");
 const a=source.indexOf("const trendAlignedReads=new Map()"),b=source.indexOf("async function readSystemHistory(",a);
 assert.ok(a>=0&&b>a);
 let cycle=1;const calls=[];
 const read=vm.runInNewContext(source.slice(a,b)+"\nreadTrendAligned",{window:{RakursV7Model:M},encodeURIComponent,current:n=>n===cycle,api:async url=>{
  calls.push(url);const q=new URLSearchParams(url.split("?")[1]),r=report(q.get("start"),q.get("end"));
  r.branch_history="common_signed_mean_v1";
  r.branch_channels=["load1","load2","battery1","battery2","grid1","grid2"];
  for(const bucket of r.buckets)bucket.branch_values={load1:2,load2:4,battery1:-1,battery2:-1,grid1:1,grid2:2};
  return r;
 }});
 for(const days of [1,3,7]){
   const range={start:T,end:T+days*DAY},before=calls.length;
   const system=await read(range,cycle),branch=await read(range,cycle,true);
   assert.equal(calls.length-before,days);
   assert.equal(system.load.length,days*288);
   assert.equal(branch.load1.length,days*288);
   assert.equal(branch.load1[0].number,2);
   assert.equal(branch.battery2[0].number,-1);
   assert.equal(await read(range,cycle,true),branch);
   cycle++;
 }
 await assert.rejects(read({start:T,end:T+DAY},cycle-1),/Cancelled/);
});

test("two-request batches retain ordered exact intervals despite reversed response order",async()=>{
 const pending=[],progress=[];
 const result=M.loadAlignedHistory((a,b)=>new Promise(resolve=>pending.push({a,b,resolve})),T,T+3*DAY,()=>false,(done,total)=>progress.push([done,total]),2);
 assert.equal(pending.length,2);
 pending[1].resolve(report(pending[1].a,pending[1].b));
 pending[0].resolve(report(pending[0].a,pending[0].b));
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(pending.length,3);
 pending[2].resolve(report(pending[2].a,pending[2].b));
 const actual=await result,expected=await M.loadAlignedHistory(async(a,b)=>report(a,b),T,T+3*DAY);
 assert.deepEqual(actual,expected);
 assert.deepEqual(progress,[[1,3],[2,3],[3,3]]);
});
test("parallel archive batch rejects mixed source and starts no subsequent batch",async()=>{
 let calls=0;
 await assert.rejects(M.loadAlignedHistory(async(a,b)=>{
   const r=report(a,b);if(++calls===2)r.source_signature="b".repeat(64);return r;
 },T,T+7*DAY,()=>false,undefined,2),/Mixed history provenance/);
 assert.equal(calls,2);
});
test("cancelled parallel archive batch starts no additional requests",async()=>{
 let calls=0,stopped=false;
 await assert.rejects(M.loadAlignedHistory(async(a,b)=>{
   calls++;stopped=true;return report(a,b);
 },T,T+7*DAY,()=>stopped,undefined,2),/Cancelled history/);
 assert.equal(calls,2);
});

test("compact common history decoder restores exact fields, precision, zero and null",()=>{
 const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
 const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/app-parallel-twin-20261125.js"),"utf8");
 const a=source.indexOf("function decodeChartPayload("),b=source.indexOf("async function api(",a);
 assert.ok(a>=0&&b>a);
 const decode=vm.runInNewContext(source.slice(a,b)+"\ndecodeChartPayload",{});
 for(const gen of [false,true]){
   const r=report(new Date(T).toISOString(),new Date(T+600000).toISOString(),1);
   r.branch_history="common_signed_mean_v1";
   r.branch_channels=["load1","load2","battery1","battery2","grid1","grid2"];
   if(gen){r.generator_history="verified_master_full_interval_v1";r.generator_source="master_only";}
   for(const bucket of r.buckets){
     const valid=bucket.state==="full";
     for(const ch of ["load","battery","grid","pv"]){
       bucket.channels[ch].positive_kwh=valid?"0.1234567890123456789":null;
       bucket.channels[ch].negative_kwh=valid?"0":null;
     }
     bucket.branch_values={load1:valid?2:null,load2:valid?4:null,battery1:valid?-1:null,battery2:valid?-1:null,grid1:valid?1:null,grid2:valid?2:null};
     if(gen)bucket.generator_mean_kw=valid?"0":null;
   }
   const packed={...r,bucket_format:"common-compact-v1",buckets:r.buckets.map(x=>[
     x.start,x.end,x.covered_seconds,x.expected_seconds,x.state,
     ...["load","battery","grid","pv"].flatMap(ch=>[x.channels[ch].positive_kwh,x.channels[ch].negative_kwh,x.channels[ch].mean_kw]),
     ...["pv1","pv2","soc","soc-other"].map(k=>x.aligned_values[k]),
     ...r.branch_channels.map(k=>x.branch_values[k]),...(gen?[x.generator_mean_kw]:[])
   ])};
   const restored=JSON.parse(JSON.stringify(decode(packed)));
   assert.deepEqual(restored,r);
   assert.equal(decode(r),r);
   assert.throws(()=>decode({...packed,buckets:[packed.buckets[0].slice(1)]}),/інтервал/);
   assert.throws(()=>decode({...packed,bucket_format:"unknown"}),/Невідомий/);
 }
});

test("off-grid 3/7/31 day windows keep every interior UTC bucket whole and both edges exact",async()=>{
 const tick=300000;
 function clipped(a,b){
   const r=report(a,b),first=Date.parse(a),end=Date.parse(b);
   r.history_grid="utc5_clipped_v1";
   const cut=Math.min(end,Math.ceil(first/tick)*tick);
   if(first<cut)r.buckets=[...report(a,new Date(cut).toISOString()).buckets,
     ...report(new Date(cut).toISOString(),b).buckets];
   return r;
 }
 for(const days of [3,7,31])for(const offset of [1,129871,299999]){
   const start=T+offset,end=start+days*DAY,calls=[],progress=[];
   const series=await M.loadAlignedHistory(async(a,b)=>{
     calls.push([Date.parse(a),Date.parse(b)]);
     const r=clipped(a,b);
     r.branch_history="common_signed_mean_v1";
     r.branch_channels=["load1","load2","battery1","battery2","grid1","grid2"];
     for(const row of r.buckets)row.branch_values={load1:2,load2:4,battery1:-1,battery2:-1,grid1:1,grid2:2};
     return r;
   },start,end,()=>false,(n,total)=>progress.push([n,total]),2);
   assert.equal(calls.length,days);
   assert.equal(calls[0][0],start);
   assert.equal(calls.at(-1)[1],end);
   for(const [i,[lo,hi]] of calls.entries()){
     assert.ok(hi-lo>0&&hi-lo<DAY+tick);
     if(i){assert.equal(lo,calls[i-1][1]);assert.equal(lo%tick,0);}
     assert.deepEqual(progress[i],[i+1,days]);
   }
   const axis=clipped(new Date(start).toISOString(),new Date(end).toISOString()).buckets
     .map(b=>[Date.parse(b.start)*1000,Date.parse(b.end)*1000]);
   assert.equal(axis.length,days*288+1);
   for(const line of Object.values(series))assert.deepEqual(line.map(p=>[p.intervalStart,p.intervalEnd]),axis);
 }
});
test("the first aligned cut can absorb a short final edge without changing relative grids",async()=>{
 const start=T+1,end=T+DAY+2;
 for(const aligned of [true,false]){
   const calls=[],progress=[];
   await M.loadCommonHistory(async(a,b)=>{calls.push([Date.parse(a),Date.parse(b)]);return report(a,b)},
     start,end,()=>false,(n,total)=>progress.push([n,total]),aligned);
   assert.deepEqual(calls,aligned?[[start,end]]:[[start,start+DAY],[start+DAY,end]]);
   assert.deepEqual(progress,aligned?[[1,1]]:[[1,2],[2,2]]);
 }
});

test("one slow first day cannot block later validated days or reorder the shared axis",async()=>{
 const work=[],progress=[];
 let active=0,peak=0;
 const run=M.loadAlignedHistory((a,b)=>new Promise(resolve=>{
   peak=Math.max(peak,++active);
   work.push(()=>{active--;resolve(report(a,b));});
 }),T,T+4*DAY,()=>false,n=>progress.push(n),2);
 assert.equal(work.length,2);
 for(const i of [1,2,3]){
   assert.equal(work.length,i+1);
   work[i]();
   await new Promise(resolve=>setImmediate(resolve));
   assert.deepEqual(progress,[]);
 }
 assert.equal(active,1);
 work[0]();
 const lines=await run;
 assert.equal(peak,2);
 assert.deepEqual(progress,[1,2,3,4]);
 assert.deepEqual(lines,await M.loadAlignedHistory(async(a,b)=>report(a,b),T,T+4*DAY));
});

test("a rejected chunk prevents a late sibling from scheduling work or publishing progress",async()=>{
 const work=[],progress=[];
 const run=M.loadAlignedHistory((a,b)=>new Promise(resolve=>{
   work.push(bad=>{const part=report(a,b);if(bad)part.buckets.pop();resolve(part);});
 }),T,T+7*DAY,()=>false,n=>progress.push(n),2);
 work[1](true);
 await assert.rejects(run,/Incomplete common history/);
 work[0](false);
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(work.length,2);
 assert.deepEqual(progress,[]);
});

test("range changes start the deck before the snapshot; first visit anchors to the latest reading",async()=>{
 const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
 const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-trend-routes.js"),"utf8");
 const window={};
 vm.runInNewContext(source,{window});
 for(const known of [true,false]){
   let release,valid=true;
   const calls=[],ranges={analysis:known?{start:T,end:T+3*DAY}:null};
   const routes=window.RakursTrendRoutes.create({
     main:{appendChild(){}},addStatusMessage(){},current:()=>valid,ranges,
     fetchParallelDevices:()=>new Promise(resolve=>{release=resolve;}),
     setRange:(start,end)=>{ranges.analysis={start,end};},
     rangeEditor(){},render(){},
     renderTrendDeck:async()=>{calls.push({...ranges.analysis});valid=false;}
   });
   const request=routes.renderTrends(1);
   assert.equal(calls.length,Number(known));
   release([{values:{pv_power:{observed_at_utc:new Date(T+DAY).toISOString()}}}]);
   await request;
   assert.deepEqual(calls,[{start:T,end:T+(known?3:1)*DAY}]);
 }
});
