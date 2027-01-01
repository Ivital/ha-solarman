"use strict";
const assert=require("node:assert/strict");
const M=require("../deploy/rakurs/standalone/static/rakurs-v7-model.js");
// Public exact-time helper used by the archive evidence renderer.
assert.equal(M.historyMicros("2026-12-14T22:42:24.123456Z")-M.historyMicros("2026-12-14T22:42:24.123455Z"),1);
assert.ok(Number.isNaN(M.historyMicros("invalid")));
assert.notEqual(M.SERIES_COLORS.pv1,M.SERIES_COLORS.pv2,"PV arrays must be visually distinct");
assert.equal(M.SERIES_COLORS.pv2,"#EA580C");
assert.equal(M.historyMicros("2026-12-14T22:42:24Z"),Date.parse("2026-12-14T22:42:24Z")*1000);
const when="2026-11-25T00:16:18.000Z";
const row=(value,unit="кВт",timestamp=when)=>({
  value_decimal:value,unit,observed_at_utc:timestamp
});
const d1={slot_no:1,device_key:"deye_1",values:{
  pv_power:row(5.1),load_power:row(6.4),battery_power:row(-1.3),
  battery_soc:row(72,"%"),grid_power:row(0)
}};
const d2={slot_no:2,device_key:"deye_2",values:{
  pv_power:row(5.432),load_power:row(6.816),
  battery_power:row(-1.385),battery_soc:row(73.8,"%"),grid_power:row(0)
}};
const cfg={devices:[d1,d2],selectedDeviceKey:"deye_1",selectedSlotNo:1,
  status:{collector_active:false,physical_topology_verified:false,
    register_semantics_verified:false},now:Date.parse(when)+86_400_000};
let s=M.snapshot(cfg);
assert.equal(s.data_state,"archive");
assert.equal(s.devices.length,2);
assert.deepEqual(s.physical,{pv_arrays:2,inverters:2,load_nodes:1,
  battery_nodes:1,grid_nodes:1});
assert.equal(s.sources[0].reading.number,5.1);
assert.equal(s.sources[1].reading.number,5.432);
assert.equal(s.reports.load_power.reading.number,6.4);
assert.equal(s.reports.battery_soc.reading.number,72);
assert.equal(s.reports.grid_power.reading.number,0);
assert.equal(M.fmt(s.reports.grid_power.reading),"0 кВт");
assert.equal(s.reports.load_power.verified_system_total,false);
assert.equal(s.show_aggregate_pv,false);
assert.equal(s.reports.load_power.conflict,true);
assert.equal(s.reports.battery_soc.conflict,true);
assert(s.warnings.some(x=>x.includes("відрізняються")));
assert.equal(s.read_only,true);
console.log("V7_TOPOLOGY_TWO_PV_ONE_LOAD_ONE_BATTERY_ONE_GRID=PASS");
const coherent=(slot,pv,output,at=when)=>({slot_no:slot,device_key:"gen_"+slot,values:Object.fromEntries(Object.entries({pv_power:pv,output_power:output,battery_power:-2,grid_power:0,load_power:6}).map(([k,v])=>[k,{...row(v,"кВт",at),quality:"generated"}]))});
const ga=coherent(1,4,3),gb=coherent(2,4,3);
assert.deepEqual(M.inverterFlows(M.snapshot({devices:[ga,gb]})),[null,null]);
const real=d=>({...d,values:Object.fromEntries(Object.entries(d.values).map(([k,v])=>[k,{...v,quality:"good",register_verified:true,sign_verified:true}]))});
assert.deepEqual(M.inverterFlows(M.snapshot({devices:[real(ga),real(gb)]})).map(r=>r.number),[3,3]);
assert.deepEqual(M.inverterFlows(M.snapshot({devices:[ga,coherent(2,4,5)]})),[null,null]);
assert.deepEqual(M.inverterFlows(M.snapshot({devices:[ga,coherent(2,4,3,"2026-11-25T00:16:18.000001Z")]})),[null,null]);
assert.deepEqual(M.inverterFlows(M.snapshot({devices:[ga,{...gb,values:{...gb.values,output_power:row(3)}}]})),[null,null]);
assert.deepEqual(M.inverterFlows(M.snapshot({devices:[ga]})),[null,null]);
console.log("V7_OUTPUT_REQUIRES_REAL_VERIFIED_REGISTER=PASS");
const firstSelection=s;
s=M.snapshot({...cfg,devices:[d2,d1],selectedDeviceKey:"deye_2"});
assert.deepEqual(s.reports,firstSelection.reports);
assert.deepEqual(s.sources,firstSelection.sources);
assert.equal(s.sharedDevice.device_key,d1.device_key);
console.log("V7_SHARED_NODES_INDEPENDENT_OF_DEVICE_PICKER=PASS");
let empty=M.snapshot({devices:[],fallbackValues:{},now:Date.parse(when)});
assert.equal(empty.sources.length,2);
assert(empty.sources.every(x=>x.device===null&&!x.reading.valid));
assert.equal(empty.data_state,"missing");
assert.equal(M.fmt(empty.reports.load_power.reading),"—");
const zero=M.read({grid_power:row("0")},"grid_power",d1);
const missing=M.read({grid_power:{value_decimal:null,unit:"кВт"}},
  "grid_power",d1);
assert.equal(zero.valid,true);
assert.equal(zero.number,0);
assert.equal(missing.valid,false);
assert.equal(M.fmt(missing),"—");
assert.equal(M.read({pv_power:row("not a number")},"pv_power",d1).valid,false);
assert.equal(M.read({pv_power:row("Infinity")},"pv_power",d1).valid,false);
for(const invalid of [" ", "\t",false,true,[],[1],{},"0x10",Infinity]){
  assert.equal(M.read({pv_power:row(invalid)},"pv_power",d1).valid,false);
  assert.equal(M.batteryEstimate({battery_soc:row(72,"%")},invalid,20).energyKwh,null);
}
assert.equal(M.read({pv_power:row("0E-9")},"pv_power",d1).number,0);
assert.equal(M.read({pv_power:row("-1.25e-3")},"pv_power",d1).number,-.00125);
console.log("RAKURS_MODEL_DECIMAL_VALIDATION=PASS");
console.log("V7_MISSING_IS_NOT_ZERO_AND_NO_SYNTHETIC_DEVICE=PASS");
s=M.snapshot({...cfg,now:Date.parse(when)+30000,
  status:{collector_active:true,physical_topology_verified:true,
    register_semantics_verified:false}});
assert.equal(s.data_state,"archive",
  "Realtime must not be claimed without firmware/register verification");
s=M.snapshot({...cfg,now:Date.parse(when)+30000,
  status:{collector_active:true,physical_topology_verified:true,
    register_semantics_verified:true}});
assert.equal(s.data_state,"archive","Global flags cannot validate unverified or conflicting readings");
const verified=Object.fromEntries(Object.entries(d1.values).map(([key,val])=>[key,{...val,register_verified:true}]));
const good=[{...d1,values:verified},{...d2,values:verified}];
const liveStatus={collector_active:true,physical_topology_verified:true,register_semantics_verified:true};
assert.equal(M.snapshot({...cfg,devices:good,now:Date.parse(when)+30000,status:liveStatus}).data_state,"live");
const staleOne={...good[1],values:{...verified,pv_power:{...verified.pv_power,observed_at_utc:"2026-11-24T00:00:00Z"}}};
assert.equal(M.snapshot({...cfg,devices:[good[0],staleOne],now:Date.parse(when)+30000,status:liveStatus}).data_state,"archive");
s=M.snapshot({...cfg,now:Date.parse(when)+86_400_000,
  status:{collector_active:true,physical_topology_verified:true,
    register_semantics_verified:true}});
assert.equal(s.data_state,"archive","Stale samples cannot be live");
console.log("V7_ALL_PHYSICAL_AND_FRESHNESS_GATES_REQUIRED=PASS");
const points=[
 {value_decimal:"0",unit:"кВт",observed_at_utc:"2026-11-25T00:00:00Z"},
 {value_decimal:"3.2",unit:"кВт",observed_at_utc:"2026-11-25T00:10:00Z"},
 {value_decimal:null,unit:"кВт",observed_at_utc:"2026-11-25T00:20:00Z"},
 {value_decimal:"NaN",unit:"кВт",observed_at_utc:"2026-11-25T00:30:00Z"}
];
assert.deepEqual(M.normalizeHistory(points).map(p=>p.number),[0,3.2]);
assert.equal(M.historicalValue(points,"2026-11-25T00:11:00Z").number,3.2);
assert.equal(M.historicalValue(M.normalizeHistory(points),"2026-11-25T00:11:00Z").number,3.2,
  "Already-normalized history must be safe to use for V7 SVG snapshot playback");
assert.equal(M.historicalValue(points,"2026-11-25T01:00:00Z"),null,
  "Must not carry old historical values beyond the bounded time tolerance");
console.log("V7_HISTORY_NEAREST_WITH_TOLERANCE_NO_FABRICATION=PASS");
assert(!M.snapshot(cfg).sources[0].reading.register_verified);
assert.equal(M.read({pv_power:{...row(5),register_address:512}},"pv_power",d1)
  .register_verified,false);
console.log("V7_UNVERIFIED_REGISTERS_REMAIN_UNVERIFIED=PASS");

const failedD2={...d2,values:{},telemetry_error:true};
const partial=M.snapshot({...cfg,devices:[d1,failedD2],
  fallbackValues:{load_power:row(999),battery_soc:row(99,"%")}});
assert.equal(partial.sources[1].reading.valid,false);
assert.equal(partial.reports.load_power.reading.number,6.4);
assert(partial.warnings.some(x=>x.includes("Не вдалося прочитати покази Deye №2")));
const failedSelected=M.snapshot({...cfg,devices:[{...d1,values:{},telemetry_error:true},d2],
  selectedDeviceKey:"deye_1",fallbackValues:{load_power:row(888)}});
assert.equal(failedSelected.reports.load_power.reading.valid,false,
  "Legacy unscoped fallback must never impersonate missing selected-device readings");
const unidentified=M.snapshot({devices:[],fallbackValues:{load_power:row(8)}});
assert.equal(unidentified.reports.load_power.reading.scope,"unscoped");
assert(unidentified.warnings.some(x=>x.includes("Немає підтвердженої прив'язки")));
console.log("V7_PARTIAL_API_FAILURE_NEVER_RELABELS_FALLBACK_AS_DEVICE=PASS");

const generatedDevice={...d1,values:Object.fromEntries(Object.entries(d1.values).map(([key,val])=>[key,{...val,quality:"generated",register_verified:true}]))};
const generated=M.snapshot({...cfg,devices:[generatedDevice,good[1]],now:Date.parse(when)+30000,status:liveStatus});
assert.equal(generated.generated,true);
assert.equal(generated.data_state,"archive");
assert.notEqual(generated.sources[0].reading.quality,"generated");
assert.equal(M.normalizeHistory([{timestamp:when,number:1,quality:"generated"}])[0].quality,"generated");
console.log("V7_ARCHIVE_PROVENANCE_RETAINED=PASS");

assert.deepEqual(M.sharedFlow(M.snapshot(cfg).reports.battery_power,"battery_power"),{direction:"forward",label:"Заряд"});
const discharge=[{...d1,values:{...d1.values,battery_power:row(1.38)}},{...d2,values:{...d2.values,battery_power:row(1.4)}}];
assert.deepEqual(M.sharedFlow(M.snapshot({...cfg,devices:discharge}).reports.battery_power,"battery_power"),{direction:"reverse",label:"Розряд"});
assert.equal(M.sharedFlow(M.snapshot({...cfg,devices:[d1,discharge[1]]}).reports.battery_power,"battery_power").direction,"unknown");
assert.equal(M.sharedFlow(M.snapshot(cfg).reports.grid_power,"grid_power").direction,"none");
assert.equal(M.sharedFlow(M.snapshot({}).reports.battery_power,"battery_power").label,"Немає даних");
console.log("RAKURS_SIGNED_BATTERY_DIRECTION=PASS");

const micro=[row(1,"кВт","2026-11-25T00:16:18.000100Z"),row(2,"кВт","2026-11-25T00:16:18.000786Z")];
assert.equal(M.historicalValue(micro,"2026-11-25T00:16:18.000786Z",0).number,2);
assert.equal(M.historicalValue(micro,"2026-11-25T00:16:18.000101Z",0),null);
assert.equal(M.pairEnergy,undefined,"retired equal-counter inference must stay removed");
for(const n of [0,-1.2345,12.3456,1234567.89])for(const digits of [0,1,2,3])assert.equal(M.pretty(n,digits),n.toLocaleString("uk-UA",{maximumFractionDigits:digits}));
assert.equal(M.pretty(-0,2),"0");assert.equal(M.pretty(-1e-12,2),"0");assert.equal(M.pretty(-0.01,2),"-0,01");
const stamp="2026-11-25T00:16:18.000786Z";
assert.equal(M.ukTime(stamp),new Date(stamp).toLocaleString("uk-UA",{timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"}));
console.log("RAKURS_EXACT_MICROSECOND_AND_RETIRED_PAIR_ENERGY=PASS");

const episodePoints=[0,1,2,3,4,5,10,11,12].map((minute,i)=>row([4,11,12,9,8,7,12,13,14][i],"кВт",new Date(Date.UTC(2026,10,25,0,minute)).toISOString()));
const episodes=M.evaluateEpisodes(episodePoints,{direction:"above",threshold:10,hysteresis:2,delaySeconds:60,maxGapSeconds:90});
assert.equal(episodes.length,2);assert.equal(episodes[0].state,"recovered");assert.equal(episodes[0].durationSeconds,180);assert.equal(episodes[1].state,"open");assert.equal(episodes[1].durationSeconds,120);
const broken=M.evaluateEpisodes([row(11,"кВт","2026-11-25T00:00:00Z"),row(12,"кВт","2026-11-25T00:10:00Z")],{direction:"above",threshold:10,hysteresis:1,delaySeconds:60,maxGapSeconds:90});assert.equal(broken.length,0);
console.log("RAKURS_ALARM_EPISODES_DELAY_HYSTERESIS_AND_GAP=PASS");

assert.equal(M.evaluateEpisodes([row(11,"кВт","2026-11-25T00:00:00Z"),row(null,"кВт","2026-11-25T00:01:00Z"),row(12,"кВт","2026-11-25T00:02:00Z")],{direction:"above",threshold:10,hysteresis:1,delaySeconds:60,maxGapSeconds:180}).length,0);

const estimate=M.batteryEstimate({battery_soc:row(72,"%"),battery_power:row(2,"кВт"),battery_soh:row(98,"%")},"20","20");assert.equal(estimate.energyKwh,10.4);assert.equal(estimate.hours,null);assert.equal(estimate.soh,98);assert.equal(M.batteryEstimate({battery_soc:row(72,"%"),battery_power:row(-2,"кВт")},"20","20").hours,null);assert.equal(M.batteryEstimate({battery_soc:row(72,"%")},"","20").energyKwh,null);

// Adaptive visual power scaling is not a new measurement.
const displayFlow=(number,unit="кВт",direction="forward")=>M.flowAppearance({valid:true,number,unit},direction);
assert.equal(displayFlow(0),null);
assert.equal(displayFlow(4,"кВт","unknown"),null);
assert.equal(displayFlow(4,"A"),null);
assert.deepEqual(displayFlow(1),displayFlow(1000,"Вт"));
assert.deepEqual(displayFlow(-4,"кВт","reverse"),displayFlow(4));
assert(displayFlow(10).width>=displayFlow(1).width);
assert(displayFlow(10).speed>displayFlow(1).speed);
assert.deepEqual(displayFlow(40),displayFlow(400));
console.log("RAKURS_MONITOR_FLOW_APPEARANCE=PASS");

assert.equal(M.flowAppearance({valid:true,quality:"conflicting",number:5,unit:"кВт"},"forward"),null);
const vm=require("node:vm"),fs=require("node:fs"),path=require("node:path");
const browser={RakursV7Model:M,localStorage:{getItem:()=>null}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-v7.js"),"utf8"),{window:browser});
for(const mobile of [false,true]){
 const standard=browser.RakursV7.geometry(mobile,"standard"),holo=browser.RakursV7.geometry(mobile,"holo");
 assert.notEqual(JSON.stringify(standard.nodes),JSON.stringify(holo.nodes));
 for(const scene of [standard,holo]){
  assert.equal(Object.keys(scene.nodes).length,7);
  for(const id of ["pv1","pv2","inv1","inv2","battery","load","grid"])assert(scene.nodes[id]);
  assert.equal(scene.paths.length,7);
 }
}
console.log("RAKURS_MONITOR_DISTINCT_LAYOUTS=PASS");

// Differences require two comparable exact-frame reports; no time interpolation.
const conflictSnap=M.snapshot(cfg);
assert.equal(conflictSnap.reports.battery_soc.comparison.status,"aligned");
assert(Math.abs(conflictSnap.reports.battery_soc.comparison.delta-1.8)<1e-9);
assert.equal(conflictSnap.reports.battery_soc.reading.confidence,"unverified");
assert.equal(conflictSnap.reports.battery_soc.reading.measured_at_utc,conflictSnap.reports.battery_soc.reading.observed_at_utc);
const shifted={...d2,values:{...d2.values,battery_soc:row(73.8,"%","2026-11-25T00:16:18.000001Z")}};
assert.deepEqual(M.snapshot({...cfg,devices:[d1,shifted]}).reports.battery_soc.comparison,{status:"unaligned",delta:null,unit:"%"});
assert.equal(M.snapshot({...cfg,devices:[d1,shifted]}).reports.battery_soc.conflict,false,"Different microseconds cannot establish a numerical discrepancy");
const shiftedVerified={...good[1],values:{...verified,battery_soc:{...verified.battery_soc,observed_at_utc:"2026-11-25T00:16:18.000001Z"}}};
assert.equal(M.snapshot({...cfg,devices:[good[0],shiftedVerified],now:Date.parse(when)+30000,status:liveStatus}).data_state,"archive","Unaligned common reports must not certify a live system frame");
const badUnit={...d2,values:{...d2.values,grid_power:row(0,"V")}};
const incompatible=M.snapshot({...cfg,devices:[d1,badUnit]}).reports.grid_power;
assert.equal(incompatible.conflict,false);
assert.equal(incompatible.comparison.status,"unit_mismatch");
assert.equal(M.sharedFlow(incompatible,"grid_power").direction,"unknown");

assert.equal(M.snapshot({...cfg,devices:[d1]}).reports.battery_soc.comparison.status,"missing");
assert.equal(M.snapshot({...cfg,devices:[d1,{...d2,values:{...d2.values,battery_soc:row(73.8,"V")}}]}).reports.battery_soc.comparison.status,"unit_mismatch");
console.log("RAKURS_SHARED_REPORT_COMPARISON_EXACT_FRAME=PASS");

const defaultPrefs=M.overviewPreferences(null);
assert.deepEqual(defaultPrefs.kpiOrder,["pv","load","battery","grid","generator"]);
assert.deepEqual(defaultPrefs.series,["pv1","pv2","load","battery","grid","generator","soc"]);
assert.equal(defaultPrefs.seriesVersion,4);
assert.deepEqual(M.overviewPreferences({series:defaultPrefs.series.filter(k=>k!=="generator"),seriesVersion:3}).series,defaultPrefs.series);
const oldDefault=["pv1","pv2","load","soc"];
assert.deepEqual(M.overviewPreferences({series:oldDefault}).series,defaultPrefs.series);
assert.deepEqual(M.overviewPreferences({series:[...oldDefault].reverse()}).series,defaultPrefs.series);
assert.deepEqual(M.overviewPreferences({series:oldDefault,seriesVersion:2}).series,defaultPrefs.series);
assert.deepEqual(M.overviewPreferences({series:oldDefault,seriesVersion:3}).series,oldDefault);
assert.deepEqual(M.overviewPreferences({series:["grid","soc"]}).series,["grid","soc"]);
assert.deepEqual(M.overviewPreferences({series:[],seriesVersion:3}).series,[]);
console.log("RAKURS_GRID_AND_BATTERY_VISIBLE_DEFAULT_AND_MIGRATION=PASS");
assert.equal(defaultPrefs.playbackSpeed,1200);
const malformedPrefs=M.overviewPreferences({kpiOrder:["grid","grid","bogus","pv"],hiddenKpis:["pv","pv","unknown"],series:["bad","soc","soc"],hours:-1,motion:"false",chartDensity:"invalid",playbackSpeed:0,scene:"invalid"});
assert.deepEqual(malformedPrefs.kpiOrder,["grid","pv","load","battery","generator"]);
assert.deepEqual(malformedPrefs.hiddenKpis,["pv"]);
assert.deepEqual(malformedPrefs.series,["soc"]);
assert.equal(malformedPrefs.hours,24);
assert.equal(malformedPrefs.motion,true);
assert.equal(malformedPrefs.chartDensity,"normal");
assert.equal(malformedPrefs.playbackSpeed,1200);
assert.equal(malformedPrefs.scene,"standard");
assert.deepEqual(M.overviewPreferences(JSON.parse(JSON.stringify(malformedPrefs))),malformedPrefs);
console.log("RAKURS_OVERVIEW_PREFERENCES_VALIDATION=PASS");
for(const [key,label,value,expected] of [
 ["grid_power","Імпорт · сума звітів",2.783,"import"],["grid_power","Експорт",-1,"export"],
 ["grid_power","Малий імпорт · без анімації",.026,"import"],["grid_power","Нульова потужність",0,"idle"],
 ["battery_power","Заряд",-2.3,"charge"],["battery_power","Малий розряд",.026,"discharge"],
 ["battery_power","Напрямок невідомий",3,"unknown"]]){
 assert.equal(M.uiExchangeState({valid:true,number:value},{label},key),expected);
}
assert.equal(M.uiExchangeState({valid:false,number:0},{label:"Нульова потужність"},"grid_power"),"unknown");
console.log("RAKURS_OVERVIEW_EQUIPMENT_STATES=PASS");

const coherentBalance=M.frameBalance(M.snapshot({devices:[ga,gb]}));
assert.equal(coherentBalance.state,"available");
assert.equal(coherentBalance.incoming,8);
assert.equal(coherentBalance.outgoing,8);
assert.equal(coherentBalance.residual,0);
assert.equal(coherentBalance.review,false);
assert.equal(coherentBalance.physical_verified,false);
assert.equal(M.frameBalance(M.snapshot(cfg)).state,"conflict");
assert.equal(M.frameBalance(M.snapshot({devices:[ga]})).state,"missing");
assert.equal(M.frameBalance(M.snapshot({devices:[ga,coherent(2,4,3,"2026-11-25T00:16:18.000001Z")]})).state,"unaligned");
const altered=[ga,gb].map(d=>({...d,values:{...d.values,load_power:row(3)}}));
assert.equal(M.frameBalance(M.snapshot({devices:altered})).residual,3);
assert.equal(M.frameBalance(M.snapshot({devices:altered})).review,true);
console.log("RAKURS_V62_EXACT_FRAME_BALANCE=PASS");

assert.deepEqual(M.overviewModulePreferences(null),{order:"energy-first",weather:true,energy:true});
assert.deepEqual(M.overviewModulePreferences({order:"energy-first",weather:false,energy:"false",other:"ignored"}),{order:"energy-first",weather:false,energy:true});
assert.deepEqual(M.overviewModulePreferences({order:"bad",weather:0,energy:false}),{order:"energy-first",weather:true,energy:false});
console.log("RAKURS_V73_OVERVIEW_MODULE_PREFERENCES=PASS");

assert.equal(M.overviewPreferences(null).mobileKpis,false);
assert.equal(M.overviewPreferences({mobileKpis:true}).mobileKpis,true);
assert.equal(M.overviewPreferences({mobileKpis:"true"}).mobileKpis,false);
console.log("RAKURS_V74_MOBILE_KPI_PREFERENCE=PASS");

// V86.8: independent fresh physical data is visible, but cannot certify site totals.
{
 const stamp="2026-12-04T21:40:00Z",now=Date.parse(stamp)+30000;
 const make=(slot,at)=>({slot_no:slot,device_key:"physical_"+slot,values:Object.fromEntries(["pv_power","load_power","battery_power","grid_power","battery_soc"].map(key=>[key,{value_decimal:key==="pv_power"?slot:1,unit:key==="battery_soc"?"%":"кВт",observed_at_utc:at,quality:"good",ingest_source:"rakurs_verified_decoder",register_verified:true,report_only:["load_power","battery_power","grid_power"].includes(key)}]))});
 const view=M.snapshot({devices:[make(1,stamp),make(2,"2026-12-04T21:40:15Z")],status:{collector_active:true},now});
 assert.equal(view.data_state,"live");assert.equal(view.system_verified,false);assert.equal(view.show_aggregate_pv,true);
 assert.equal(view.reports.grid_power.reading.report_only,true);assert.equal(M.sharedFlow(view.reports.grid_power,"grid_power").direction,"unknown");
 assert.equal(M.frameBalance(view).state,"missing");
}

// V86.10: the shared reference must not follow alternating wire timestamps.
{
 const now=Date.parse("2026-12-05T00:00:30Z");
 const make=(slot,stamp,value)=>({slot_no:slot,device_key:"stable_"+slot,values:{load_power:{value_decimal:value,unit:"кВт",observed_at_utc:stamp,quality:"good",ingest_source:"rakurs_verified_decoder",register_verified:true,report_only:true}}});
 const a=make(1,"2026-12-05T00:00:00Z",1.25),b=make(2,"2026-12-05T00:00:15Z",2.5);
 const cfg={devices:[a,b],now,status:{collector_active:true}};
 assert.equal(M.snapshot(cfg).reports.load_power.reading.number,1.25);
 assert.equal(M.snapshot({...cfg,devices:[b,a]}).reports.load_power.reading.device_key,"stable_1");
 assert.equal(M.snapshot({...cfg,devices:[b]}).reports.load_power.reading.valid,false);
 assert.equal(M.snapshot({...cfg,now:now+180000}).reports.load_power.reading.quality,"archive");
 assert.equal(M.snapshot({...cfg,devices:[make(1,"2026-12-05T00:00:20Z",1.35),b]}).reports.load_power.reading.number,1.35);
 console.log("RAKURS_V86_10_STABLE_SHARED_REFERENCE=PASS");
}

// V87: independent direction of a real report, not site aggregation.
{
 const now=Date.parse("2026-12-05T00:00:30Z"), stamp="2026-12-05T00:00:10Z";
 const row=(value,report_only=true)=>({value_decimal:value,unit:"кВт",observed_at_utc:stamp,quality:"good",ingest_source:"rakurs_verified_decoder",register_verified:true,report_only});
 const make=(slot,bat=-1)=>({slot_no:slot,device_key:"flow_"+slot,values:{grid_power:row(1.5),load_power:row(1.3),battery_power:row(bat),output_power:row(-.2,false),pv_power:row(0,false)}});
 const cfg={devices:[make(1),make(2)],now,status:{collector_active:true}};
 const snap=M.snapshot(cfg);
 assert.equal(M.reportedFlow(snap,"grid_power").direction,"reverse");
 assert.equal(M.reportedFlow(snap,"load_power").direction,"forward");
 assert.equal(M.reportedFlow(snap,"battery_power").direction,"forward");
 assert.equal(M.reportedInverterFlows(snap)[0].number,-.2);
 assert.equal(M.frameBalance(snap).state,"missing");assert.equal(snap.system_verified,false);
 assert.equal(M.reportedFlow(M.snapshot({...cfg,devices:[make(1,1),make(2,1)]}),"battery_power").direction,"reverse");
 assert.equal(M.reportedFlow(M.snapshot({...cfg,devices:[make(1,1),make(2,-2)]}),"battery_power").direction,"unknown");
 assert.equal(M.reportedFlow(M.snapshot({...cfg,devices:[make(1,.01),make(2,.01)]}),"battery_power").direction,"none");
 assert.equal(M.reportedFlow(M.snapshot({...cfg,now:now+180000}),"grid_power").direction,"unknown");
 assert.equal(M.reportedFlow(M.snapshot({...cfg,status:{}}),"load_power").direction,"unknown");
 assert.deepEqual(M.reportedInverterFlows(M.snapshot({...cfg,now:now+180000})),[null,null]);
 assert.equal(M.reportedFlow(M.snapshot({...cfg,devices:[make(2)]}),"grid_power").direction,"none");
 assert.equal(M.pvFlow(snap,snap.sources[0].reading),"none");
 assert.equal(M.reportedFlow(M.snapshot({...cfg,devices:[make(1,1),make(2,2)]}),"battery_power").direction,"unknown");
 console.log("RAKURS_V87_PHYSICAL_REPORT_DIRECTIONS=PASS");
}


// V90: approximate branch-sum balance is never a verified site total.
// Construct synthetic *test fixtures* with physical report metadata; not
// production measurements or proof of an electrical topology.
{
 const start="2026-12-05T08:58:00.000001Z",edge="2026-12-05T08:58:30.000001Z";
 const device=(slot,stamp,values)=>({slot_no:slot,kind:"inverter",serial_number:"fixture-"+slot,device_key:"d"+slot,
 values:Object.fromEntries(Object.entries(values).map(([key,value])=>[key,{value_decimal:value,unit:"кВт",observed_at_utc:stamp,
 quality:"good",ingest_source:"rakurs_verified_decoder",register_verified:true,report_only:key!=="pv_power"}]))});
 const a=device(1,start,{pv_power:.296,load_power:.956,battery_power:.669,grid_power:0});
 const b=device(2,edge,{pv_power:.377,load_power:1.103,battery_power:.734,grid_power:0});
 const snap=(devices,now=Date.parse(edge)+1000,status={collector_active:true})=>M.snapshot({devices,now,status});
 const balance=M.provisionalBalance(snap([a,b]));
 assert.equal(balance.state,"available");
 assert.equal(balance.estimated,true);
 assert.equal(balance.physical_verified,false);
 assert.equal(balance.span_seconds,30);
 assert.equal(balance.first_at,start);
 assert.equal(balance.at,edge);
 assert(Math.abs(balance.residual-.017)<1e-9);
 assert(Math.abs(balance.totals.load_power-2.059)<1e-9);
 assert.equal(balance.totals.grid_power,0);
 assert.equal(M.frameBalance(snap([a,b])).state,"missing");
 const modify=(key,changes)=>({...b,values:{...b.values,[key]:{...b.values[key],...changes}}});
 for(const bad of [
   modify("grid_power",{value_decimal:null}),
   modify("grid_power",{unit:"Вт"}),
   modify("pv_power",{quality:"simulated"}),
   modify("pv_power",{value_decimal:-1}),
   modify("load_power",{report_only:false}),
   modify("battery_power",{register_verified:false}),
   modify("battery_power",{ingest_source:"archive_import"}),
   modify("pv_power",{observed_at_utc:"2026-12-05T08:58:30.000002Z"}),
   {...b,serial_number:a.serial_number},{...b,device_key:a.device_key},{...b,kind:"archive"},{...b,telemetry_error:true}
 ])assert.equal(M.provisionalBalance(snap([a,bad])).state,"unavailable");
 assert.equal(M.provisionalBalance(snap([a])).state,"unavailable");
 assert.equal(M.provisionalBalance(snap([a,b],Date.parse(edge)-1)).state,"unavailable");
 assert.equal(M.provisionalBalance(snap([a,b],Date.parse(start)+121000)).state,"unavailable");
 assert.equal(M.provisionalBalance(snap([a,b],Date.parse(edge)+1000,{})).state,"unavailable");
}
console.log("RAKURS_V90_PROVISIONAL_BALANCE_PHYSICAL_PAIR_AND_MICROSECOND_GATE=PASS");

// Collector state must never imply that the physical pair is available.
const missingPair=M.snapshot({devices:[],status:{collector_active:true}});
assert.equal(M.systemProjection(missingPair).state,"missing_pair");
assert.deepEqual(M.systemProjection(missingPair).values,{});
assert.equal(M.telemetryState(missingPair).link,"Опитування активне");
assert.equal(M.telemetryState(missingPair).data,"Немає даних");
assert.equal(M.telemetryState(M.snapshot({devices:[],status:{collector_active:false}})).link,"Опитування неактивне");

// Shared display and freshness retain signed zero, exact microseconds and missing values.
assert.equal(M.formatNumber("2.874",3),"2,874");
assert.equal(M.formatNumber(" ",3),"—");
assert.equal(M.pairedMetricText({valid:true,number:2.874,unit:"кВт"}),"2,874 кВт");
assert.equal(M.displayTime("2026-12-10T10:00:00.123456Z").endsWith(".123456"),false);
assert.ok(/12:00:00$/.test(M.displayTime("2026-12-10T10:00:00.123456Z")));
const freshnessClock=Date.parse("2026-12-10T10:02:00Z");
const f1=M.readingFreshness({valid:true,number:0,sample_times_utc:["2026-12-10T10:00:00Z","2026-12-10T10:01:59Z"]},freshnessClock);
assert.equal(f1.state,"fresh");assert.equal(f1.oldest_seconds,120);
assert.equal(M.readingFreshness({valid:true,sample_times_utc:["2026-12-10T09:59:59.999999Z"]},freshnessClock).state,"stale");
assert.equal(M.readingFreshness({valid:true,observed_at_utc:"2026-12-10T10:02:00.000001Z"},freshnessClock).state,"invalid_time");
assert.equal(M.readingFreshness({valid:true,sample_times_utc:[]},freshnessClock).state,"missing");
assert.equal(M.readingFreshness({valid:false,number:0},freshnessClock).state,"missing");
console.log("RAKURS_V166_SHARED_FORMAT_AND_FRESHNESS=PASS");

// Approved overview presentation is independent of the measurement model.
assert.equal(M.uiMetric(1200,"Вт"),"1,200 кВт");
assert.equal(M.uiMetric(0,"кВт·год"),"0,000 кВт·год");
assert.equal(M.uiMetric(null,"кВт"),"—");
assert.equal(M.uiTime("2026-12-14T12:00:00Z"),"14.12.2026 · 14:00:00");
assert.equal(M.uiTime("2026-07-14T12:00:00Z"),"14.07.2026 · 15:00:00");
assert.equal(M.uiBalanceReview({state:"available",residual:.049,incoming:1}).severity,"normal");
assert.equal(M.uiBalanceReview({state:"available",residual:.05,incoming:.5}).severity,"danger");
assert.equal(M.uiBalanceReview({state:"available",residual:-.03,incoming:0}).pct,null);
// Inverter losses (p3_0195) are decoded from the same power registers, so the
// status is judged on the raw residual; losses and the remainder are display only.
{
  const lossy=M.uiBalanceReview({state:"available",residual:.214,incoming:2.2},null,{kw:.214});
  assert.equal(lossy.severity,"danger");
  assert.equal(lossy.lossKw,.214);
  assert.equal(lossy.afterLossKw,undefined);
  assert.equal(M.uiBalanceReview({state:"available",residual:.03,incoming:2.2},null,{kw:.03}).severity,"normal");
  assert.equal(M.uiBalanceReview({state:"available",residual:.08,incoming:2.2},null,{kw:.08}).severity,"warning");
  assert.ok(Math.abs(lossy.pct-100*.214/2.2)<1e-9);
  assert.equal(M.uiBalanceReview({state:"available",residual:.214,incoming:2.2}).severity,"danger");
  assert.equal(M.uiBalanceReview({state:"available",residual:.214,incoming:2.2},null,{kw:-1}).lossKw,null);
  assert.equal(M.uiBalanceReview({state:"available",residual:.6,incoming:2.2},null,{kw:.2}).severity,"danger");
}
// The status is judged on the deviation from the usual night residual (own
// supply of both inverters) once a history baseline exists.
{
  const normal=M.uiBalanceReview({state:"available",residual:.37,incoming:3.4},null,null,{kw:.36});
  assert.equal(normal.severity,"normal");
  assert.equal(normal.baselineKw,.36);
  assert.ok(Math.abs(normal.deviationKw-.01)<1e-9);
  assert.ok(Math.abs(normal.pct-100*.37/3.4)<1e-9);
  assert.equal(M.uiBalanceReview({state:"available",residual:.37,incoming:3.4}).severity,"danger");
  assert.equal(M.uiBalanceReview({state:"available",residual:.48,incoming:3.4},null,null,{kw:.36}).severity,"warning");
  assert.equal(M.uiBalanceReview({state:"available",residual:.9,incoming:3.4},null,null,{kw:.36}).severity,"danger");
  assert.equal(M.uiBalanceReview({state:"available",residual:.02,incoming:3.4},null,null,{kw:.36}).severity,"danger");
  assert.equal(M.uiBalanceReview({state:"available",residual:.37,incoming:3.4},null,null,{kw:-1}).baselineKw,null);
  assert.equal(M.uiBalanceReview({state:"available",residual:.37,incoming:3.4},null,null,null).deviationKw,null);
}
// Battery estimate: manual values win; otherwise the configured passport.
{
  const passport={state:"configured",profile:{nominal_kwh:30.72,recommended_dod_pct:90}};
  assert.deepEqual(M.batteryEstimateDefaults({},passport),{capacity:30.72,reserve:10,source:"passport"});
  assert.deepEqual(M.batteryEstimateDefaults({capacity:25,reserve:20},passport),{capacity:25,reserve:20,source:"manual"});
  assert.deepEqual(M.batteryEstimateDefaults({reserve:30},passport),{capacity:30.72,reserve:30,source:"mixed"});
  assert.deepEqual(M.batteryEstimateDefaults({},null),{capacity:null,reserve:null,source:null});
  assert.deepEqual(M.batteryEstimateDefaults({},{state:"not_configured"}),{capacity:null,reserve:null,source:null});
}
assert.deepEqual(M.uiBalanceComparison(0,0),{incomingWidth:0,outgoingWidth:0,direction:"equal"});
assert.deepEqual(M.uiBalanceComparison(4,3),{incomingWidth:100,outgoingWidth:75,direction:"incoming"});
assert.deepEqual(M.uiBalanceComparison(2,4),{incomingWidth:50,outgoingWidth:100,direction:"outgoing"});
assert.equal(M.uiBalanceComparison(null,3),null);
assert.equal(M.uiBalanceComparison(-1,3),null);
assert.equal(M.uiPowerSign(-.331,"battery"),"Заряд");
assert.equal(M.uiPowerSign(1,"grid"),"Імпорт");
assert.equal(M.uiPowerSign(null,"grid"),"");
assert.deepEqual(M.uiSampleStats([{number:500,unit:"Вт"},{number:1.5,unit:"кВт"},{number:null,unit:"кВт"},{number:2,unit:"V"}],"load"),{min:.5,max:1.5,mean:1,count:2});
assert.equal(M.uiSampleStats([{number:101,unit:"%"}],"soc"),null);
for(const hours of [1,3,6,12,24,72,168])assert.equal(M.overviewPreferences({hours}).hours,hours);
const peakHour={start:Date.parse("2026-12-19T10:00:00Z"),end:Date.parse("2026-12-19T11:00:00Z"),total:3};
assert.deepEqual(M.uiForecastPeak([{...peakHour,total:null},peakHour],"2026-12-19"),peakHour);
assert.equal(M.uiForecastPeak([peakHour],"2026-12-20"),null);
assert.equal(M.overviewModulePreferences({order:"weather-first"}).order,"weather-first");
{
 const now=Date.parse("2026-12-14T12:00:00Z"),iso=t=>new Date(t).toISOString();
 const slot=(i,kw)=>({start_utc:iso(now+i*3600000),end_utc:iso(now+(i+1)*3600000),kw});
 const model=M.uiForecastDays({state:"available",provider:"Open-Meteo",updated_at_utc:iso(now),arrays:[{slot:1,hours:[slot(0,1),slot(2,3)]},{slot:2,hours:[slot(0,2),slot(2,4)]}]},now);
 assert.equal(model.state,"available");assert.equal(model.hours.length,3);assert.equal(model.hours[1].total,null);assert.equal(model.days[0].total,10);assert.equal(model.days[0].commonHours,2);
 assert.equal(M.uiForecastDays({state:"available",provider:"Open-Meteo",updated_at_utc:iso(now-1800000),arrays:[]},now).state,"stale");
 const weather={state:"weather_only",provider:"MET Norway",updated_at_utc:iso(now-60000),arrays:[],weather:{hours:[{...slot(0,null),temperature_2m:2}]}};
 const pv={state:"available",provider:"NOAA GFS",power_scope:"dc_pv_potential",updated_at_utc:iso(now-3600000),model_cycle_utc:iso(now-6*3600000),arrays:[{slot:1,hours:[{...slot(0,0),gti_w_m2:0},{...slot(1,1),gti_w_m2:100}]},{slot:2,hours:[slot(0,2),slot(1,null)]}]};
 const separate=M.uiForecastDays(weather,now,pv);
 assert.equal(separate.state,"available");assert.equal(separate.weatherProvider,"MET Norway");assert.equal(separate.pvProvider,"NOAA GFS");assert.equal(separate.pvUpdated,now-3600000);assert.equal(separate.weatherUpdated,now-60000);
 assert.equal(separate.days[0].total,2);assert.equal(separate.days[0].pv1,1);assert.equal(separate.days[0].commonHours,1);assert.equal(separate.hours[1].total,null);assert.equal(separate.days[0].gti,.1);
 const stale=M.uiForecastDays(weather,now,{...pv,model_cycle_utc:iso(now-19*3600000)});
 assert.equal(stale.state,"available");assert.equal(stale.pvState,"stale");assert.equal(stale.days[0].total,null);assert.equal(stale.days[0].tempMin,2);
 const noWeather=M.uiForecastDays(null,now,pv);assert.equal(noWeather.pvState,"available");assert.equal(noWeather.weatherState,"unavailable");assert.equal(noWeather.days[0].total,2);
 assert.equal(M.uiForecastDays(weather,now,null).days[0].total,null);
}
console.log("RAKURS_APPROVED_OVERVIEW_UI_CONTRACT=PASS");
// CT MASTER that sees only part of the grid supply is flagged as suspect.
{
  const M2=M;
  const report=(ct,sum)=>({scenarios:{master_external_ct:{totals:{grid:{positive_kwh:ct}}},native_branch_sum:{totals:{grid:{positive_kwh:sum}}}}});
  assert.equal(M2.siteRollupCtCheck(report(29.68,55.91)).state,"suspect");
  assert.equal(M2.siteRollupCtCheck(report(54,55.91)).state,"consistent");
  assert.equal(M2.siteRollupCtCheck(report(null,55.91)).state,"unknown");
  assert.equal(M2.siteRollupCtCheck(report(0,.2)).state,"unknown");
  console.log("RAKURS_CT_MASTER_COVERAGE_CHECK=PASS");
}
