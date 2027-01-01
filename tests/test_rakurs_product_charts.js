"use strict";
const assert=require("node:assert/strict");
const A=require("../deploy/rakurs/standalone/static/rakurs-product-charts.js");
const a="2026-11-25T00:16:18.000785Z",b="2026-11-25T00:16:18.000786Z",c="2026-11-25T00:16:18.000787Z";
assert.equal(A.micros(b)-A.micros(a),1);
const from=Date.parse(a)-86400000,to=Date.parse(a);
assert.deepEqual(A.chartDomain([a,b],from,to),A.chartDomain([a,c],from,to));
assert.deepEqual(A.chartDomain([a],from,to),{origin:from*1000,end:to*1000+999});
assert.equal(A.chartDomain([a],undefined,undefined).end,A.micros(a));
assert.deepEqual(A.zoomWindow(0,100,.5,1),{start:25,end:75});
assert.deepEqual(A.zoomWindow(25,75,2,1),{start:0,end:100});
assert.deepEqual(A.zoomWindow(0,10,2,1),{start:0,end:20});
assert.deepEqual(A.zoomWindow(90,100,2,1),{start:80,end:100});
assert.deepEqual(A.zoomWindow(40,60,.1,10),{start:45,end:55});
assert.deepEqual(A.zoomWindow(0,100,.5,200),{start:0,end:100});
assert.deepEqual(A.zoomWindow(0,100,NaN),{start:0,end:100});
assert.equal(A.canonical("2026-11-25T02:16:18.000786+02:00"),b);
assert.equal(A.canonical("invalid"),null);
const origin=A.micros(a),p=(t,v,extra={})=>({observed_at_utc:t,value_decimal:v,...extra});
assert.deepEqual(A.points([p(a,0),p(b,null),p(c,-1)],origin).data,[[0,0],[1,null],[2,-1]]);
assert.deepEqual(A.points([p(a,3),p(c,5,{breakBefore:true})],origin).data,[[0,3],[1,null],[2,5]]);
assert.deepEqual(A.points([p(a,""),p(b,0)],origin).single,[[1,0]]);
for(const invalid of [" ", "\t",false,true,[],[1],{},"0x10","NaN","Infinity",Infinity]){
  assert.deepEqual(A.points([p(a,invalid),p(b,"0E-9"),p(c,"-1.25e-3")],origin).data,[[0,null],[1,0],[2,-.00125]]);
  assert.equal(A.energyReading({...{channels:{pv1:{value:invalid,status:"full",first_at:a,last_at:b},pv2:{value:1,status:"full",first_at:a,last_at:b}}}},"pv").value,null);
}
console.log("RAKURS_SHARED_CHART_DECIMAL_VALIDATION=PASS");
assert.equal(A.points([p(a,3),p(b,4),p("2026-11-25T03:16:18.000785Z",9)],origin).data.filter(row=>row[1]===null).length,1);
assert.notEqual(A.color("pv_power",1,true),A.color("pv_power",2,true));
assert.notEqual(A.color("pv_power",2,true),A.color("load_power",1,true));
assert.equal(A.color("battery_soc",1,false),A.color("battery_power",1,false));
assert(A.setRange(100,200));assert.deepEqual(A.getRange(),{start:100,end:200});
assert.equal(A.setRange(200,100),false);assert.deepEqual(A.getRange(),{start:100,end:200});
assert.equal(A.setRange(0,32*86400000),false);
A.select(b);assert.equal(A.getCursor(),b);A.select(null);assert.equal(A.getCursor(),null);
assert.deepEqual(A.diagnostics(),{instances:0,pending:0,hoverPending:false,hoverFrame:false});
const channel=(value,status="full",first=a,last=b)=>({value,status,first_at:first,last_at:last});
const bucket={start:a,end:b,channels:Object.fromEntries(["pv1","pv2","battery_discharge_total","grid_import_total","load_energy_total","battery_charge_total","grid_export_total"].map(k=>[k,channel(1)]))};
assert.equal(A.energyReading(bucket,"pv").value,2);
assert.equal(A.energySummary([bucket]).totals.pv,2);
assert.equal(A.energySummary([bucket]).covered,1);
assert.equal(A.energySummary([{...bucket,channels:{}}]).covered,0);
assert.equal(A.energySummary([{...bucket,channels:Object.fromEntries(Object.keys(bucket.channels).map(k=>[k,channel(0)]))}]).covered,1);
assert.equal(A.energySummary([{...bucket,channels:{...bucket.channels,pv2:channel(1,"partial",a,c)}}]).covered,0);
assert.equal(A.energyReading({...bucket,channels:{...bucket.channels,pv2:channel(null)}},"pv").value,null);
assert.equal(A.energyReading({...bucket,channels:{...bucket.channels,grid_import_total:channel(0)}},"grid_import_total").value,0);
assert.equal(A.energySummary([{...bucket,channels:{...bucket.channels,grid_import_total:channel(0,"partial")}}]).totals.pv,null);
console.log("RAKURS_ENERGY_PROFILE_MATCHED_COVERAGE_AND_ZERO=PASS");
console.log("RAKURS_PRODUCT_CHART_EXACT_MICROSECONDS_GAPS_PALETTE_RANGE=PASS");

const summary={matched_buckets:1,full_buckets:1,expected_buckets:1,matched_seconds:3600,expected_seconds:3600,incoming_kwh:10,outgoing_kwh:9,residual_kwh:1,channels:{pv1:4,pv2:2,grid_import_total:3,battery_discharge_total:1,load_energy_total:5,grid_export_total:1,battery_charge_total:3}};
const flow=A.balanceFlowModel(summary);
assert.equal(flow.total,10);assert.deepEqual(flow.flows.at(-1),{key:"residual",label:"Нев’язка обліку",side:"out",value:1});
assert.equal(flow.flows.filter(f=>f.side==="in").reduce((s,f)=>s+f.value,0),10);
assert.equal(flow.flows.filter(f=>f.side==="out").reduce((s,f)=>s+f.value,0),10);
assert.equal(A.balanceFlowModel({...summary,residual_kwh:0}),null);
assert.equal(A.balanceFlowModel({...summary,channels:{...summary.channels,pv1:null}}),null);
assert.equal(A.balanceFlowModel({...summary,matched_buckets:0}),null);
const negative={...summary,outgoing_kwh:11,residual_kwh:-1,channels:{...summary.channels,load_energy_total:7}};
assert.equal(A.balanceFlowModel(negative).flows.at(-1).side,"in");
const zero={...summary,incoming_kwh:0,outgoing_kwh:0,residual_kwh:0,channels:Object.fromEntries(Object.keys(summary.channels).map(k=>[k,0]))};
assert.equal(A.balanceFlowModel(zero).total,0);
const compared=A.balanceComparison(summary,zero);
assert.equal(compared.comparable,true);assert.equal(compared.rows[0].delta,4);assert.equal(compared.rows[0].percent,null);
const partial=A.balanceComparison({...summary,matched_seconds:1800,full_buckets:0},zero);
assert.equal(partial.comparable,false);assert.equal(partial.rows[0].delta,null);
assert.equal(A.balanceComparison(summary,summary).rows[0].percent,0);
console.log("RAKURS_V68_BALANCE_LEDGER_AND_COMPARISON=PASS");

// V73: CSV preserves exact timestamps, signed decimals, nulls and text safety.
assert.equal(A.csvCell("-12.3456789",true),'"-12.3456789"');
assert.equal(A.csvCell("=1+1"),'"\'=1+1"');
assert.equal(A.csvCell("  @SUM(1)",true),'"\'  @SUM(1)"');
assert.equal(A.csvCell('a"b'),'"a""b"');
assert.equal(A.csvCell(null,true),'""');
const exportText=A.seriesCSV([{label:"PV",key:"pv_power",points:[p(a,"1.000000001"),p(b,null),p(c,"-2.10")]}],"кВт");
assert(exportText.startsWith("\ufeffobserved_at_utc"));
assert(exportText.includes(a)&&exportText.includes(b)&&exportText.includes(c));
assert(exportText.includes('"1.000000001"')&&exportText.includes('"-2.10"'));
assert.equal(exportText.trimEnd().split("\r\n").length,4);
assert(A.energyCSV([bucket]).includes("start_utc,end_utc"));
assert.equal(A.energyCSV([bucket]).trimEnd().split("\r\n").length,7);
const prefKey=A.legendKey(["PV","АКБ"]);
assert.deepEqual(A.legendPreferences({[prefKey]:["АКБ","unknown"]},prefKey,["PV","АКБ"]),{"АКБ":false});
assert.deepEqual(A.legendPreferences({[prefKey]:"АКБ"},prefKey,["PV","АКБ"]),{});
assert.equal(A.legendKey(["PV"]),null);
console.log("RAKURS_V73_CSV_EXACT_AND_LEGEND_VALIDATION=PASS");

const calKeys=["pv","pv1","pv2","battery_discharge_total","grid_import_total","load_energy_total","battery_charge_total","grid_export_total"];
const partialCal={counter_scope:"branch_gross_sum",start:"2026-12-07T00:00:00Z",end:"2026-12-08T00:00:00Z",expected_hours:24,
 channels:Object.fromEntries(calKeys.map(k=>[k,{state:"partial",value:null,available_kwh:12,complete_hours:12,expected_hours:24}])),
 common:{matched_hours:6,channels:Object.fromEntries(calKeys.map(k=>[k,6]))}};
assert.equal(A.energyReading(partialCal,"load_energy_total").value,12);
assert.equal(A.energyReading(partialCal,"load_energy_total").status,"partial");
assert.equal(A.energyReading(partialCal,"load_energy_total").first_at,null);
assert.equal(A.energySummary([partialCal]).totals.load_energy_total,6);
assert.equal(A.energySummary([partialCal]).hours,6);
assert.equal(A.energySummary([partialCal]).seconds,21600);
assert.equal(A.energySummary([{...partialCal,common:{matched_hours:0,channels:null}}]).totals.pv,null);
assert.equal(A.energyReading({...partialCal,channels:{load_energy_total:{state:"estimated",value:0,complete_hours:24,expected_hours:24}}},"load_energy_total").value,0);
assert.equal(A.energyReading({...partialCal,channels:{load_energy_total:{state:"estimated",value:9,complete_hours:23,expected_hours:24}}},"load_energy_total").value,null);
console.log("RAKURS_V108_BRANCH_PROFILE_COMMON_HOURS=PASS");


 // V111: physical measurements remain distinct. Nearby readings are labelled context only.
 const t1="2026-12-08T08:22:42.412004Z",t2="2026-12-08T08:22:42.900894Z";
 const raw=(t,v,extra={})=>({observed_at_utc:t,value_decimal:v,quality:"good",...extra});
 const lookup=(rows,t,near=true)=>A.cursorReading(A.cursorIndex(rows),t,near);
 const peer=raw(t2,1242);
 assert.equal(lookup([peer],t1,false),null);
 assert.deepEqual(lookup([peer],t1),{point:peer,offsetUs:488890});
 assert.deepEqual(lookup([raw(t1,1304)],t2),{point:raw(t1,1304),offsetUs:-488890});
 assert.deepEqual(lookup([raw(t1,null),peer],t1),{point:raw(t1,null),offsetUs:0});
 assert.equal(lookup([raw(t2,null)],t1),null);
 assert.equal(lookup([raw(t2,1242,{quality:"partial"})],t1),null);
 assert.equal(lookup([raw(t2,1242,{source_kind:"physical_batch_coordinate"})],t1),null);
 assert.equal(lookup([raw(t2,1242,{source_kind:"common_interval_mean"})],t1),null);
 assert.equal(lookup([raw(t2,1242,{bucket_id:1})],t1),null);
 assert.equal(lookup([raw(t2,1242,{breakBefore:true})],t1),null);
 assert.equal(lookup([raw("2026-12-08T08:22:44.412005Z",1)],t1),null);
 assert.equal(lookup([raw("2026-12-08T08:22:44.412004Z",0)],t1).point.value_decimal,0);
 assert.equal(lookup([raw("2026-12-08T08:22:41.412004Z",1),raw("2026-12-08T08:22:43.412004Z",2)],t1),null);
 assert.equal(lookup([peer,raw(t2,999)],t1),null);
 assert.deepEqual(lookup([raw(t1,0),peer],t1),{point:raw(t1,0),offsetUs:0});
 console.log("RAKURS_V111_CURSOR_CONTEXT=PASS");

{
 // V115: the shared selection updates actions and details, not just a marker.
 const fs=require("node:fs"),path=require("node:path");
 const appSource=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/app-parallel-twin-20261125.js"),"utf8");
 const wrapper=appSource.slice(appSource.indexOf("function multiDeviceChart("),appSource.indexOf("function legacyMultiDeviceChart("));
 const left="2026-12-08T10:10:13.938570Z",right="2026-12-08T10:10:14.517292Z";
 const missing="2026-12-08T10:10:15.000001Z";
 const lo=Date.parse(left)-1000,hi=Date.parse(missing)+1000;
 const makePoint=(stamp,value,extra={})=>({observed_at_utc:stamp,value_decimal:value,...extra});
 const a1=makePoint(left,0),a2=makePoint(right,2),gap=makePoint(missing,null);
 assert.equal(A.archivePointAt([a1,a2,gap],left),a1);
 assert.equal(A.archivePointAt([a1,a1],left),null);
 assert.equal(A.archivePointAt([gap],missing),null);
 assert.equal(A.archivePointAt([a2],left),null);
 assert.equal(A.archivePointAt([makePoint(left,1,{source_kind:"physical_batch_coordinate"})],left),null);
 assert.equal(A.archivePointAt([makePoint(left,1,{source_kind:"common_interval_mean"})],left),null);
 assert.equal(A.cursorInRange(right,lo,Date.parse(right)),true);
 assert.equal(A.cursorInRange(null,lo,hi),false);
 assert.equal(A.cursorInRange(left,Date.parse(right),hi),false);
 let options,opened=[],details=[];
 function element(tag,cls="",txt=""){return {tag,cls,textContent:txt,childNodes:[],appendChild(n){this.childNodes.push(n);return n;},replaceChildren(...n){this.childNodes=n;},setAttribute(){}};}
 const add=(host,...nodes)=>{nodes.forEach(n=>host.appendChild(n));return host;};
 const api={...A,available:()=>true,getCursor:()=>left};
 const fn=new Function("productCharts","element","add","makeProductChart","openArchivePoint","createEmpty","legacyMultiDeviceChart",wrapper+";return multiDeviceChart;")(
  ()=>api,element,add,o=>{options=o;return element("graph");},(...args)=>opened.push(args),()=>element("empty"),()=>{throw Error("Unexpected fallback");});
 const lines=[{label:"Deye 1",key:"pv_power",points:[a1,gap],archive:{key:"pv_power",device:"deye1"}},{label:"Deye 2",key:"pv_power",points:[a2],archive:{key:"pv_power",device:"deye2"}}];
 const host=fn(lines,"кВт",lo,hi,stamp=>details.push(stamp));
 const controls=host.childNodes.at(-1),[b1,b2]=controls.childNodes;
 assert.equal(options.sync,true);assert.equal(b1.disabled,false);assert.equal(b2.disabled,true);
 options.onLinkedSelect(right);
 assert.equal(b1.disabled,true);assert.equal(b2.disabled,false);assert.equal(details.at(-1),right);
 b1.onclick();b2.onclick();assert.deepEqual(opened,[["pv_power",right,"deye2"]]);
 options.onLinkedSelect(missing);assert.equal(b1.disabled,true);assert.equal(b2.disabled,true);
 options.onLinkedSelect(null);assert.equal(details.at(-1),null);assert.equal(b1.disabled,true);assert.equal(b2.disabled,true);
 controls.childNodes.at(-1).onclick();assert.equal(options.initialStamp,null);assert.equal(options.preserveEmptySelection,true);
 options.onLinkedSelect("2026-12-09T00:00:00Z");assert.equal(details.at(-1),null);assert.equal(b1.disabled,true);assert.equal(b2.disabled,true);
 assert.ok(appSource.includes("onLinkedSelect:pick"));
 console.log("RAKURS_V115_LINKED_CURSOR_ACTIONS=PASS");
}

// V156: domain-relative preview and attributable exports, with missing != zero.
const vc=A.exportContext([{key:"grid_l1_voltage",label:"Deye №2 · L1",device_key:"deye_inverter_2"}],"В",A.micros(a),A.micros(b),"#/grid");
assert(vc.filename.includes("rakurs-grid-grid-l1-voltage-deye-inverter-2-"));
assert(vc.filename.includes("2026-")||vc.filename.includes("2025-"));
assert.equal(vc.series[0],"Deye №2 · L1");
assert.deepEqual(A.previewColumns([[0,1],[47,8],[47.1,9],[70,null],[100,2]],100,100),[{x:0,min:1,max:1},{x:47,min:8,max:9},{x:99,min:2,max:2}]);
const intervalExport=A.seriesCSV([{label:"Load",key:"load_power",points:[{...p(a,null),quality:"estimated",source_kind:"common_interval_mean"},{...p(b,0),quality:"estimated",source_kind:"common_interval_mean"}]}],"кВт");
assert(intervalExport.includes(',"","missing","common_interval_mean"'));
assert(intervalExport.includes(',"0","estimated","common_interval_mean"'));
console.log("RAKURS_V156_EXPORT_PREVIEW_CONTRACT=PASS");

// Linked zoom is absolute UTC, not equal percentages on different domains.
assert.deepEqual(A.linkedZoom([0,100],[0,100],{start:25,end:75}),{start:25,end:75});
assert.deepEqual(A.linkedZoom([0,100],[50,150],{start:25,end:75}),{start:0,end:25});
assert.deepEqual(A.linkedZoom([0,100],[-50,50],{start:25,end:75}),{start:75,end:100});
assert.equal(A.linkedZoom([0,100],[100,200],{start:25,end:75}),null);
assert.equal(A.linkedZoom([0,100],[80,150],{start:25,end:75}),null);
assert.deepEqual(A.linkedZoom([0,100],[50,150],{start:0,end:100}),{start:0,end:100});
assert.equal(A.linkedZoom([0,100],[0,100],{start:80,end:20}),null);
console.log("RAKURS_V166_ABSOLUTE_LINKED_ZOOM=PASS");

{
 const local="2026-11-25T02:16:18.000786+02:00";
 const rows=[p(c,-2),p("invalid",3),p(local,null),p(a,0),p(b,4)];
 const ordered=A.cursorIndex(rows).indexed;
 assert.deepEqual(ordered.map(x=>x.stamp),[a,b,b,c]);
 assert.deepEqual(ordered.map(x=>x.t-origin),[0,1,1,2]);
 assert.deepEqual(A.points(rows,origin).data,[[0,0],[1,null],[1,4],[2,-2]]);
 assert.equal(A.cursorReading(A.cursorIndex(rows),local).point,rows[4]);
}

{
 const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
 const context={window:{}};
 vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-archive-routes.js"),"utf8"),context);
 const filter=context.window.RakursArchiveRoutes.conditionalArchivePoints;
 const times=["2026-12-14T21:46:27.717512Z","2026-12-14T21:46:37.758466Z","2026-12-14T21:46:48.741095Z","2026-12-14T21:46:59.439631Z"];
 const ids=[1271477,1271506,1271534,1271538];
 const candidates=ids.flatMap((frame_id,i)=>Array.from({length:17},(_,j)=>({
   frame_id,signal_id:j===16?null:j+1,signal_key:j===16?null:"signal"+j,
   observed_at_utc:times[i],candidate_signal_value:j===16?null:String(i),quality:"conditional_unapproved"
 })));
 const report={format:"rakurs.conditional-candidate.v1",scope:"V1066_R12_TRANSIENT",rows:68,signals:64,frames:4,
    import_available:false,aggregate_eligible:false,firmware_compatibility_proven:false,database_writes:0,quality:"conditional_unapproved",candidates};
 const lo=Date.parse(times[0]),hi=Date.parse(times[3]);
 const pts=filter(report,"signal0",1,lo,hi);
 assert.equal(pts.length,4);
 assert.equal(pts[0].value_decimal,"0");
 assert.equal(filter(report,"signal0",2,lo,hi).length,0);
 assert.equal(filter(report,"signal0",1,lo-10000,lo-1).length,0);
 assert.equal(filter(report,"signal0",1,lo,lo).length,1);
 assert.equal(filter(report,"absent",1,lo,hi).length,0);
 assert.equal(filter({...report,aggregate_eligible:true},"signal0",1,lo,hi).length,0);
 assert.equal(filter({...report,import_available:true},"signal0",1,lo,hi).length,0);
 assert.equal(filter({...report,candidates:candidates.slice(1)},"signal0",1,lo,hi).length,0);
 const scatter=A.conditionalScatter(Array.from(pts,x=>({...x,label:"Deye 1"})),lo*1000,hi*1000+999);
 assert.equal(scatter.length,4);
 assert.deepEqual(scatter[0].value,[512,0]);
 assert.equal(scatter[0].stamp,times[0]);
 assert.equal(scatter[0].frame_id,ids[0]);
 assert.equal(A.conditionalScatter([{...pts[0],quality:"good"}],lo*1000,hi*1000+999).length,0);
 assert.equal(A.conditionalScatter([{...pts[0],value_decimal:"NaN"}],lo*1000,hi*1000+999).length,0);
 assert.equal(A.conditionalScatter(pts,lo*1000,lo*1000+999).length,1);
 const normal=[p(times[0],"2",{quality:"good"})];
 assert.equal(A.cursorIndex(normal).indexed.length,1);
 assert(!A.seriesCSV([{label:"Verified",key:"signal0",points:normal}],"kW").includes("conditional_unapproved"));
 console.log("RAKURS_V1067_CONDITIONAL_SCATTER_SCOPE_AND_VERIFIED_SERIES_ISOLATION=PASS");
}

{
 const fs=require("node:fs"), path=require("node:path"), vm=require("node:vm");
 const dir=path.join(__dirname,"../deploy/rakurs/standalone/static");
 const M=require(path.join(dir,"rakurs-v7-model.js"));
 const app=fs.readFileSync(path.join(dir,"app.js"),"utf8");
 const archive=fs.readFileSync(path.join(dir,"rakurs-archive-routes.js"),"utf8");
 const format=app.slice(app.indexOf("function time(value)"),app.indexOf("function number(value)"));
 const alias=archive.match(/const fullTime=.*?;/)[0];
 const cursor=app.match(/const cursorText=exactTime.*?;/)[0];
 for(const model of [M,undefined]){
  for(const fraction of ["717512","000001","000000"]){
   const exactStamp="2026-12-14T21:46:27."+fraction+"Z";
   const result=vm.runInNewContext(format+alias+cursor+"[fullTime(exactStamp),cursorText]",{window:{RakursV7Model:model},exactStamp});
   for(const value of result)assert.equal(value.slice(value.indexOf("23:46:27")),"23:46:27"+(fraction==="000000"?"":"."+fraction));
  }
 }
 console.log("V1068_SINGLE_FRACTION=PASS");
}
