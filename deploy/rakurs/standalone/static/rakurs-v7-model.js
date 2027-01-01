"use strict";
/* Rakurs V7 — pure, read-only quality and provenance adapter.
   Public model is deliberately independent of DOM and server availability. */
(function(root,factory){
  const model=factory();
  if(typeof module==="object"&&module.exports)module.exports=model;
  if(root)root.RakursV7Model=model;
})(typeof window!=="undefined"?window:undefined,function(){
  const POWER_KEYS=["pv_power","load_power","battery_power","grid_power"];
  const SHARED_KEYS=["load_power","battery_power","grid_power","battery_soc"];
  const ARCHIVE_PAIR_KEYS=[...POWER_KEYS,"battery_soc"],verifiedArchivePairs=new WeakSet();
  const LABELS={pv_power:"Генерація",load_power:"Офіс",
    battery_power:"Акумулятор",grid_power:"Мережа",battery_soc:"Рівень заряду"};
  const NUM=v=>{
    if(typeof v!=="number"&&typeof v!=="string")return null;
    if(typeof v==="string"&&!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(v.trim()))return null;
    const n=Number(v);
    return Number.isFinite(n)?n:null;
  };
  function date(input){
    if(!input)return null;
    const d=new Date(input);
    if(!Number.isFinite(d.getTime()))return null;
    const fraction=String(input).match(/\.(\d{1,6})(?:Z|[+-]\d{2}:\d{2})$/i);
    const micro=fraction?fraction[1].padEnd(6,"0").slice(3):"000";
    return d.toISOString().replace(/Z$/,micro+"Z");
  }
  function read(values,key,device){
    const item=values&&typeof values==="object"?values[key]:undefined;
    const number=NUM(item?.value_decimal);
    const measured_at_utc=date(item?.observed_at_utc);
    let unit=String(item?.unit||((key==="battery_soc")?"%":"кВт"));
    // Never convert watts implicitly; retain the reported unit and its scale.
    const registerAddress=item?.register_address??item?.modbus_address??null;
    const reported_quality=String(item?.quality||"unknown");
    return Object.freeze({
      key,number,unit,reported_quality,
      valid:number!==null,
      observed_at_utc:measured_at_utc,measured_at_utc,
      confidence:number===null?"missing":item?.register_verified===true&&measured_at_utc?"register_verified":"unverified",
      device_key:device?.device_key||null,
      slot_no:device?.slot_no||null,
      register_address:registerAddress,
      report_only:item?.report_only===true,
      physical_source:item?.ingest_source==="rakurs_verified_decoder",
      sign_verified:item?.sign_verified===true&&item?.register_verified===true,
      register_verified:item?.register_verified===true,
      scope:device?.device_key?"device_report":"unscoped"
    });
  }
  function lastOf(items){
    const dates=items.map(item=>date(item?.observed_at_utc)).filter(Boolean);
    return dates.length?dates.sort().at(-1):null;
  }
  function fresh(ts,now){
    if(!ts)return false;
    const age=now-Date.parse(ts);
    return age>=-60000&&age<=120000;
  }
  const numericFormats=new Map();
  function pretty(number,decimals=2){
    if(number===null||!Number.isFinite(number))return "—";
    let formatter=numericFormats.get(decimals);
    if(!formatter){formatter=new Intl.NumberFormat("uk-UA",{maximumFractionDigits:decimals});numericFormats.set(decimals,formatter);}
    const formatted=formatter.format(number);
    return formatted==="-0"?"0":formatted;
  }
  function formatNumber(value,decimals=2){return pretty(NUM(value),decimals);}
  // Presentation only: fixed decimals never feed accounting, lookup or CSV.
  const fixedFormats=new Map();
  function uiNumber(value,decimals=3){
    const n=NUM(value);if(n===null)return "—";
    let formatter=fixedFormats.get(decimals);
    if(!formatter){formatter=new Intl.NumberFormat("uk-UA",{minimumFractionDigits:decimals,maximumFractionDigits:decimals});fixedFormats.set(decimals,formatter);}
    const out=formatter.format(n);
    return out===formatter.format(-0)?formatter.format(0):out;
  }
  const SERIES_COLORS=Object.freeze({pv1:"#EAB308",pv2:"#EA580C",load:"#3B82F6",battery:"#22C55E",grid:"#A855F7",generator:"#EC4899",soc:"#06B6D4"});
  const UI_UNITS=Object.freeze({"W":["кВт",3,.001],"Вт":["кВт",3,.001],"kW":["кВт",3,1],"кВт":["кВт",3,1],
    "Wh":["кВт·год",3,.001],"Вт·год":["кВт·год",3,.001],"kWh":["кВт·год",3,1],"кВт·год":["кВт·год",3,1],"кВт⋅год":["кВт·год",3,1],
    "V":["В",1,1],"В":["В",1,1],"A":["А",2,1],"А":["А",2,1],"Hz":["Гц",2,1],"Гц":["Гц",2,1],
    "°C":["°C",1,1],"%":["%",1,1],"cos φ":["cos φ",3,1]});
  function uiMetric(value,unit){
    const n=NUM(value);if(n===null)return "—";
    const raw=String(unit||"").trim();
    const spec=Object.hasOwn(UI_UNITS,raw)?UI_UNITS[raw]:null;
    if(!spec)return pretty(n,3)+(raw?" "+raw:"");
    const [label,decimals,scale]=spec,shown=uiNumber(n*scale,decimals);
    return shown+(label==="cos φ"?"":" "+label);
  }
  function uiReading(item){return item?.valid?uiMetric(item.number,item.unit):"—";}
  function uiTime(value){
    const stamp=date(value);if(!stamp)return value?"Некоректна дата":"Немає часу вимірювання";
    const parts=Object.fromEntries(preciseKyivFormat.formatToParts(new Date(stamp)).map(p=>[p.type,p.value]));
    return parts.day+"."+parts.month+"."+parts.year+" · "+parts.hour+":"+parts.minute+":"+parts.second;
  }
  function fmt(item){
    return item&&item.valid?pretty(item.number)+(item.unit?" "+item.unit:""):"—";
  }
  function pairedMetricText(item){
    return item?.valid?formatNumber(item.number,item.unit==="%"?2:3)+(item.unit?" "+item.unit:""):"—";
  }
  const preciseKyivFormat=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit"});
  function displayTime(value){
    const stamp=date(value);if(!stamp)return value?"Некоректна дата":"Немає часу вимірювання";
    // Shown to the second; the exact microsecond stays in the data and titles.
    return preciseKyivFormat.format(new Date(stamp));
  }
  // Archive cursors keep the exact stored microsecond: it identifies the record.
  function displayTimeExact(value){
    const stamp=date(value);if(!stamp)return value?"Некоректна дата":"Немає часу вимірювання";
    const fraction=stamp.slice(20,26);
    return preciseKyivFormat.format(new Date(stamp))+(fraction!=="000000"?"."+fraction:"");
  }
  // UI diagnostic thresholds are independent of the server's wire-evidence
  // thresholds. They never affect pairedBalance/topologyBalance acceptance.
  const DEFAULT_UI_BALANCE=Object.freeze({warnPct:2,dangerPct:5,floorKw:.05});
  function uiBalanceSettings(value){
    const v=value&&typeof value==="object"?value:{};
    const warn=NUM(v.warnPct),danger=NUM(v.dangerPct),floor=NUM(v.floorKw);
    if(warn===null||danger===null||floor===null||warn<0||danger<=warn||danger>100||floor<0||floor>240)return {...DEFAULT_UI_BALANCE};
    return {warnPct:warn,dangerPct:danger,floorKw:floor};
  }
  // The two inverters draw their own supply around the clock, so the residual
  // never settles at zero. When a history baseline is known (median residual
  // of full night hours without PV), the status is judged on the deviation
  // from it; otherwise on the full residual. p3_0195 is decoded from the same
  // power registers (battery + PV - inverter output), so it only explains the
  // residual and never takes part in the status.
  function uiBalanceReview(balance,settings,losses=null,baseline=null){
    const p=uiBalanceSettings(settings);
    const empty={severity:"missing",pct:null,settings:p,lossKw:null,baselineKw:null,deviationKw:null,deviationPct:null};
    if(balance?.state!=="available")return empty;
    const r=NUM(balance.residual),incoming=NUM(balance.incoming);
    if(r===null||incoming===null||incoming<0)return empty;
    const pct=incoming>0?100*r/incoming:null;
    const loss=NUM(losses?.kw),lossKw=loss!==null&&loss>=0&&loss<=incoming+p.floorKw?loss:null;
    const base=NUM(baseline?.kw??baseline),baselineKw=base!==null&&base>=0&&base<=240?base:null;
    const judged=baselineKw===null?r:r-baselineKw,judgedPct=incoming>0?100*judged/incoming:null;
    const severity=(judged===0||Math.abs(judged)<p.floorKw)?"normal":judgedPct===null?"warning":Math.abs(judgedPct)<=p.warnPct?"normal":Math.abs(judgedPct)<=p.dangerPct?"warning":"danger";
    return {severity,pct,settings:p,lossKw,baselineKw,deviationKw:baselineKw===null?null:judged,deviationPct:baselineKw===null?null:judgedPct};
  }
  // Compare on one common scale. Never turn unavailable readings into zero,
  // or imply that the residual is a measured load or loss.
  function uiBalanceComparison(incoming,outgoing){
    const a=NUM(incoming),b=NUM(outgoing);
    if(a===null||b===null||a<0||b<0)return null;
    const max=Math.max(a,b);
    return {incomingWidth:max?100*a/max:0,outgoingWidth:max?100*b/max:0,
      direction:a>b?"incoming":a<b?"outgoing":"equal"};
  }
  function uiPowerSign(value,key){
    const n=NUM(value);
    if(n===null)return "";
    if(key==="battery")return n===0?"Потік відсутній":n>0?"Розряд":"Заряд";
    if(key==="grid")return n===0?"Потік відсутній":n>0?"Імпорт":"Експорт";
    return "";
  }
  function uiSampleStats(points,id){
    let count=0,min=Infinity,max=-Infinity,sum=0;
    for(const p of points||[]){
      if(!Number.isFinite(p?.number))continue;
      const n=id==="soc"?(p.unit==="%"&&p.number>=0&&p.number<=100?p.number:null):
        ["кВт","kW"].includes(p.unit)?p.number:["Вт","W"].includes(p.unit)?p.number/1000:null;
      if(n===null)continue;
      count++;min=Math.min(min,n);max=Math.max(max,n);sum+=n;
    }
    return count?{count,min,max,mean:sum/count}:null;
  }
  function uiForecastPeak(hours,date){
    const valid=(hours||[]).filter(h=>Number.isFinite(h.start)&&Number.isFinite(h.end)&&
      h.end>h.start&&Number.isFinite(h.total)&&h.total>=0&&forecastDay(h.start)===date);
    if(!valid.length)return null;
    return valid.reduce((peak,h)=>h.total>peak.total?h:peak);
  }
  function uiBalanceParts(balance,fallbackTotals){
    if(balance?.state!=="available")return null;
    const t=balance.totals||fallbackTotals;
    if(!t)return null;
    const pv=NUM(t.pv_power),load=NUM(t.load_power),bat=NUM(t.battery_power),grid=NUM(t.grid_power);
    if([pv,load,bat,grid].some(v=>v===null)||pv<0||load<0)return null;
    const gen=balance.generator_source==="master_only"?NUM(t.generator_power):null;
    if(balance.generator_source==="master_only"&&gen===null)return null;
    const incoming=[["pv","Сонце",pv],["battery","Розряд АКБ",Math.max(0,bat)],["grid","Імпорт",Math.max(0,grid)],["generator","Генератор",gen===null?null:Math.max(0,gen)]];
    const outgoing=[["load","Офіс",load],["battery","Заряд АКБ",Math.max(0,-bat)],["grid","Експорт",Math.max(0,-grid)],["generator","Генератор · зворотний потік",gen===null?null:Math.max(0,-gen)]];
    const total=items=>items.reduce((sum,[,,v])=>sum+(v??0),0);
    if(Math.abs(total(incoming)-balance.incoming)>1e-7||Math.abs(total(outgoing)-balance.outgoing)>1e-7)return null;
    return {incoming,outgoing};
  }
  // Only the fixed MASTER phase report is a source for local voltage
  // presence. Keep physical power and voltage evidence independent.
  function uiVerifiedReading(snap,slot,key,units){
    const d=snap?.sources?.find(x=>x.slot===slot)?.device,r=read(d?.values,key,d);
    const age=snap?.now_utc_ms-Date.parse(r.observed_at_utc);
    return {...r,valid:!d?.telemetry_error&&r.valid&&r.physical_source&&r.register_verified&&r.reported_quality==="good"&&units.includes(r.unit)&&Number.isFinite(age)&&age>=-1000&&age<=120000};
  }
  function uiPhaseState(snap,prefix){
    const readings=[1,2,3].map(n=>uiVerifiedReading(snap,1,prefix+"_l"+n+"_voltage",["В","V"]));
    const valid=readings.every(r=>r.valid&&r.number>=0);
    const aligned=valid&&readings.every(r=>r.observed_at_utc===readings[0].observed_at_utc);
    // Existing Grid diagnostics use <=30 V and 180–260 V. These are
    // diagnostic voltage windows, not a declaration of grid compliance.
    if(!aligned)return {state:"unknown",readings,at:null};
    // A stopped generator still shows an induced 30–35 V on its open input,
    // so below 100 V the generator port counts as having no voltage.
    const lowLimit=prefix==="generator"?100:30;
    const low=readings.filter(r=>r.number<=lowLimit).length;
    return {state:low===3?"all_low":low>0?"partial_low":readings.every(r=>r.number>=180&&r.number<=260)?"present":"outside_window",readings,at:readings[0].observed_at_utc};
  }
  function uiMpptComparison(snap,slot,trackers){
    const connected=(trackers||[]).filter(t=>t.slot===slot&&t.strings>0);
    const total=uiVerifiedReading(snap,slot,"pv_power",["кВт","kW"]);
    const values=connected.map(t=>uiVerifiedReading(snap,slot,"pv"+t.mppt+"_power",["кВт","kW"]));
    if(!connected.length||!total.valid||total.number<0||values.some(r=>!r.valid||r.number<0||r.observed_at_utc!==total.observed_at_utc))return null;
    const sum=values.reduce((s,r)=>s+r.number,0);
    return {sum,total:total.number,residual:sum-total.number,at:total.observed_at_utc};
  }
  function readingFreshness(item,now){
    const stamps=Array.isArray(item?.sample_times_utc)?item.sample_times_utc:[item?.observed_at_utc];
    const ages=stamps.map(t=>{const us=historyMicros(t);return Number.isSafeInteger(us)&&Number.isFinite(now)?(now*1000-us)/1e6:null;});
    const state=!item?.valid||!stamps.length||ages.some(a=>a===null)?"missing":ages.some(a=>a<0)?"invalid_time":ages.every(a=>a<=120)?"fresh":"stale";
    return {state,ages,stamps:stamps.map(t=>date(t)),oldest_seconds:state==="missing"||state==="invalid_time"?null:Math.max(...ages)};
  }
  const kyivTimeFormat=new Intl.DateTimeFormat("uk-UA",{
    timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit",
    year:"numeric",hour:"2-digit",minute:"2-digit"
  });
  function ukTime(value){
    if(!date(value))return "Час відсутній";
    return kyivTimeFormat.format(new Date(value));
  }
  function quality(item,ctx){
    if(!item?.valid)return "missing";
    if(!item.observed_at_utc)return "unverified";
    if(ctx.isLive&&item.register_verified&&fresh(item.observed_at_utc,ctx.now))return "live";
    return "archive";
  }
  function differing(a,b){
    if(!a?.valid||!b?.valid)return false;
    if(a.unit!==b.unit||!a.observed_at_utc||a.observed_at_utc!==b.observed_at_utc)return false;
    // Compare numerical values only for the same exact frame and unit.
    // A difference between independent reports is not evidence of fault.
    const delta=Math.abs(a.number-b.number),scale=Math.max(Math.abs(a.number),Math.abs(b.number),1);
    return delta>Math.max(.15,.02*scale);
  }
  function reportDifference(reports){
    const a=(reports||[]).find(r=>Number(r.slot_no)===1),b=(reports||[]).find(r=>Number(r.slot_no)===2);
    if(!a?.valid||!b?.valid)return {status:"missing",delta:null,unit:null};
    if(a.unit!==b.unit)return {status:"unit_mismatch",delta:null,unit:null};
    if(!a.observed_at_utc||a.observed_at_utc!==b.observed_at_utc)return {status:"unaligned",delta:null,unit:a.unit};
    return {status:"aligned",delta:Math.abs(a.number-b.number),unit:a.unit};
  }
  // Independent latest samples can belong to a later capture. When the
  // overview has a wide pair, take each tracker channel from its PV frame.
  function pairedTrackers(device,core,index){
    const p=device.paired_snapshot;
    if(p.capture_layout!=="wide_v100")return {};
    const fields=p.devices[index].fields,stamp=core.pv_power.observed_at_utc;
    const result={};
    for(let n=1;n<=4;n++){
      for(const [kind,id,source,unit] of [["power",220+n,"W","кВт"],["voltage",223+2*n,"V","В"],["current",224+2*n,"A","А"]]){
        const key="pv"+n+"_"+kind,field="p3_"+String(id).padStart(4,"0"),f=fields[field],v=NUM(f?.value);
        result[key]=null;
        if(v===null||v<0||f.unit!==source||f.frame_id!==p.frame_ids[index]||
          historyMicros(f.observed_at_utc)!==historyMicros(stamp)||!/^[0-9a-f]{64}$/.test(f.mapping_revision||""))continue;
        result[key]=Object.freeze({signal_key:key,field_key:field,value_decimal:source==="W"?v/1000:v,
          observed_at_utc:stamp,frame_id:f.frame_id,paired_batch_id:p.batch_id,mapping_revision:f.mapping_revision,
          unit,quality:"good",ingest_source:"rakurs_verified_decoder",register_verified:true});
      }
    }
    return result;
  }
  function snapshot(config={}){
    const now=Number.isFinite(config.now)?config.now:Date.now();
    let devices=(Array.isArray(config.devices)?config.devices:[])
      .filter(d=>d&&[1,2].includes(Number(d.slot_no)))
      .sort((a,b)=>Number(a.slot_no)-Number(b.slot_no));
    const latestDevices=devices;
    const bySlot=new Map(devices.map(d=>[Number(d.slot_no),d]));
    const archivePair=config.archivePair&&verifiedArchivePairs.has(config.archivePair)&&devices.length===2&&
      devices.every((d,i)=>Number(d.slot_no)===i+1&&ARCHIVE_PAIR_KEYS.every(k=>d.values?.[k]===config.archivePair.devices[i][k]))?config.archivePair:null;
    const livePair=!archivePair&&config.status?.collector_active===true&&devices.length===2&&
      devices.every(d=>d.paired_snapshot===devices[0].paired_snapshot)?
      livePairProjection({devices,paired_mode:true,paired_snapshot:devices[0].paired_snapshot,data_state:"live",now_utc_ms:now}):null;
    if(livePair){
      devices=devices.map((d,i)=>({...d,values:{...d.values,...livePair.devices[i],...pairedTrackers(d,livePair.devices[i],i)}}));
      for(const d of devices)bySlot.set(Number(d.slot_no),d);
    }
    // One archive channel for the common bus, independent of the detail-page picker.
    const sharedDevice=devices[0]||null;
    const fallbackUnscoped=!sharedDevice&&Object.keys(config.fallbackValues||{}).length>0;
    const sources=[1,2].map(slot=>{
      const device=bySlot.get(slot);
      return {slot,device:device||null,reading:read(device?.values||{},"pv_power",device)};
    });
    const reports={};
    for(const key of SHARED_KEYS){
      const byDevice=devices.map(device=>read(device.values,key,device));
      const primary=byDevice[0]||read(config.fallbackValues||{},key,null);
      const comparison=archivePair||livePair?{status:"paired",delta:Math.abs(byDevice[0].number-byDevice[1].number),unit:byDevice[0].unit}:reportDifference(byDevice);
      reports[key]={
        key,reading:primary,
        reports:byDevice,conflict:comparison.status==="aligned"&&differing(byDevice.find(r=>Number(r.slot_no)===1),byDevice.find(r=>Number(r.slot_no)===2)),
        comparison,physical_node:"one",verified_system_total:false
      };
    }
    const validReadings=[
      ...sources.map(x=>x.reading),...SHARED_KEYS.map(key=>reports[key].reading)
    ].filter(item=>item.valid);
    const last=lastOf(validReadings);
    const generated=validReadings.some(item=>["generated","simulated","demo","synthetic"].includes(item.reported_quality));
    const reportedFresh=devices.length===2&&devices.every(d=>{
      return d.telemetry_error!==true&&["pv_power",...SHARED_KEYS].every(key=>{
        const item=read(d.values,key,d);
        return item.valid&&item.register_verified&&!["generated","simulated","demo","synthetic"].includes(item.reported_quality)&&fresh(item.observed_at_utc,now);
      });
    });
    // All three physical gates + firmware/register semantics must be verified.
    const systemVerified=Boolean(config.status?.collector_active===true&&
      config.status?.physical_topology_verified===true&&
      config.status?.register_semantics_verified===true&&reportedFresh&&
      SHARED_KEYS.every(key=>reports[key].comparison.status==="aligned"&&!reports[key].conflict));
    const freshPhysical=item=>item.valid&&item.physical_source&&item.register_verified&&item.reported_quality==="good"&&fresh(item.observed_at_utc,now);
    const partialLive=Boolean(config.status?.collector_active===true&&validReadings.some(freshPhysical));
    const isLive=systemVerified||partialLive;
    const ctx={isLive,now};
    for(const pv of sources)pv.reading={...pv.reading,quality:quality(pv.reading,ctx)};
    for(const key of SHARED_KEYS){
      const report=reports[key];
      // Use the fixed slot-1 reference for shared-node reports, consistently
      // with the equipment pages and history. Never switch based on poll order.
      // A stale/missing reference stays stale/missing, not a different device.
      if(report.reports.some(r=>r.report_only)){
        report.reading=read(bySlot.get(1)?.values,key,bySlot.get(1));
      }
      report.reading={...report.reading,
        quality:report.conflict?"conflicting":quality(report.reading,ctx)};
    }
    // Batteries and grid are shared but reports may refer to inverter-local shares.
    // Keep sources visible; do not sum two reports and never assert system totals.
    const warnings=[];
    if(fallbackUnscoped)warnings.push("Немає підтвердженої прив'язки архіву до конкретного Deye");
    if(devices.length<2)warnings.push("Не всі інвертори зареєстровані в архіві");
    for(const device of devices)if(device.telemetry_error===true)
      warnings.push("Не вдалося прочитати покази Deye №"+device.slot_no+" з API");
    for(const key of SHARED_KEYS){
      const r=reports[key];
      if(r.conflict)warnings.push("Покази вузла «"+LABELS[key]+"» від двох Deye відрізняються");
      else if(r.comparison.status==="unit_mismatch")warnings.push("Різні одиниці виміру вузла «"+LABELS[key]+"»");
      else if(r.comparison.status==="unaligned")warnings.push("Різні часові мітки вузла «"+LABELS[key]+"»");
    }
    const alignedPv=sources.every(x=>x.reading.valid&&x.reading.unit===sources[0].reading.unit&&
      x.reading.observed_at_utc&&sources[0].reading.observed_at_utc&&
      Math.abs(Date.parse(x.reading.observed_at_utc)-Date.parse(sources[0].reading.observed_at_utc))<=60000);
    // Even with aligned PV timestamps, a verified aggregate is still required.
    return Object.freeze({
      // When the collector is explicitly off, preserve the existing exact
      // archive calculation. A live or unknown collector cannot fall back.
      paired_mode:config.status?.collector_active!==false&&devices.some(d=>Object.prototype.hasOwnProperty.call(d,"paired_snapshot")),
      paired_snapshot:devices.length===2&&devices.every(d=>d.paired_snapshot===devices[0].paired_snapshot)
        ?devices[0].paired_snapshot:null,
      archive_pair:archivePair,archive_pair_requested:config.archivePairRequested===true,live_pair:livePair,latest_devices:latestDevices,
      devices,sharedDevice,source:"MySQL",data_state:isLive?"live":validReadings.length?"archive":"missing",
      updated_at_utc:last,now_utc_ms:now,generated,system_verified:systemVerified,
      collector_active:config.status?.collector_active===true?true:config.status?.collector_active===false?false:null,
      show_aggregate_pv:alignedPv&&devices.length===2&&devices[0].device_key!==devices[1].device_key&&devices.every(d=>!d.telemetry_error)&&sources.every(x=>freshPhysical(x.reading)&&x.reading.number>=0&&["кВт","kW"].includes(x.reading.unit)),
      pv_time_aligned:alignedPv,
      sources,reports,warnings,read_only:true,
      physical:{pv_arrays:2,inverters:2,load_nodes:1,battery_nodes:1,grid_nodes:1}
    });
  }
  // A numerical balance only when both PV sources and all common power reports
  // have identical timestamps, compatible units and no material disagreement.
  function frameBalance(snap){
    const missing={state:"missing",at:null,incoming:null,outgoing:null,residual:null,threshold:null,physical_verified:false};
    if(!snap||snap.devices.length!==2||snap.devices.some(d=>d.telemetry_error))return missing;
    const pvs=snap.sources.map(x=>x.reading),keys=["load_power","battery_power","grid_power"];
    const shared=keys.map(k=>snap.reports[k]);
    const values=[...pvs,...shared.flatMap(r=>r.reports)];
    if(values.length!==8||values.some(r=>!r?.valid||!r.observed_at_utc||r.report_only))return missing;
    if(values.some(r=>!["кВт","kW"].includes(r.unit)))return {...missing,state:"unit_mismatch"};
    const stamp=values[0].observed_at_utc;
    if(values.some(r=>r.observed_at_utc!==stamp))return {...missing,state:"unaligned"};
    // Treat even small opposite nonzero reports as incompatible directions.
    if(shared.some(r=>r.conflict||r.comparison.status!=="aligned"||
      (r.reports[0].number!==0&&r.reports[1].number!==0&&Math.sign(r.reports[0].number)!==Math.sign(r.reports[1].number))))
      return {...missing,state:"conflict",at:stamp};
    const pv=pvs[0].number+pvs[1].number,load=shared[0].reading.number,bat=shared[1].reading.number,grid=shared[2].reading.number;
    if(pvs.some(r=>r.number<0)||load<0)return {...missing,state:"invalid",at:stamp};
    const incoming=pv+Math.max(0,bat)+Math.max(0,grid),outgoing=load+Math.max(0,-bat)+Math.max(0,-grid);
    const residual=incoming-outgoing,threshold=Math.max(.2,.05*Math.max(incoming,outgoing));
    return {state:"available",at:stamp,incoming,outgoing,residual,threshold,review:Math.abs(residual)>threshold,physical_verified:false};
  }
  // V90: observational sum-of-branch hypothesis, not a commissioned site
  // meter. Only fresh physical reports from two distinct registered inverters
  // and a complete <=30 s span qualify. Never substitute an absent branch.
  function provisionalBalance(snap){
    const unavailable={state:"unavailable",physical_verified:false,estimated:true};
    if(!snap||snap.data_state!=="live"||snap.devices.length!==2)return unavailable;
    const devices=snap.devices;
    if(devices.some(d=>d.kind!=="inverter"||d.telemetry_error||!d.device_key||
      typeof d.serial_number!=="string"||!d.serial_number.trim())||
      Number(devices[0].slot_no)!==1||Number(devices[1].slot_no)!==2||
      devices[0].device_key===devices[1].device_key||devices[0].serial_number===devices[1].serial_number)return unavailable;
    const values=devices.map(d=>Object.fromEntries(POWER_KEYS.map(k=>[k,read(d.values,k,d)])));
    const reports=values.flatMap(v=>POWER_KEYS.map(k=>v[k]));
    const micros=t=>Date.parse(t)*1000+Number(t.slice(-4,-1));
    if(reports.some(r=>!r.valid||!r.physical_source||!r.register_verified||
      r.reported_quality!=="good"||!r.observed_at_utc||!["кВт","kW"].includes(r.unit)||
      (r.key!=="pv_power"&&!r.report_only)||
      (["pv_power","load_power"].includes(r.key)&&r.number<0)||
      Math.abs(r.number)>120))return unavailable;
    const stamps=reports.map(r=>micros(r.observed_at_utc)),lo=Math.min(...stamps),hi=Math.max(...stamps);
    const now=snap.now_utc_ms*1000;
    if(!Number.isFinite(now)||!stamps.every(Number.isFinite)||hi>now||now-lo>120000000||hi-lo>30000000)return unavailable;
    const sums=Object.fromEntries(POWER_KEYS.map(k=>[k,values[0][k].number+values[1][k].number]));
    const pv=sums.pv_power,load=sums.load_power,bat=sums.battery_power,grid=sums.grid_power;
    const incoming=pv+Math.max(0,bat)+Math.max(0,grid),outgoing=load+Math.max(0,-bat)+Math.max(0,-grid);
    const residual=incoming-outgoing,threshold=Math.max(.2,.05*Math.max(incoming,outgoing));
    return {state:"available",estimated:true,physical_verified:false,source_count:2,
      first_at:reports[stamps.indexOf(lo)].observed_at_utc,at:reports[stamps.indexOf(hi)].observed_at_utc,
      span_seconds:(hi-lo)/1000000,totals:sums,incoming,outgoing,residual,threshold,
      review:Math.abs(residual)>threshold};
  }
  // V96.6: consume only the server's same-batch, wire-verified estimate.
  // Do not present it as a certified site total, and do not fall back to
  // independently sampled live values when the explicitly requested batch fails.
  function pairedBalance(snap){
    const missing={state:"missing",estimated:true,physical_verified:false,paired:true};
    if(!snap?.paired_mode||snap.data_state!=="live"||snap.devices.length!==2||
      snap.devices.some(d=>d.telemetry_error))return missing;
    const p=snap.paired_snapshot,b=p?.provisional_balance;
    const wide=/^v100p_[0-9a-f]{32}$/.test(p?.batch_id||"");
    const legacy=/^v96p_[0-9a-f]{32}$/.test(p?.batch_id||"");
    const frameCount=wide?4:8;
    if(p?.state!=="available"||p.wire_verified!==true||p.aggregation_verified!==false||
      p.physical_loss_verified!==false||(!wide&&!legacy)||
      (wide?p.capture_layout!=="wide_v100":p.capture_layout!=null&&p.capture_layout!=="legacy_v96")||
      !Array.isArray(p.frame_ids)||p.frame_ids.length!==frameCount||
      new Set(p.frame_ids).size!==frameCount||p.frame_ids.some(n=>!Number.isSafeInteger(n)||n<=0)||
      !Array.isArray(p.device_keys)||p.device_keys.length!==2||
      p.device_keys.some((k,i)=>k!==snap.devices[i].device_key))return missing;
    if(b?.state!=="available"||b.estimated!==true||b.physical_verified!==false||
      b.source_count!==2||b.method!=="paired_physical_branch_sum_hypothesis"||
      !["native_grid_report","external_ct_report"].includes(b.grid_source))return missing;
    const lo=Date.parse(p.first_at),hi=Date.parse(p.at),now=snap.now_utc_ms;
    const span=NUM(p.span_seconds),bspan=NUM(b.span_seconds),bb=NUM(p.battery_bms_skew_seconds);
    const skews=["battery","bms","ac","load"].map(k=>NUM(p.pair_skew_seconds?.[k]));
    const core=wide?NUM(p.core_span_seconds):span,coreEnd=Date.parse(b.at);
    if(![lo,hi,now,coreEnd].every(Number.isFinite)||hi<lo||hi>now||now-lo>120000||
      span===null||span<0||span>5||Math.abs((hi-lo)/1000-span)>.002||
      core===null||core<0||core>span||coreEnd<lo||coreEnd>hi||Math.abs((coreEnd-lo)/1000-core)>.002||
      bspan!==core||b.first_at!==p.first_at||(!wide&&b.at!==p.at)||bb===null||bb<0||bb>5||
      skews.some(v=>v===null||v<0||v>2)||
      (wide&&(core>2||skews[0]!==core||skews[2]!==core||skews[3]!==core||bb<core||Math.abs(bb+skews[1]-span)>.002)))return {...missing,state:"unaligned"};
    const totals=Object.fromEntries(POWER_KEYS.map(k=>[k,NUM(b.totals?.[k])]));
    if(Object.values(totals).some(v=>v===null||Math.abs(v)>240)||
      totals.pv_power<0||totals.load_power<0)return {...missing,state:"invalid"};
    const {pv_power:pv,load_power:load,battery_power:bat,grid_power:grid}=totals;
    const incoming=pv+Math.max(0,bat)+Math.max(0,grid);
    const outgoing=load+Math.max(0,-bat)+Math.max(0,-grid);
    const residual=incoming-outgoing,threshold=Math.max(.2,.05*Math.max(incoming,outgoing));
    if([[incoming,b.incoming],[outgoing,b.outgoing],[residual,b.residual],[threshold,b.threshold]]
       .some(([v,w])=>NUM(w)===null||Math.abs(v-NUM(w))>1e-7))return {...missing,state:"invalid"};
    return {...missing,state:"available",batch_id:p.batch_id,first_at:p.first_at,at:b.at,
      span_seconds:core,totals,incoming,outgoing,residual,threshold,review:Math.abs(residual)>threshold};
  }
  // The server's complete, wire-verified native-grid batch must also
  // contain the exact per-device field evidence used by the plotted sums.
  // Never reuse a latest-per-field sample to complete a rejected packet.
  function livePairProjection(snap){
    const b=pairedBalance(snap),p=snap.paired_snapshot;
    if(b.state!=="available"||p.provisional_balance.grid_source!=="native_grid_report"||
      !Array.isArray(p.devices)||p.devices.length!==2||snap.devices.some((d,i)=>Number(d.slot_no)!==i+1))return null;
    const wide=p.capture_layout==="wide_v100",lo=historyMicros(p.first_at),hi=historyMicros(b.at);
    if(!Number.isSafeInteger(lo)||!Number.isSafeInteger(hi))return null;
    const nativeKeys=["p3_0168","p3_0179","p3_0184","p3_0194","p3_0200","p3_0219","p3_0220","p3_0221","p3_0222","p3_0223","p3_0224"];
    const values=[];
    for(let i=0;i<2;i++){
      const dev=p.devices[i],fields=dev?.fields;
      if(dev?.device_id!==i+1||!fields||typeof fields!=="object")return null;
      const native=nativeKeys.filter(k=>fields[k]?.signal_key==="grid_power"&&fields[k]?.unit==="W");
      if(native.length!==1)return null;
      const mapping={pv_power:"p3_0220",load_power:"p3_0211",battery_power:"p3_0156",battery_soc:"p3_0155",grid_power:native[0]};
      const row={};
      for(const key of ARCHIVE_PAIR_KEYS){
        const f=fields[mapping[key]],value=NUM(f?.value),stamp=historyMicros(f?.observed_at_utc);
        const frame=i+(wide?0:key==="load_power"?6:key==="pv_power"||key==="grid_power"?4:0);
        if(value===null||!Number.isSafeInteger(stamp)||stamp<lo||stamp>hi||
          f.frame_id!==p.frame_ids[frame]||!/^[0-9a-f]{64}$/.test(f.mapping_revision||"")||
          f.unit!==(key==="battery_soc"?"%":"W")||
          (key==="battery_soc"?(value<0||value>100):Math.abs(value)>120000)||
          (["pv_power","load_power"].includes(key)&&value<0))return null;
        row[key]=Object.freeze({value_decimal:value/(key==="battery_soc"?1:1000),unit:key==="battery_soc"?"%":"кВт",
          observed_at_utc:microsStamp(stamp),quality:"good",ingest_source:"rakurs_verified_decoder",
          register_verified:true,sign_verified:false,report_only:SHARED_KEYS.includes(key)&&key!=="battery_soc"});
      }
      if(wide&&ARCHIVE_PAIR_KEYS.some(k=>row[k].observed_at_utc!==microsStamp(i===0?lo:hi)))return null;
      values.push(Object.freeze(row));
    }
    if(POWER_KEYS.some(k=>Math.abs(values[0][k].value_decimal+values[1][k].value_decimal-b.totals[k])>1e-8))return null;
    return Object.freeze({batchId:b.batch_id,at:microsStamp(lo),lastAt:microsStamp(hi),
      devices:Object.freeze(values),totals:Object.freeze(b.totals)});
  }
  // The full balance is independent of the four-channel projection.
  // GEN must come from the exact MASTER frame, not the latest field or SLAVE.
  function masterGenerator(f,frame,lo,hi,exact){
    const value=NUM(f?.value),stamp=historyMicros(f?.observed_at_utc);
    if(value===null||Math.abs(value)>120000||f.unit!=="W"||f.frame_id!==frame||
      !/^[0-9a-f]{64}$/.test(f.mapping_revision||"")||!Number.isSafeInteger(stamp)||
      stamp<lo||stamp>hi||(exact&&stamp!==lo))return null;
    return Object.freeze({number:value/1000,observed_at_utc:microsStamp(stamp),frame_id:frame});
  }
  function addGeneratorBalance(base,generator){
    const missing={state:"missing",estimated:true,physical_verified:false,paired:true,archive:base.archive===true};
    if(base.state!=="available"||!generator)return missing;
    const gen=generator.number,totals={...base.totals,generator_power:gen};
    const incoming=base.incoming+Math.max(0,gen),outgoing=base.outgoing+Math.max(0,-gen);
    const residual=incoming-outgoing,threshold=Math.max(.2,.05*Math.max(incoming,outgoing));
    return {...base,totals,incoming,outgoing,residual,threshold,review:Math.abs(residual)>threshold,
      generator_source:"master_only",generator_at:generator.observed_at_utc,sign_verified:false};
  }
  function topologyBalance(snap){
    const base=pairedBalance(snap),p=snap?.paired_snapshot;
    const missing={state:"missing",estimated:true,physical_verified:false,paired:true};
    if(base.state!=="available"||!livePairProjection(snap))return missing;
    const wide=p.capture_layout==="wide_v100",lo=historyMicros(base.first_at),hi=historyMicros(base.at);
    const generator=masterGenerator(p.devices?.[0]?.fields?.p3_0219,p.frame_ids[wide?0:4],lo,hi,wide);
    const result=addGeneratorBalance(base,generator),b=p.topology_balance,s=b?.scenarios?.native;
    if(result.state!=="available"||b?.state!=="available"||b.method!=="paired_master_gen_grid_hypotheses_v1"||
      b.estimated!==true||b.physical_verified!==false||b.sign_verified!==false||b.generator_source!=="master_only"||
      b.first_at!==base.first_at||b.at!==base.at||NUM(b.span_seconds)!==base.span_seconds||
      s?.state!=="available"||s.grid_source!=="native_branch_sum")return missing;
    const same=(v,w)=>NUM(w)!==null&&Math.abs(v-NUM(w))<=1e-7;
    if(Object.entries(result.totals).some(([k,v])=>!same(v,s.totals?.[k]))||
      ["incoming","outgoing","residual","threshold"].some(k=>!same(result[k],s[k])))return missing;
    return result;
  }
  // p3_0195 (inverter power losses, W) from the same first frames as the
  // balance. Both devices must report it; no latest-per-field substitution.
  // Same rule for an archived batch: both reports, from this batch's own
  // frames and inside its request span, or no losses at all.
  function archiveLosses(rows,frameIds,lo,hi){
    if(!Array.isArray(rows)||rows.length!==2||!Array.isArray(frameIds))return null;
    const parts=[];
    for(const row of rows){
      const v=NUM(row?.value),stamp=historyMicros(row?.observed_at_utc);
      if(v===null||v<0||v>20000||row.unit!=="W"||!frameIds.includes(row.frame_id)||
        !/^[0-9a-f]{64}$/.test(row.mapping_revision||"")||!Number.isSafeInteger(stamp)||stamp<lo||stamp>hi)return null;
      parts.push(v/1000);
    }
    return Object.freeze({kw:parts[0]+parts[1],parts:Object.freeze(parts),source:"p3_0195"});
  }
  function archivePairLosses(pair){
    return verifiedArchivePairs.has(pair)?pair.losses||null:null;
  }
  function pairedLosses(snap){
    const p=snap?.paired_snapshot,b=p?.state==="available"?p:null;
    if(!b||!Array.isArray(b.devices)||b.devices.length!==2||!Array.isArray(b.frame_ids))return null;
    const lo=historyMicros(b.first_at),hi=historyMicros(b.at);
    if(!Number.isSafeInteger(lo)||!Number.isSafeInteger(hi))return null;
    const parts=[];
    for(const i of [0,1]){
      const row=b.devices[i]?.fields?.p3_0195,v=NUM(row?.value),stamp=historyMicros(row?.observed_at_utc);
      if(v===null||v<0||v>20000||row.unit!=="W"||row.frame_id!==b.frame_ids[i]||
        !/^[0-9a-f]{64}$/.test(row.mapping_revision||"")||!Number.isSafeInteger(stamp)||stamp<lo||stamp>hi)return null;
      parts.push(v/1000);
    }
    return Object.freeze({kw:parts[0]+parts[1],parts:Object.freeze(parts),batchId:b.batch_id,source:"p3_0195"});
  }
  // A manual entry on the battery page wins. Otherwise use the configured
  // battery passport: nominal energy and the manufacturer's recommended DoD.
  function batteryEstimateDefaults(saved,passport){
    const ok=(v,lo,hi)=>(typeof v==="number"||typeof v==="string"&&String(v).trim()!=="")&&Number.isFinite(Number(v))&&Number(v)>=lo&&Number(v)<=hi;
    const s=saved&&typeof saved==="object"?saved:{};
    const prof=passport?.state==="configured"?passport.profile:null;
    const nominal=NUM(prof?.nominal_kwh),dod=NUM(prof?.recommended_dod_pct);
    const capacity=ok(s.capacity,.01,10000)?Number(s.capacity):nominal!==null&&nominal>=.01&&nominal<=10000?nominal:null;
    const reserve=ok(s.reserve,0,100)?Number(s.reserve):dod!==null&&dod>0&&dod<=100?100-dod:null;
    const manual=ok(s.capacity,.01,10000)&&ok(s.reserve,0,100);
    const source=capacity===null||reserve===null?null:manual?"manual":ok(s.capacity,.01,10000)||ok(s.reserve,0,100)?"mixed":"passport";
    return {capacity,reserve,source};
  }
  // Retain the two grid hypotheses separately. An unavailable GEN or CT
  // must not hide the independent phase sums at the office.
  function siteDiagnostics(snap,now=Date.now()){
    if(!snap?.collector_active||snap.archive_pair||snap.archive_pair_requested||
       snap.paired_snapshot?.capture_layout!=="wide_v100")return null;
    const current={...snap,now_utc_ms:now},pair=livePairProjection(current);
    if(!pair)return null;
    const p=current.paired_snapshot;
    function watts(i,n){
      const row=p.devices[i].fields["p3_"+String(n).padStart(4,"0")],v=NUM(row?.value);
      return v!==null&&Math.abs(v)<=120000&&row.unit==="W"&&row.frame_id===p.frame_ids[i]&&
        /^[0-9a-f]{64}$/.test(row.mapping_revision||"")&&
        historyMicros(row.observed_at_utc)===historyMicros(i?pair.lastAt:pair.at)?v:null;
    }
    const out={batch:pair.batchId,at:pair.at,office:null,gridKw:pair.totals.grid_power,
      ctKw:null,genKw:null,nativeResidual:null,ctResidual:null};
    const branches=[0,1].map(i=>[208,209,210].map(n=>watts(i,n)));
    if(branches.flat().every(v=>v!==null)){
      const phases=branches[0].map((v,i)=>(v+branches[1][i])/1000);
      out.office={phases,total:pair.totals.load_power,
        residual:phases.reduce((a,b)=>a+b,0)-pair.totals.load_power};
    }
    const ct=watts(0,179);
    if(ct!==null)out.ctKw=ct/1000;
    const base=topologyBalance(current);
    if(base.state!=="available")return out;
    out.genKw=base.totals.generator_power;
    out.nativeResidual=base.residual;
    const other=p.topology_balance.scenarios.master_ct;
    if(ct===null||other?.state!=="available"||other.grid_source!=="master_external_ct")return out;
    const incoming=base.incoming-Math.max(0,out.gridKw)+Math.max(0,out.ctKw);
    const outgoing=base.outgoing-Math.max(0,-out.gridKw)+Math.max(0,-out.ctKw);
    const same=(v,w)=>NUM(w)!==null&&Math.abs(v-NUM(w))<=1e-7;
    if(Object.entries({...base.totals,grid_power:out.ctKw}).every(([k,v])=>same(v,other.totals?.[k]))&&
       same(incoming,other.incoming)&&same(outgoing,other.outgoing)&&same(incoming-outgoing,other.residual))
      out.ctResidual=incoming-outgoing;
    return out;
  }
  function archiveTopologyBalance(pair){
    return addGeneratorBalance(archivePairBalance(pair),verifiedArchivePairs.has(pair)?pair.generator:null);
  }
  function normalizeHistory(points){
    if(!Array.isArray(points))return [];
    return points.map(point=>{
      const timestamp=date(point?.timestamp||point?.observed_at_utc||
        point?.recorded_at_utc||point?.timestamp_utc);
      const number=NUM(point?.number??point?.value_decimal);
      return {timestamp,number,unit:String(point?.unit||""),quality:String(point?.quality||"unknown")};
    }).filter(p=>p.timestamp&&p.number!==null)
      .sort((a,b)=>a.timestamp.localeCompare(b.timestamp));
  }
  // Common power is an interval estimate, never a device measurement.
  const COMMON_HISTORY_METHOD="common_covered_linear_segments_signed_sum_before_direction_split_bracket_v2";
  const COMMON_CHANNELS=["load","battery","grid","pv"];
  const BRANCH_CHANNELS=["load1","load2","battery1","battery2","grid1","grid2"];
  // null means unknown wiring. An empty or ambiguous passport cannot authorize a curve.
  function installedMppt(topology){
    const rows=topology?.trackers,active=new Set(),seen=new Set();
    if(topology?.state!=="configured"||!Array.isArray(rows)||rows.length!==4)return null;
    for(const t of rows){
      if(![1,2].includes(t?.slot)||![1,2].includes(t.mppt)||![0,1,2].includes(t.strings))return null;
      const id=t.slot+"-"+t.mppt;
      if(seen.has(id))return null;
      seen.add(id);
      if(t.strings>0)active.add(id);
    }
    return active.size?active:null;
  }
  // The prior endpoint picks the latest row per signal independently.
  // A complete MPPT reading must have one causal instant across all three.
  function mpptAtCursor(frame,device,n,at){
    const cursor=historyMicros(at);
    if(!Number.isSafeInteger(cursor)||frame?.data_source!=="mysql"||frame.frame_mode!=="prior"||
       historyMicros(frame.at)!==cursor||!Array.isArray(frame.devices)||!device?.device_key)return null;
    const members=frame.devices.filter(d=>d.device_key===device.device_key||d.slot_no===device.slot_no);
    if(members.length!==1||members[0].device_key!==device.device_key||members[0].slot_no!==device.slot_no)return null;
    const result={};
    let stamp=null;
    for(const [field,unit] of [["power","кВт"],["voltage","В"],["current","А"]]){
      const key="pv"+n+"_"+field,r=members[0].values?.[key],value=NUM(r?.value_decimal);
      const us=historyMicros(r?.observed_at_utc);
      if(!r||r.signal_key!==key||r.unit!==unit||r.quality!=="good"||r.archive_evidence_state!=="recorded"||
         r.ingest_source!=="rakurs_verified_decoder"||value===null||value<0||!Number.isSafeInteger(us)||
         cursor-us!==r.cursor_lag_us||cursor<us||cursor-us>90000000||(stamp!==null&&us!==stamp))return null;
      stamp=us;
      result[field]=r;
    }
    return result;
  }
  function historyMicros(stamp){
    if(typeof stamp!=="string"||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z$/.test(stamp))return NaN;
    const ms=Date.parse(stamp),fraction=(stamp.match(/\.(\d+)Z$/)?.[1]||"").padEnd(6,"0");
    return ms*1000+Number(fraction.slice(3));
  }
  function historyStamp(stamp){const us=historyMicros(stamp);return Number.isSafeInteger(us)?microsStamp(us):null;}
  function microsStamp(us){
    const ms=Math.floor(us/1000);
    return new Date(ms).toISOString().replace(/Z$/,String(us-ms*1000).padStart(3,"0")+"Z");
  }
  async function loadCommonHistory(loader,start,end,cancelled=()=>false,progress=()=>{},aligned=false,branch=false,concurrency=1,grid="utc5"){
    if(!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||end<=start||end-start>31*86400000)
      throw Error("Common history supports up to 31 days");
    // utc1 is an aligned one-minute grid for windows of at most 24 h; utc5 is the cached default.
    const minuteGrid=grid==="utc1";
    if(grid!=="utc5"&&!minuteGrid||minuteGrid&&(!aligned||branch||end-start>86400000))
      throw Error("Unsupported common history grid");
    const gridSeconds=minuteGrid?60:300,gridLabel=minuteGrid?"utc1_clipped_v1":"utc5_clipped_v1";
    let signature=null,generatorContract=null;
    const extra=["pv1","pv2","soc","soc-other"],channels=aligned?[...COMMON_CHANNELS,...extra,...(branch?BRANCH_CHANNELS:[])]:COMMON_CHANNELS;
    // Reserve one or two request slots. Only a validated response frees a
    // slot. Publish progress for contiguous chunks and assemble by index.
    const width=concurrency===2?2:1;
    // Only aligned callers request grid=utc5. Never split an interior UTC
    // bucket into two independent means. The first request can extend by
    // less than five minutes (API ceiling 25h). Outer bounds stay exact.
    // A live one-minute read costs about 0.4 s per hour on the production database
    // and the server budget is 8 s, so minute windows are requested in chunks of
    // at most six hours (measured 2.3 s each). Five-minute reads stay one day long.
    const chunkMs=minuteGrid?21600000:86400000,stepMs=gridSeconds*1000;
    const firstCut=aligned?Math.ceil((start+chunkMs)/stepMs)*stepMs:start+chunkMs;
    const count=1+Math.ceil(Math.max(0,end-firstCut)/chunkMs);
    function validateChunk(left,right,report){
      const buckets=[];
      if(!report||report.scope!=="common_eight_stream_history"||report.method!==COMMON_HISTORY_METHOD||
         report.estimated!==true||report.aggregation_verified!==false||report.physical_loss_verified!==false||
         report.resolution!=="common_bucket_mean"||report.bucket_seconds!==gridSeconds||
         !/^[0-9a-f]{64}$/.test(report.source_signature||"")||!Array.isArray(report.buckets)||
         !["estimated","unavailable"].includes(report.state)||!report.buckets.length)
        throw Error("Common history unavailable");
      if(aligned&&(report.aligned_axis!=="interval_midpoint_utc_v1"||report.soc_method!=="bounded_interval_mean"||!Array.isArray(report.aligned_channels)||[...COMMON_CHANNELS,...extra].some(ch=>!report.aligned_channels.includes(ch))))throw Error("Aligned history unavailable");
      if(branch&&(report.branch_history!=="common_signed_mean_v1"||!Array.isArray(report.branch_channels)||report.branch_channels.length!==BRANCH_CHANNELS.length||BRANCH_CHANNELS.some(ch=>!report.branch_channels.includes(ch))))throw Error("Branch history unavailable");
      if(signature!==null&&signature!==report.source_signature)throw Error("Mixed history provenance");
      signature=report.source_signature;
      if(minuteGrid&&report.history_grid!==gridLabel)throw Error("Common history unavailable");
      const gen=aligned&&report.generator_history!==undefined;
      if(gen&&(report.generator_history!=="verified_master_full_interval_v1"||report.generator_source!=="master_only"))throw Error("Invalid GEN history contract");
      if(generatorContract!==null&&generatorContract!==gen)throw Error("Mixed GEN history provenance");
      generatorContract=gen;
      // A live endpoint may clamp the final request to its observed cutoff.
      // A short nonfinal chunk or missing interior bucket is never accepted.
      const first=historyMicros(report.first),last=historyMicros(report.last);
      if(first!==left*1000||!Number.isSafeInteger(last)||last<=first||last>right*1000||
         (right!==end&&last!==right*1000))throw Error("Invalid common history bounds");
      let cursor=first;
      for(const b of report.buckets){
        const lo=historyMicros(b.start),hi=historyMicros(b.end),covered=NUM(b.covered_seconds),expected=NUM(b.expected_seconds);
        const step=gridSeconds*1000000;
        const boundary=aligned&&report.history_grid===gridLabel?
          (Math.floor(lo/step)+1)*step:lo+step;
        if(lo!==cursor||hi!==Math.min(boundary,last)||hi<=lo||
           covered===null||expected!==(hi-lo)/1000000||covered<0||covered>expected||
           !["full","partial","missing"].includes(b.state)||
           (b.state==="full")!==(covered===expected)||
           (b.state==="missing")!==(covered===0))throw Error("Invalid common history bucket");
        const values={};
        for(const ch of COMMON_CHANNELS){
          const value=b.channels?.[ch]?.mean_kw;
          if(b.state==="full"){
            const n=NUM(value);
            if(n===null||((ch==="pv"||ch==="load")&&n<0))throw Error("Invalid common mean");
            values[ch]=n;
          }else{
            if(value!==null)throw Error("Incomplete bucket contains a mean");
            values[ch]=null;
          }
        }
        if(aligned){
          for(const ch of extra){
            const raw=b.aligned_values?.[ch],n=NUM(raw),soc=ch.startsWith("soc");
            if(raw!==null&&(n===null||n<0||(soc&&n>100)||(!soc&&b.state!=="full")))throw Error("Invalid aligned value");
            if(!soc&&b.state==="full"&&n===null)throw Error("Missing PV branch");
            values[ch]=n;
          }
          if(b.state==="full"&&Math.abs(values.pv-values.pv1-values.pv2)>1e-7)throw Error("PV branch mismatch");
        }
        if(branch){
          for(const ch of BRANCH_CHANNELS){
            const raw=b.branch_values?.[ch],n=NUM(raw);
            if(b.state==="full"){
              if(n===null||(ch.startsWith("load")&&n<0))throw Error("Invalid branch mean");
            }else if(raw!==null)throw Error("Incomplete branch bucket contains a mean");
            values[ch]=n;
          }
          if(b.state==="full")for(const ch of ["load","battery","grid"]){
            if(Math.abs(values[ch]-values[ch+"1"]-values[ch+"2"])>1e-7)throw Error("Branch sum mismatch");
          }
        }
        if(gen){
          const raw=b.generator_mean_kw,n=NUM(raw);
          if(raw!==null&&(n===null||Math.abs(n)>120||b.state!=="full"))throw Error("Invalid GEN interval mean");
          values.generator=n;
        }
        buckets.push({lo,hi,values,timestamp:microsStamp(lo+Math.floor((hi-lo)/2))});
        cursor=hi;
      }
      if(cursor!==last)throw Error("Incomplete common history");
      return buckets;
    }
    const chunks=new Array(count);
    let next=0,completed=0,failed=false;
    async function worker(){
      try{
        while(!failed&&next<count){
          if(next>=width&&cancelled())throw Error("Cancelled history");
          const index=next++;
          const lo=index===0?start:firstCut+(index-1)*chunkMs;
          const hi=Math.min(end,firstCut+index*chunkMs);
          const report=await loader(new Date(lo).toISOString(),new Date(hi).toISOString(),grid);
          if(failed)return;
          if(cancelled())throw Error("Cancelled history");
          chunks[index]=validateChunk(lo,hi,report);
          while(completed<count&&chunks[completed])progress(++completed,count);
          // Observe failures from peers that finished on this same turn
          // before issuing more work. Never await a slower sibling here.
          await Promise.resolve();
        }
      }catch(error){
        failed=true;
        throw error;
      }
    }
    if(cancelled())throw Error("Cancelled history");
    await Promise.all(Array.from({length:Math.min(count,width)},worker));
    if(cancelled())throw Error("Cancelled history");
    const buckets=chunks.flat();
    return Object.fromEntries((generatorContract?[...channels,"generator"]:channels).map(ch=>[ch,buckets.map(b=>({
      timestamp:b.timestamp,
      number:b.values[ch],unit:ch.startsWith("soc")?"%":"кВт",quality:aligned&&b.values[ch]===null?"missing":"estimated",
      intervalStart:b.lo,intervalEnd:b.hi
    }))]));
  }
  function intervalCoverage(points,start,end){
    if(!Array.isArray(points)||!Number.isFinite(start)||!Number.isFinite(end)||end<=start)return null;
    let cursor=start*1000,valid=0,missing=0;
    for(const p of points){
      const lo=p.intervalStart,hi=p.intervalEnd;
      if(!Number.isSafeInteger(lo)||!Number.isSafeInteger(hi)||lo!==cursor||hi<=lo||hi>end*1000)return null;
      if(Number.isFinite(p.number))valid+=hi-lo;else missing+=hi-lo;
      cursor=hi;
    }
    if(!points.length)return null;
    return {valid_seconds:valid/1e6,missing_seconds:missing/1e6,returned_seconds:(valid+missing)/1e6,unreturned_seconds:(end*1000-cursor)/1e6};
  }
  function loadAlignedHistory(loader,start,end,cancelled,progress,concurrency=1,grid="utc5"){return loadCommonHistory(loader,start,end,cancelled,progress,true,false,concurrency,grid);}
  function loadBranchHistory(loader,start,end,cancelled,progress,concurrency=1){return loadCommonHistory(loader,start,end,cancelled,progress,true,true,concurrency);}
  // Product charts consume archive-shaped rows, with explicit interval
  // provenance. These are estimates, not original device records.
  function commonHistoryRows(all,key){
    if(!["pv_power","load_power","grid_power","battery_power","battery_soc","generator_power"].includes(key))
      throw Error("Not a common power channel");
    const points=all?.[key==="battery_soc"?"soc":key.slice(0,-6)];
    if(!Array.isArray(points))throw Error("Common channel missing");
    return {resolution:"common_bucket_mean",points:points.map(p=>({
      observed_at_utc:p.timestamp,value_decimal:p.number,unit:p.unit,
      quality:p.quality,source_kind:"common_interval_mean",
      interval_start_utc:microsStamp(p.intervalStart),
      interval_end_utc:microsStamp(p.intervalEnd)
    }))};
  }
  // V2 is a different power contract, never an implicit fallback from V1.
  const SITE_METHOD="site_common_utc5_barrier_v2",SITE_SCOPES=["native_branch_sum","master_external_ct"];
  const SITE_CHANNELS=["pv","load","battery","grid","generator"];
  function siteHistory(report,scope,start,end){
    if(!SITE_SCOPES.includes(scope)||!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||end<=start||end-start>25*3600000||
       report?.method!==SITE_METHOD||report.interval!=="half_open"||report.timezone!=="UTC"||report.bucket_seconds!==300||
       report.power_unit!=="kW"||report.energy_unit!=="kWh"||report.generator_source!=="master_only"||
       report.sign_verified!==false||report.aggregation_verified!==false||!(/^[0-9a-f]{64}$/).test(report.source_signature||""))
      throw Error("Invalid site history contract");
    const first=historyMicros(report.start),last=historyMicros(report.end);
    if(first!==start*1000||!Number.isSafeInteger(last)||last<=first||last>end*1000)throw Error("Invalid site range");
    const scenario=report.scenarios?.[scope],buckets=scenario?.buckets;
    if(scenario?.grid_source!==scope||!Array.isArray(buckets)||!buckets.length||buckets.length>301)throw Error("Missing site scope");
    let cursor=first;
    const series=Object.fromEntries(SITE_CHANNELS.map(ch=>[ch,[]]));
    for(const b of buckets){
      const lo=historyMicros(b.start),hi=historyMicros(b.end),covered=NUM(b.covered_seconds),expected=NUM(b.expected_seconds);
      if(lo!==cursor||hi!==Math.min((Math.floor(lo/300000000)+1)*300000000,last)||hi<=lo||
         expected!==(hi-lo)/1000000||covered===null||covered<0||covered>expected||
         !["full","partial","missing"].includes(b.state)||(b.state==="full")!==(covered===expected)||(b.state==="missing")!==(covered===0))
        throw Error("Invalid site bucket");
      const timestamp=microsStamp(lo+Math.floor((hi-lo)/2));
      for(const ch of SITE_CHANNELS){
        const c=b.channels?.[ch],mean=c?.mean_kw,n=NUM(mean);
        if(!c||(b.state==="full"?(n===null||(["pv","load"].includes(ch)&&n<0)):mean!==null))throw Error("Invalid site mean");
        series[ch].push({observed_at_utc:timestamp,value_decimal:mean,unit:"кВт",quality:b.state==="full"?"estimated":"missing",
          source_kind:SITE_METHOD,interval_start_utc:microsStamp(lo),interval_end_utc:microsStamp(hi)});
      }
      cursor=hi;
    }
    if(cursor!==last)throw Error("Incomplete site axis");
    return {scope,signature:report.source_signature,series,scenario,report};
  }
  // One selected history snapshot, assembled from bounded reads on UTC
  // boundaries. Do not retry malformed reports or mix mapping revisions.
  async function loadSiteHistory(loader,scope,start,end,cancelled=()=>false,progress=()=>{}){
    if(!SITE_SCOPES.includes(scope)||!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||end<=start||end-start>25*3600000)throw Error("Invalid site range");
    // Start with 12h aligned windows (at most three calls for a day).
    // The explicit archive-budget failure below still bisects on UTC5 edges.
    const step=12*3600000, series=Object.fromEntries(SITE_CHANNELS.map(ch=>[ch,[]])),buckets=[],chunks=[];
    let left=start,signature=null;
    async function read(a,b){
      if(cancelled())throw Error("Cancelled history");
      const raw=await loader(new Date(a).toISOString(),new Date(b).toISOString());
      if(cancelled())throw Error("Cancelled history");
      if(raw?.reason==="archive_read_or_budget_unavailable"){
        // One smaller retry for a busy server, at a real five-minute edge.
        // This is not a gap: failure of a retry invalidates the report.
        const mid=Math.floor((a+b)/2/300000)*300000;
        if(b-a>3600000&&a<mid&&mid<b){await read(a,mid);await read(mid,b);return;}
        throw Error("Архів V2: сервер не завершив обмежений запит");
      }
      const part=siteHistory(raw,scope,a,b),last=historyMicros(raw.end);
      if(b!==end&&last!==b*1000)throw Error("Incomplete nonfinal site chunk");
      if(signature!==null&&signature!==part.signature)throw Error("Mixed site history provenance");
      signature=part.signature;
      for(const ch of SITE_CHANNELS)series[ch].push(...part.series[ch]);
      // Keep provenance for the CSV and graph from the same immutable response.
      for(const bucket of part.scenario.buckets){
        const origin=bucket.history_origin??"raw",cutoff=bucket.snapshot_cutoff_utc??raw.source_cutoff_utc??null;
        if(!["raw","materialized"].includes(origin)||(cutoff!==null&&!Number.isSafeInteger(historyMicros(cutoff)))||
          (origin==="materialized"&&(cutoff===null||historyMicros(cutoff)<historyMicros(bucket.end)+120000000)))throw Error("Invalid materialized interval provenance");
        buckets.push({...bucket,history_origin:origin,snapshot_cutoff_utc:cutoff});
      }
      if(raw.data_revision!=null&&!/^[a-f0-9]{64}$/.test(raw.data_revision))throw Error("Invalid site data revision");
      chunks.push({report:raw,start:raw.start,end:raw.end,source_cutoff_utc:raw.source_cutoff_utc,performance:raw.performance,history_origin:raw.history_origin,materialized_buckets:raw.materialized_buckets??0,data_revision:raw.data_revision??null});
      progress(b-start,end-start);
    }
    while(left<end){
      const right=Math.min(end,(Math.floor(left/step)+1)*step);
      await read(left,right);left=right;
    }
    if(!buckets.length)throw Error("Empty site history");
    return {scope,signature,series,scenario:{grid_source:scope,buckets},chunks};
  }
  // Display-only sums of the exact decimal energies already integrated by
  // the server. No reconstruction from mean power and no missing-as-zero.
  const SITE_ENERGY_KEYS=Object.freeze([
    ["pv","positive_kwh","PV"],["grid","positive_kwh","Імпорт"],["battery","positive_kwh","Розряд АКБ"],["generator","positive_kwh","Генератор · вхід"],
    ["load","positive_kwh","Офіс"],["grid","negative_kwh","Експорт"],["battery","negative_kwh","Заряд АКБ"],["generator","negative_kwh","Генератор · зворотний потік"]
  ]);
  // V2 period export and comparison reuse exactly the response rendered on
  // screen; never fetch a second report or substitute V1 counters.
  // CT MASTER must see the whole site grid. When its import is far below the
  // sum of both inverter grid branches for the same period, it sees only part
  // of the supply (likely one branch), and a balance on it is not valid.
  function siteRollupCtCheck(report,ratio=.8){
    const ct=NUM(report?.scenarios?.master_external_ct?.totals?.grid?.positive_kwh);
    const sum=NUM(report?.scenarios?.native_branch_sum?.totals?.grid?.positive_kwh);
    if(ct===null||sum===null||sum<1)return {state:"unknown",ctKwh:ct,branchKwh:sum,ratio:null};
    const r=ct/sum;
    return {state:r<ratio?"suspect":"consistent",ctKwh:ct,branchKwh:sum,ratio:r};
  }
  function siteRollupView(report,scope){
    const r=report,s=r?.scenarios?.[scope],validScopes=["native_branch_sum","master_external_ct"];
    if(!validScopes.includes(scope)||r?.schema!=="rakurs-site-daily-rollup-v2"||r.cache!=="persisted_v2"||
      r.method!==SITE_METHOD||!["day","month","year"].includes(r.period)||!/^\d{4}-\d{2}-\d{2}$/.test(r.date||"")||
      !/^[a-f0-9]{64}$/.test(r.source_signature||"")||!s||r.sign_verified!==false||r.aggregation_verified!==false||r.physical_loss_verified!==false)throw Error("Invalid V2 rollup contract");
    const first=historyMicros(r.first),last=historyMicros(r.last),end=historyMicros(r.period_end);
    const elapsed=NUM(r.elapsed_seconds),covered=NUM(s.covered_seconds),excluded=NUM(s.excluded_seconds);
    if(![first,last,end].every(Number.isSafeInteger)||first>last||last>end||elapsed!==(last-first)/1e6||
      covered===null||excluded===null||covered<0||covered>elapsed||Math.abs(covered+excluded-elapsed)>1e-6)throw Error("Invalid V2 rollup bounds");
    const coverage=NUM(s.coverage_pct);
    if(elapsed>0?(coverage===null||Math.abs(coverage-100*covered/elapsed)>1e-6):s.coverage_pct!==null)throw Error("Invalid V2 coverage");
    const rows=SITE_ENERGY_KEYS.map(([ch,key,label])=>({key:ch+"."+key,label,raw:s.totals?.[ch]?.[key]??null}));
    rows.push(...[["incoming_kwh","Надходження"],["outgoing_kwh","Витрати"],["residual_kwh","Нев’язка"]].map(([key,label])=>({key,label,raw:s[key]??null})));
    if(covered===0?(s.state!=="unavailable"||rows.some(x=>x.raw!==null)):(s.state!=="estimated"||rows.some((x,i)=>NUM(x.raw)===null||(i<10&&NUM(x.raw)<0))))throw Error("Invalid V2 rollup values");
    const values=rows.map(x=>NUM(x.raw));
    if(covered>0&&([values.slice(0,4).reduce((a,b)=>a+b,0)-values[8],values.slice(4,8).reduce((a,b)=>a+b,0)-values[9],values[8]-values[9]-values[10]].some(v=>Math.abs(v)>1e-6)))throw Error("Invalid V2 rollup balance");
    const days=s.days||[];
    if(!Array.isArray(days)||days.some(d=>!/^\d{4}-\d{2}-\d{2}$/.test(d.date||"")||!["estimated","unavailable","missing","needs_rebuild","replay_rebuild_required"].includes(d.state)||NUM(d.covered_seconds)===null||NUM(d.elapsed_seconds)===null||NUM(d.covered_seconds)<0||NUM(d.covered_seconds)>NUM(d.elapsed_seconds)))throw Error("Invalid V2 day coverage");
    if(Math.abs(days.reduce((a,d)=>a+NUM(d.covered_seconds),0)-covered)>1e-6||Math.abs(days.reduce((a,d)=>a+NUM(d.elapsed_seconds),0)-elapsed)>1e-6)throw Error("Invalid V2 daily sum");
    return {scope,report:r,rows,days,elapsed,covered,coverage,complete:last===end&&elapsed>0&&covered===elapsed};
  }
  function siteRollupComparison(a,b){
    const comparable=a.complete&&b.complete&&a.scope===b.scope&&a.report.period===b.report.period&&a.report.source_signature===b.report.source_signature&&a.elapsed===b.elapsed;
    return {comparable,rows:a.rows.map((row,i)=>{
      const v=NUM(row.raw),previous=NUM(b.rows[i].raw),delta=comparable&&v!==null&&previous!==null?v-previous:null;
      return {...row,previous:b.rows[i].raw,delta,percent:delta!==null&&previous!==0?100*delta/Math.abs(previous):null};
    })};
  }
  function siteRollupCsv(view){
    const r=view.report,esc=v=>'"'+String(v??"").replace(/"/g,'""')+'"';
    const header=["type","method","source_signature","grid_scope","generator_scope","period","date","start_utc","end_utc","covered_seconds","elapsed_seconds","channel","value_kwh","day_state","data_end_utc","snapshot_utc"];
    const rows=[header.join(",")];
    const prefix=[r.method,r.source_signature,view.scope,"master_only",r.period];
    for(const x of view.rows)rows.push(["total",...prefix,r.date,historyStamp(r.first),historyStamp(r.last),r.scenarios[view.scope].covered_seconds,r.elapsed_seconds,x.key,x.raw,"","",""].map(esc).join(","));
    for(const d of view.days)rows.push(["coverage",...prefix,d.date,"","",d.covered_seconds,d.elapsed_seconds,"","",d.state,d.data_end_utc?historyStamp(d.data_end_utc):"",d.snapshot_utc?historyStamp(d.snapshot_utc):""].map(esc).join(","));
    return "\ufeff"+rows.join("\r\n")+"\r\n";
  }
  // Sum the server's decimal integrals, including scientific notation, without
  // rounding each five-minute contribution to a binary floating point value.
  const ENERGY_SCALE=60;
  function ledgerUnits(value){
    const m=/^(-?)(\d+)(?:\.(\d+))?(?:[Ee]([+-]?\d+))?$/.exec(String(value));
    if(!m||NUM(value)===null||m[0].length>120)throw Error("Invalid site decimal");
    const fraction=m[3]||"",shift=ENERGY_SCALE+Number(m[4]||0)-fraction.length;
    const digits=BigInt(m[1]+m[2]+fraction);
    if(!digits)return 0n;
    if(shift<0||shift>ENERGY_SCALE+30)throw Error("Invalid site precision");
    return digits*10n**BigInt(shift);
  }
  function ledgerText(n){
    const digits=String(n<0n?-n:n).padStart(ENERGY_SCALE+1,"0");
    return (n<0n?"-":"")+digits.slice(0,-ENERGY_SCALE)+("."+digits.slice(-ENERGY_SCALE)).replace(/0+$/,"").replace(/\.$/,"");
  }
  const LEDGER_KEYS=[...SITE_ENERGY_KEYS.map(([ch,k])=>ch+"_"+k),"incoming_kwh","outgoing_kwh","residual_kwh"];
  function siteEnergySummary(buckets){
    let covered=0n,elapsed=0n;
    const sums=LEDGER_KEYS.map(()=>0n),tol=ledgerUnits("1e-9");
    for(const b of buckets){
      const c=ledgerUnits(b.covered_seconds),e=ledgerUnits(b.expected_seconds);
      if(e<=0n||c<0n||c>e)throw Error("Invalid site coverage");
      elapsed+=e;covered+=c;
      const raw=[...SITE_ENERGY_KEYS.map(([ch,key])=>b.channels[ch][key]),b.incoming_kwh,b.outgoing_kwh,b.residual_kwh];
      const reverse=[b.channels.pv.negative_kwh,b.channels.load.negative_kwh];
      if(!c){
        if([...raw,...reverse].some(x=>x!==null))throw Error("Unexpected energy in site gap");
        continue;
      }
      const v=raw.map(ledgerUnits);
      if(v.slice(0,10).some(x=>x<0n)||reverse.some(x=>ledgerUnits(x)!==0n))throw Error("Invalid site direction");
      const diffs=[v[0]+v[1]+v[2]+v[3]-v[8],v[4]+v[5]+v[6]+v[7]-v[9],v[8]-v[9]-v[10]];
      if(diffs.some(d=>d>tol||d< -tol))throw Error("Invalid site balance");
      v.forEach((x,i)=>sums[i]+=x);
    }
    const exact=sums.map(x=>covered?ledgerText(x):null);
    const values=exact.map(x=>x===null?null:Number(x));
    return {covered:Number(ledgerText(covered)),elapsed:Number(ledgerText(elapsed)),
      coverage:elapsed?100*Number(covered)/Number(elapsed):null,
      state:!covered?"missing":covered===elapsed?"full":"partial",exact,
      values:values.slice(0,8),incoming:values[8],outgoing:values[9],residual:values[10]};
  }
  function siteHourly(site){
    const groups=new Map();
    let cursor=null;
    for(const b of site.scenario.buckets){
      const lo=historyMicros(b.start),hi=historyMicros(b.end),tick=Math.floor(lo/3600000000)*3600000000;
      if((cursor!==null&&lo!==cursor)||hi<=lo||hi>tick+3600000000||NUM(b.expected_seconds)!==(hi-lo)/1e6)
        throw Error("Invalid hourly axis");
      cursor=hi;
      const list=groups.get(tick)||[];list.push(b);groups.set(tick,list);
    }
    return Array.from(groups.values(),b=>({start:b[0].start,end:b.at(-1).end,...siteEnergySummary(b)}));
  }
  function kyivHour(stamp){
    return new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit",
      hourCycle:"h23",timeZoneName:"longOffset"}).format(new Date(stamp));
  }
  function siteHourlyCsv(site){
    const hours=siteHourly(site);
    if(!hours.length||!SITE_SCOPES.includes(site.scope)||site.scope!==site.scenario.grid_source||
       !/^[a-f0-9]{64}$/.test(site.signature))throw Error("Invalid hourly source");
    const header=["method","source_signature","grid_scope","generator_scope","start_utc","end_utc","start_kyiv",
      "state","covered_seconds","expected_seconds","aggregation_verified",...LEDGER_KEYS];
    const rows=hours.map(h=>[SITE_METHOD,site.signature,site.scope,"master_only",historyStamp(h.start),
      historyStamp(h.end),kyivHour(h.start),h.state,h.covered,h.elapsed,false,...h.exact]);
    return "\ufeff"+header.join(",")+"\r\n"+rows.map(row=>row.map(v=>'"'+String(v??"").replace(/"/g,'""')+'"').join(",")).join("\r\n")+"\r\n";
  }
  // Pair the two scenarios inside each response. Equal durations in two
  // partial buckets do not establish that the same seconds were observed.
  function siteGridComparison(site){
    const rows=[],tol=ledgerUnits("1e-9");
    let cursor=null,matched=0,seconds=0n,excluded=0n,drift=0;
    const totals=Array(6).fill(0n);
    for(const chunk of site.chunks){
      const r=chunk.report,revision=r.data_revision;
      if(!/^[0-9a-f]{64}$/.test(revision||"")||r.source_signature!==site.signature||
         revision!==chunk.data_revision||r.start!==chunk.start||r.end!==chunk.end||
         (cursor!==null&&historyMicros(r.start)!==cursor))throw Error("Grid comparison source mismatch");
      const [native,ct]=SITE_SCOPES.map(scope=>siteHistory(r,scope,historyMicros(r.start)/1000,
        Math.ceil(historyMicros(r.end)/1000)).scenario.buckets);
      cursor=historyMicros(r.end);
      for(const [i,a] of native.entries()){
        const b=ct[i],selected=site.scenario.buckets[rows.length];
        const origin=a.history_origin??"raw",cutoff=a.snapshot_cutoff_utc??r.source_cutoff_utc;
        if(a.start!==b.start||a.end!==b.end||a.start!==selected.start||a.end!==selected.end||
           origin!==(b.history_origin??"raw")||origin!==selected.history_origin||
           !Number.isSafeInteger(historyMicros(cutoff))||historyMicros(cutoff)<historyMicros(a.end)||
           cutoff!==(b.snapshot_cutoff_utc??r.source_cutoff_utc)||cutoff!==selected.snapshot_cutoff_utc)
          throw Error("Grid comparison interval mismatch");
        const [left,right]=[a,b].map(x=>siteEnergySummary([x]));
        const same=left.state==="full"&&right.state==="full";
        const net=s=>s.covered?ledgerUnits(s.exact[1])-ledgerUnits(s.exact[5]):null;
        const values=[net(left),net(right),left.exact[10],right.exact[10]];
        let delta=null,residual=null,state="excluded";
        if(same){
          const l=left.exact.map(ledgerUnits),z=right.exact.map(ledgerUnits);
          delta=values[0]-values[1];residual=l[10]-z[10];
          const different=d=>d>tol||d< -tol;
          const changed=[0,2,3,4,6,7].some(k=>different(l[k]-z[k]))||different(residual-delta);
          state=changed?"other_flows_differ":"matched";
          if(changed)drift++;
          matched++;seconds+=ledgerUnits(a.expected_seconds);
          [values[0],values[1],l[10],z[10],delta,residual].forEach((v,j)=>totals[j]+=v);
        }else excluded+=ledgerUnits(a.expected_seconds);
        rows.push([revision,origin,historyStamp(cutoff),historyStamp(a.start),historyStamp(a.end),state,
          left.covered,right.covered,...[...values,delta,residual].map(v=>typeof v==="bigint"?ledgerText(v):v)]);
      }
    }
    if(!rows.length||rows.length!==site.scenario.buckets.length)throw Error("Incomplete grid comparison");
    return {signature:site.signature,rows,matched,drift,seconds:ledgerText(seconds),excluded:ledgerText(excluded),
      totals:totals.map(x=>matched?ledgerText(x):null)};
  }
  function siteGridCsv(view){
    const header=["method","source_signature","aggregation_verified","data_revision","history_origin","snapshot_cutoff_utc",
      "start_utc","end_utc","state","native_seconds","ct_seconds","native_grid_net_kwh","ct_grid_net_kwh",
      "native_residual_kwh","ct_residual_kwh","grid_delta_kwh","residual_delta_kwh"];
    const result=[header.join(",")];
    for(const row of view.rows)result.push([SITE_METHOD,view.signature,false,...row].map(v=>'"'+String(v??"").replace(/"/g,'""')+'"').join(","));
    return "\ufeff"+result.join("\r\n")+"\r\n";
  }
  function siteHistoryRows(site,key,soc=null){
    if(key==="battery_soc"){
      // SOC is independent, never fabricated from power or shifted to a
      // neighbouring interval; it must match both UTC interval boundaries.
      const indexed=new Map((soc||[]).map(p=>[historyStamp(p.interval_start_utc)+"|"+historyStamp(p.interval_end_utc),p]));
      return {resolution:"common_bucket_mean",points:site.series.pv.map(p=>{
        const v=indexed.get(p.interval_start_utc+"|"+p.interval_end_utc);
        const n=NUM(v?.value_decimal);
        return {...p,unit:"%",source_kind:"independent_soc_master_v1",quality:n!==null&&n>=0&&n<=100?"estimated":"missing",
          value_decimal:n!==null&&n>=0&&n<=100?v.value_decimal:null};
      })};
    }
    const ch=key.endsWith("_power")?key.slice(0,-6):null;
    if(!SITE_CHANNELS.includes(ch))throw Error("Unknown site channel");
    return {resolution:"common_bucket_mean",points:site.series[ch]};
  }
  function siteHistoryCsv(site){
    const header=["method","source_signature","grid_scope","generator_scope","start_utc","end_utc","state","covered_seconds","expected_seconds","channel","mean_kw","covered_min_kw","covered_max_kw","positive_kwh","negative_kwh","history_origin","snapshot_cutoff_utc"];
    // Same validated JSON snapshot as the graph. Fixed labels, validated UTC
    // and decimal strings only; no independently refreshed download.
    const numeric=v=>{if(v===null)return "";if(NUM(v)===null)throw Error("Invalid CSV decimal");return String(v);};
    const rows=[header.join(",")];
    for(const b of site.scenario.buckets)for(const ch of SITE_CHANNELS){
      const c=b.channels[ch];
      rows.push([SITE_METHOD,site.signature,site.scope,"master_only",historyStamp(b.start),historyStamp(b.end),b.state,
        numeric(b.covered_seconds),numeric(b.expected_seconds),ch,...["mean_kw","covered_min_kw","covered_max_kw","positive_kwh","negative_kwh"].map(k=>numeric(c[k])),
        b.history_origin==="materialized"?"materialized":"raw",b.snapshot_cutoff_utc?historyStamp(b.snapshot_cutoff_utc):""].join(","));
    }
    return rows.join("\r\n")+"\r\n";
  }
  // A bounded detail view consumes one physical-batch report for every
  // plotted series. Its coordinate is NOT the measurement time of each field.
  async function loadPairedHistory(loader,start,end,cancelled=()=>false){
    if(!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||end<=start||end-start>600000)
      throw Error("Paired history supports up to 10 minutes");
    const report=await loader(new Date(start).toISOString(),new Date(end).toISOString());
    if(cancelled())throw Error("Cancelled history");
    if(!report||report.scope!=="physical_paired_history"||report.method!=="physical_batch_v1"||
       report.time_axis!=="first_request_utc"||report.aggregation_verified!==false||
       report.physical_loss_verified!==false||report.estimated!==true||
       !Array.isArray(report.points)||report.points.length>128||
       !["available","unavailable"].includes(report.state)||
       historyMicros(report.start)!==start*1000||
       !Number.isSafeInteger(historyMicros(report.end))||historyMicros(report.end)>end*1000||
       historyMicros(report.end)<=start*1000)throw Error("Invalid paired history");
    const keys=["pv1","pv2","load","battery","grid","soc","soc-other","pv","generator"];
    const series=Object.fromEntries(keys.map(k=>[k,[]]));
    let previous=-Infinity,complete=0;
    const ids=new Set(),archivePairs=[];
    for(const p of report.points){
      const t=historyMicros(p.at),last=historyMicros(p.last_at);
      if(!/^(?:v100p_|v96p_)[0-9a-f]{32}$/.test(p.batch_id||"")||
         ids.has(p.batch_id)||p.aggregation_verified!==false||
         !Number.isSafeInteger(t)||t>historyMicros(report.end)||t<=previous)
        throw Error("Invalid paired history coordinate");
      ids.add(p.batch_id);
      // Discovery may see the tail of a batch whose first request is
      // before the requested lower bound. Count it as excluded, but do
      // not move the chart outside the selected range.
      if(t<start*1000){
        if(p.state!=="boundary_incomplete"||p.totals!==null||
           !Array.isArray(p.devices)||p.devices.length||start*1000-t>5000000)
          throw Error("Invalid paired history boundary");
        previous=t;
        continue;
      }
      const gapBefore=t-previous>25000000&&Number.isFinite(previous);
      previous=t;
      const put=(k,n,unit,observed)=>series[k].push({
        timestamp:microsStamp(t),number:n,unit,quality:n===null?"missing":"estimated",
        batchId:p.batch_id,observedTimes:observed,breakBefore:gapBefore
      });
      if(p.state!=="available"){
        if(p.totals!==null||!Array.isArray(p.devices)||p.devices.length)throw Error("Invalid paired gap");
        for(const k of keys)put(k,null,k.startsWith("soc")?"%":"кВт",[]);
        archivePairs.push(Object.freeze({at:microsStamp(t),state:p.state}));
        continue;
      }
      if(!p.wire_verified||!p.estimated||!Number.isSafeInteger(last)||last<t||
         last>historyMicros(report.end)||last-t>5000000||
         !Array.isArray(p.devices)||p.devices.length!==2||
         p.devices[0].device_id!==1||p.devices[1].device_id!==2||
         !Array.isArray(p.frame_ids)||p.frame_ids.length!==(p.capture_layout==="wide_v100"?4:8)||
         !["wide_v100","legacy_v96"].includes(p.capture_layout)||
         new Set(p.frame_ids).size!==p.frame_ids.length)throw Error("Invalid paired evidence");
      const fields=p.devices.map(d=>Object.fromEntries(
        ["pv_power","load_power","grid_power","battery_power","battery_soc"].map(k=>{
          const f=d.channels?.[k],v=NUM(f?.value),stamp=historyMicros(f?.observed_at_utc);
          if(v===null||!Number.isSafeInteger(stamp)||stamp<t||stamp>last||
             !p.frame_ids.includes(f.frame_id)||!/^[0-9a-f]{64}$/.test(f.mapping_revision||"")||
             f.unit!==(k==="battery_soc"?"%":"W")||
             (k==="battery_soc"&&(v<0||v>100))||
             (k!=="battery_soc"&&Math.abs(v)>120000)||
             (["pv_power","load_power"].includes(k)&&v<0))throw Error("Invalid paired field");
          return [k,{value:v,time:microsStamp(stamp)}];
        })));
      for(const [k,ch] of [["pv","pv_power"],["load","load_power"],["battery","battery_power"],["grid","grid_power"]]){
        const n=NUM(p.totals?.[ch]),expected=(fields[0][ch].value+fields[1][ch].value)/1000;
        if(n===null||Math.abs(n-expected)>1e-8)throw Error("Invalid paired total");
        put(k,n,"кВт",fields.map(f=>f[ch].time));
      }
      for(const [i,k] of [[0,"pv1"],[1,"pv2"]])put(k,fields[i].pv_power.value/1000,"кВт",[fields[i].pv_power.time]);
      for(const [i,k] of [[0,"soc"],[1,"soc-other"]])put(k,fields[i].battery_soc.value,"%",[fields[i].battery_soc.time]);
      // Preserve both device reports, not just the plotted branch sum. These
      // immutable values are created only after the entire batch is verified.
      const pairDevices=fields.map(f=>Object.freeze(Object.fromEntries(ARCHIVE_PAIR_KEYS.map(k=>[k,Object.freeze({
        value_decimal:f[k].value/(k==="battery_soc"?1:1000),unit:k==="battery_soc"?"%":"кВт",
        observed_at_utc:f[k].time,quality:"good",ingest_source:"rakurs_verified_decoder",
        register_verified:true,sign_verified:false,report_only:SHARED_KEYS.includes(k)&&k!=="battery_soc"
      })]))));
      const wide=p.capture_layout==="wide_v100";
      const generator=masterGenerator(p.generator_power_master,p.frame_ids[wide?0:4],t,last,wide);
      put("generator",generator?.number??null,"кВт",generator?[generator.observed_at_utc]:[]);
      const losses=archiveLosses(p.inverter_losses,p.frame_ids,t,last);
      const pair=Object.freeze({state:"available",batchId:p.batch_id,at:microsStamp(t),lastAt:microsStamp(last),
        generator,losses,devices:Object.freeze(pairDevices),totals:Object.freeze(Object.fromEntries(POWER_KEYS.map(k=>[k,NUM(p.totals[k])])))});
      verifiedArchivePairs.add(pair);archivePairs.push(pair);
      complete++;
    }
    if(complete!==report.complete_points||report.points.length-complete!==report.excluded_batches||
       (complete>0)!==(report.state==="available"))throw Error("Invalid paired history counts");
    return {series,complete,excluded:report.excluded_batches,empty:report.points.length===0,archivePairs:Object.freeze(archivePairs)};
  }
  // Exact plot coordinate selects its own completed physical batch. A
  // wall-clock cursor may use only the most recent completed batch <= cursor,
  // at most 15 s old, never an earlier fallback across a rejected batch.
  function archivePairAt(report,stamp,mode="coordinate"){
    const t=historyMicros(stamp);
    if(!Number.isSafeInteger(t)||!["coordinate","prior"].includes(mode)||!Array.isArray(report?.archivePairs))return null;
    const pair=mode==="coordinate"?report.archivePairs.find(p=>historyMicros(p.at)===t):
      report.archivePairs.findLast(p=>historyMicros(p.at)<=t);
    if(!pair||!verifiedArchivePairs.has(pair))return null;
    if(mode==="prior"&&(historyMicros(pair.lastAt)>t||t-historyMicros(pair.at)>15000000))return null;
    return pair;
  }
  async function loadArchivePair(loader,stamp,cancelled=()=>false){
    const t=historyMicros(stamp);
    if(typeof loader!=="function"||!Number.isSafeInteger(t)||cancelled())return null;
    const end=Math.ceil(t/1000),start=Math.floor(t/1000)-20000;
    const report=await loadPairedHistory(loader,start,end,cancelled);
    return archivePairAt(report,stamp,"prior");
  }
  function archivePairValues(pair,slot){
    return verifiedArchivePairs.has(pair)&&[1,2].includes(Number(slot))?pair.devices[Number(slot)-1]:null;
  }
  function archivePairBalance(pair){
    const missing={state:"missing",estimated:true,physical_verified:false,paired:true,archive:true};
    if(!verifiedArchivePairs.has(pair))return missing;
    const totals=pair.totals,{pv_power:pv,load_power:load,battery_power:bat,grid_power:grid}=totals;
    const incoming=pv+Math.max(0,bat)+Math.max(0,grid),outgoing=load+Math.max(0,-bat)+Math.max(0,-grid);
    const residual=incoming-outgoing,threshold=Math.max(.2,.05*Math.max(incoming,outgoing));
    const stamps=pair.devices.flatMap(d=>POWER_KEYS.map(k=>historyMicros(d[k].observed_at_utc)));
    return {...missing,state:"available",batch_id:pair.batchId,first_at:pair.at,at:pair.lastAt,
      span_seconds:(Math.max(...stamps)-Math.min(...stamps))/1000000,totals,incoming,outgoing,residual,threshold,review:Math.abs(residual)>threshold};
  }
  function pairedHistoryRows(report,key){
    const name=key==="battery_soc"?"soc":key.slice(0,-6),points=report?.series?.[name];
    if(!Array.isArray(points))throw Error("Paired channel missing");
    return {resolution:"physical_batch_v1",points:points.map(p=>({
      observed_at_utc:p.timestamp,value_decimal:p.number,unit:p.unit,quality:p.quality,
      source_kind:"physical_batch_coordinate",batch_id:p.batchId,
      sample_times_utc:p.observedTimes,breakBefore:p.breakBefore
    }))};
  }
  function historyPoint(line,stamp,rawLookup){
    if(line.paired){
      const t=historyMicros(stamp);
      const p=line.points.find(p=>historyMicros(p.timestamp)===t);
      return p&&Number.isFinite(p.number)?p:null;
    }
    if(!line.common)return rawLookup(line.points,stamp);
    const t=historyMicros(stamp),points=line.points;
    if(!Number.isFinite(t)||!Array.isArray(points))return null;
    let lo=0,hi=points.length;
    while(lo<hi){const mid=(lo+hi)>>>1;if(points[mid].intervalStart<=t)lo=mid+1;else hi=mid;}
    const p=points[lo-1];
    return p&&t<p.intervalEnd&&Number.isFinite(p.number)?p:null;
  }
  function historicalValue(points,timestamp,toleranceMs=600000){
    const exact=date(timestamp),t=Date.parse(timestamp);
    if(!exact||!Number.isFinite(t))return null;
    if(toleranceMs===0)return normalizeHistory(points).find(p=>p.timestamp===exact)||null;
    let found=null,best=Infinity;
    for(const p of normalizeHistory(points)){
      const dist=Math.abs(Date.parse(p.timestamp)-t);
      if(dist<=toleranceMs&&dist<best){found=p;best=dist;}
    }
    return found;
  }
  // Deye convention used by the existing archived profile: positive battery
  // power = discharge, negative = charge. Positive grid = import.
  // These are directions of the selected report, not an aggregate measurement.
  function sharedFlow(report,key){
    const reading=report?.reading;
    if(!reading?.valid)return {direction:"none",label:"Немає даних"};
    if(reading.report_only)return {direction:"unknown",label:"Звіт · не сума"};
    const incompatible=(report.reports||[]).some(item=>item.valid&&item.unit!==reading.unit);
    if(incompatible)return {direction:"unknown",label:"Різні одиниці"};
    if(reading.number===0)return {direction:"none",label:"Очікування"};
    const opposing=(report.reports||[]).some(item=>item.valid&&item.number!==0&&
      item.unit===reading.unit&&Math.sign(item.number)!==Math.sign(reading.number));
    if(opposing)return {direction:"unknown",label:"Різні звіти"};
    const incoming=reading.number>0;
    return {direction:incoming?"reverse":"forward",
      label:key==="battery_power"?(incoming?"Розряд":"Заряд"):(incoming?"Імпорт":"Експорт")};
  }
  // Direction of a commissioned LV register report, NOT verification of the
  // whole parallel site's metering. Keep the existing strict aggregate gate.
  // P3: grid positive import; battery positive discharge; AC positive output.
  const REPORT_DEADBAND_KW=0.05;
  function physicalFlowReady(snap,r){
    return snap?.data_state==="live"&&r?.valid&&r.physical_source&&r.register_verified&&
      r.reported_quality==="good"&&r.quality==="live"&&["кВт","kW"].includes(r.unit)&&
      !snap.devices.find(d=>d.device_key===r.device_key)?.telemetry_error;
  }
  function reportedFlow(snap,key){
    const report=snap?.reports?.[key],r=report?.reading;
    if(!r?.report_only)return sharedFlow(report,key);
    const unknown={direction:"unknown",label:"Звіт · не сума"};
    if(!physicalFlowReady(snap,r)||r.slot_no!=1||report.conflict||
       report.comparison.status==="unit_mismatch")return unknown;
    if(Math.abs(r.number)<REPORT_DEADBAND_KW)return {direction:"none",label:(r.number===0?"Нульова потужність":key==="battery_power"?(r.number>0?"Малий розряд":"Малий заряд"):key==="grid_power"?(r.number>0?"Малий імпорт":"Малий експорт"):"Мала потужність")+" · звіт, без анімації"};
    if(key==="load_power")return r.number>0?{direction:"forward",label:"Споживання · звіт"}:unknown;
    if(key==="battery_power"){
      const other=report.reports.find(x=>Number(x.slot_no)===2);
      // Do not depict a shared battery direction when the other branch is
      // absent, stale, or has a materially opposing signed report.
      if(!other?.valid||!other.physical_source||!other.register_verified||other.reported_quality!=="good"||
         other.unit!==r.unit||Math.abs(Date.parse(other.observed_at_utc)-Date.parse(r.observed_at_utc))>60000||
         !fresh(other.observed_at_utc,snap.now_utc_ms)||
         snap.devices.find(d=>d.device_key===other.device_key)?.telemetry_error||
         (Math.abs(other.number)>=REPORT_DEADBAND_KW&&Math.sign(other.number)!==Math.sign(r.number)))return unknown;
    }
    if(!["grid_power","battery_power"].includes(key))return unknown;
    return {direction:r.number>0?"reverse":"forward",
      label:(key==="grid_power"?(r.number>0?"Імпорт":"Експорт"):(r.number>0?"Розряд":"Заряд"))+" · за знаком звіту"};
  }
  // The overview and chart use the same signed estimate for a verified
  // archived batch. Independent reports remain in snap.reports, including
  // both measured times. A derived sum is NOT an observed register value.
  function overviewReading(snap,key){
    const archive=verifiedArchivePairs.has(snap?.archive_pair),pair=archive?snap.archive_pair:snap?.live_pair;
    if(!pair||!["load_power","grid_power","battery_power"].includes(key))return snap?.reports?.[key]?.reading??null;
    const r=systemProjection(snap).values[key];
    return r?Object.freeze({...r,key,scope:archive?"paired_archive_estimate":"paired_live_estimate"}):snap?.reports?.[key]?.reading??null;
  }
  // One canonical operational projection. No independent latest field is
  // permitted to masquerade as a total. Raw reports remain in snap.reports.
  const systemProjections=new WeakMap();
  function systemProjection(snap){
    if(snap&&systemProjections.has(snap))return systemProjections.get(snap);
    const result=buildSystemProjection(snap);
    if(snap&&Object.isFrozen(snap))systemProjections.set(snap,result);
    return result;
  }
  function buildSystemProjection(snap){
    const archive=verifiedArchivePairs.has(snap?.archive_pair);
    const pair=archive?snap.archive_pair:snap?.live_pair;
    const valid=!!pair&&(archive||pairedBalance(snap).state==="available");
    const state=valid?(archive?"archive_pair":"live_pair"):"missing_pair";
    const values={};
    const make=(number,unit,times,scope="paired_estimate")=>Object.freeze({
      number,unit,valid:Number.isFinite(number),key:null,scope,
      quality:archive?"archive":"live",reported_quality:"estimated",
      coordinate_at_utc:pair.at,observed_at_utc:null,
      sample_times_utc:Object.freeze(times),batch_id:pair.batchId,
      estimated:scope==="paired_estimate",physical_source:false,
      register_verified:false,sign_verified:false,report_only:false});
    if(valid){
      for(const key of POWER_KEYS){
        values[key]=make(pair.totals[key],"кВт",pair.devices.map(d=>d[key].observed_at_utc));
      }
      const soc=pair.devices[0].battery_soc;
      values.battery_soc=make(NUM(soc.value_decimal),"%",[soc.observed_at_utc],"master_report");
      const balance=archive?archiveTopologyBalance(pair):topologyBalance(snap);
      if(balance.state==="available"&&balance.generator_source==="master_only")
        values.generator_power=make(balance.totals.generator_power,"кВт",[balance.generator_at],"master_report");
      if(!archive){
        const p=snap.paired_snapshot,local=p.battery?.local;
        if(p.battery?.state==="available"&&Array.isArray(local)&&local.length===2&&local.every((r,i)=>
          r.device_id===i+1&&NUM(r.current_a)!==null&&Math.abs(NUM(r.current_a))<=1000)){
          const current=local.reduce((n,r)=>n+NUM(r.current_a),0);
          const evidence=p.devices.map((d,i)=>{
            const r=d.fields?.p3_0160,t=historyMicros(r?.observed_at_utc);
            return r?.unit==="A"&&NUM(r.value)===NUM(local[i].current_a)&&r.frame_id===p.frame_ids[i]&&
              /^[0-9a-f]{64}$/.test(r.mapping_revision||"")&&Number.isSafeInteger(t)&&
              t>=historyMicros(pair.at)&&t<=historyMicros(pair.lastAt)?r.observed_at_utc:null;
          });
          if(NUM(p.battery.current_a)!==null&&Math.abs(current-NUM(p.battery.current_a))<1e-7&&evidence.every(Boolean))
            values.battery_current=make(current,"А",evidence);
        }
      }
      const losses=balance.state!=="available"?null:archive?archivePairLosses(pair):pairedLosses(snap);
      return Object.freeze({state,at:pair.at,lastAt:pair.lastAt,batchId:pair.batchId,values:Object.freeze(values),balance,losses});
    }
    return Object.freeze({state,at:null,lastAt:null,batchId:null,values:Object.freeze(values),balance:{state:"missing",physical_verified:false},losses:null});
  }
  function telemetryState(snap){
    const system=systemProjection(snap);
    const link=snap.collector_active===true?"Опитування активне":snap.collector_active===false?"Опитування неактивне":"Стан опитування невідомий";
    const data=system.state==="live_pair"?"Узгоджений пакет":system.state==="archive_pair"?"Архівний пакет":
      snap.data_state==="live"?"Свіжі окремі звіти · немає повного пакета":snap.data_state==="archive"?"Архівні звіти":"Немає даних";
    return {link,data,pair:system.state,at:system.at};
  }
  function overviewFlow(snap,key){
    const r=overviewReading(snap,key);
    if(!["paired_archive_estimate","paired_live_estimate"].includes(r?.scope))return reportedFlow(snap,key);
    // Live arrows depict the signed estimate, not a commissioned site meter.
    // Historical estimates retain the existing conservative animation policy.
    const label=Math.abs(r.number)<REPORT_DEADBAND_KW?(r.number===0?"Нульова потужність":key==="battery_power"?(r.number>0?"Малий розряд":"Малий заряд"):key==="grid_power"?(r.number>0?"Малий імпорт":"Малий експорт"):"Мала потужність")+" · без анімації":
      key==="load_power"?"Споживання":key==="battery_power"?
      (r.number>0?"Розряд":"Заряд"):(r.number>0?"Імпорт":"Експорт");
    const direction=Math.abs(r.number)<REPORT_DEADBAND_KW?"none":r.scope==="paired_live_estimate"?(key==="load_power"?"forward":r.number>0?"reverse":"forward"):"unknown";
    return {direction,label:label+" · сума звітів"};
  }
  // State colors are independent of the fixed graph palette. Never infer
  // voltage or engine operation from nonzero power.
  function uiExchangeState(reading,flow,key){
    if(!reading?.valid||!Number.isFinite(reading.number))return "unknown";
    if(reading.number===0)return "idle";
    const label=String(flow?.label||"");
    if(key==="grid_power"){
      if(/^(Малий )?Імпорт/i.test(label))return "import";
      if(/^(Малий )?Експорт/i.test(label))return "export";
    }
    if(key==="battery_power"){
      if(/^(Малий )?Заряд/i.test(label))return "charge";
      if(/^(Малий )?Розряд/i.test(label))return "discharge";
    }
    return "unknown";
  }
  function reportedInverterFlows(snap){
    const strict=inverterFlows(snap);
    return [1,2].map((slot,i)=>{
      const device=snap?.sources?.find(x=>x.slot===slot)?.device;
      const r=read(device?.values,"output_power",device);
      if(!r.physical_source)return strict[i];
      const reading={...r,quality:fresh(r.observed_at_utc,snap.now_utc_ms)?"live":"archive",report_direction:true};
      return physicalFlowReady(snap,reading)&&Math.abs(r.number)>=REPORT_DEADBAND_KW?reading:null;
    });
  }
  function pvFlow(snap,r){
    if(r?.physical_source&&!physicalFlowReady(snap,r))return "unknown";
    return r?.valid&&r.number>0?"forward":"none";
  }
  // Animate only explicitly verified output readings, never generated frames.
  function inverterFlows(snap){
    return [1,2].map(slot=>{
      const device=snap?.sources?.find(x=>x.slot===slot)?.device;
      if(!device||device.telemetry_error)return null;
      const r=read(device.values,"output_power",device);
      if(!r.valid||!r.register_verified||!r.sign_verified||!r.observed_at_utc||
         !["good","valid"].includes(r.reported_quality)||!["кВт","kW","Вт","W"].includes(r.unit))return null;
      return {...r,quality:snap.data_state==="live"?"live":"archive"};
    });
  }
  // Visualization only, normalize explicitly reported power units.
  function flowAppearance(reading,direction){
    if(!reading?.valid||reading.quality==="conflicting"||!Number.isFinite(reading.number)||!["forward","reverse"].includes(direction))return null;
    const unit=String(reading.unit||"").trim();
    const kw=["кВт","kW"].includes(unit)?Math.abs(reading.number):["Вт","W"].includes(unit)?Math.abs(reading.number)/1000:null;
    if(kw===null||kw===0)return null;
    const level=Math.sqrt(Math.min(40,kw));
    return {width:2+Math.min(5,level*1.8),speed:24+level*23};
  }
  // Deterministic read-only episode detector. Never bridge absent data.
  // Duration is between actual observed points, not assumed wall-clock time.
  function evaluateEpisodes(points,rule,onState){
    const threshold=NUM(rule?.threshold),h=NUM(rule?.hysteresis),delay=NUM(rule?.delaySeconds),gap=NUM(rule?.maxGapSeconds);
    if(threshold===null||h===null||h<0||delay===null||delay<0||gap===null||gap<=0||!["above","below"].includes(rule?.direction))throw Error("Некоректні межі правила");
    const normalized=(Array.isArray(points)?points:[]).map(p=>({timestamp:date(p.timestamp||p.observed_at_utc),number:NUM(p.number??p.value_decimal)})).filter(p=>p.timestamp).sort((a,b)=>a.timestamp.localeCompare(b.timestamp)),episodes=[];let pending=null,previous=null;
    const enters=v=>rule.direction==="above"?v>=threshold:v<=threshold;
    const exits=v=>rule.direction==="above"?v<threshold-h:v>threshold+h;
    function finish(end,reason){
      if(!pending)return;
      if(pending.confirmed)episodes.push({start:pending.start,last:pending.last,end:reason==="recovered"?end:null,durationSeconds:(Date.parse(pending.last)-Date.parse(pending.start))/1000,state:reason,extreme:pending.extreme});
      pending=null;
    }
    for(const p of normalized){
      if(p.number===null){finish(previous?.timestamp,"gap");onState?.(p.timestamp,"unknown");previous=null;continue;}
      if(previous&&(Date.parse(p.timestamp)-Date.parse(previous.timestamp))/1000>gap)finish(previous.timestamp,"gap");
      if(pending&&exits(p.number))finish(p.timestamp,"recovered");
      if(!pending&&enters(p.number))pending={start:p.timestamp,last:p.timestamp,confirmed:delay===0,extreme:p.number};
      if(pending){pending.last=p.timestamp;pending.extreme=rule.direction==="above"?Math.max(pending.extreme,p.number):Math.min(pending.extreme,p.number);if((Date.parse(p.timestamp)-Date.parse(pending.start))/1000>=delay)pending.confirmed=true;}
      onState?.(p.timestamp,pending?(pending.confirmed?"active":"pending"):"normal");
      previous=p;
    }
    finish(previous?.timestamp,"open");
    return episodes;
  }
  // A local SOC can support an energy estimate. Only a fresh, validated
  // two-device batch can supply a discharge rate for the shared bank.
  function batteryEvidence(snap,now=Date.now()){
    const none={charge:null,discharge:null,current:null,bmsCurrent:null,residuals:null};
    if(snap?.collector_active!==true||snap.archive_pair||snap.archive_pair_requested||!Number.isFinite(now))return none;
    const pair=livePairProjection({...snap,now_utc_ms:now});
    if(!pair)return none;
    const p=snap.paired_snapshot;
    function field(i,key,unit,frame,stamp){
      const f=p.devices[i].fields[key],t=historyMicros(f?.observed_at_utc);
      return f?.unit===unit&&f.frame_id===p.frame_ids[frame]&&/^[0-9a-f]{64}$/.test(f.mapping_revision||"")&&
        Number.isSafeInteger(t)&&t===stamp&&t>=historyMicros(p.first_at)&&t<=historyMicros(p.at)?NUM(f.value):null;
    }
    const bt=historyMicros(p.devices[0].fields.p3_0118?.observed_at_utc);
    const v=field(0,"p3_0118","V",2,bt);
    if(v!==null&&v>=40&&v<=80){
      for(const [key,id] of [["charge","p3_0115"],["discharge","p3_0116"]]){
        const a=field(0,id,"A",2,bt);
        if(a!==null&&a>=0&&a<=1000)none[key]=v*a/1000;
      }
      const a=field(0,"p3_0119","A",2,bt);
      if(a!==null&&Number.isInteger(a)&&Math.abs(a)<=1000&&a!==0&&a!==-1)none.bmsCurrent=a;
    }
    const rows=pair.devices.map((d,i)=>{
      const time=historyMicros(d.battery_power.observed_at_utc);
      const u=field(i,"p3_0154","V",i,time),a=field(i,"p3_0160","A",i,time);
      return u!==null&&u>=40&&u<=80&&a!==null&&Math.abs(a)<=1000?
        {a,residual:d.battery_power.value_decimal*1000-u*a}:null;
    });
    if(rows.every(Boolean)){
      none.current=rows[0].a+rows[1].a;
      none.residuals=rows.map(r=>r.residual);
    }
    return none;
  }
  function batteryEstimate(values,capacity,reserve,snap=null,now=Date.now()){
    const cap=NUM(capacity),min=NUM(reserve),soh=read(values,"battery_soh");
    const result={energyKwh:null,hours:null,soh:soh.valid&&soh.unit==="%"&&soh.number>0&&soh.number<=100?soh.number:null,
      batch:null,soc:null,powerKw:null,state:"missing_pair"};
    const pair=snap?.collector_active===true&&!snap.archive_pair&&!snap.archive_pair_requested&&Number.isFinite(now)
      ?livePairProjection({...snap,now_utc_ms:now}):null;
    const local=read(values,"battery_soc");
    if(local.valid&&local.unit==="%"&&local.number>=0&&local.number<=100)result.soc=local.number;
    if(pair){
      const [a,b]=pair.devices,ta=historyMicros(a.battery_power.observed_at_utc),tb=historyMicros(b.battery_power.observed_at_utc);
      if(a.battery_power.observed_at_utc===a.battery_soc.observed_at_utc&&
         b.battery_power.observed_at_utc===b.battery_soc.observed_at_utc&&Math.abs(ta-tb)<=2000000){
        result.soc=a.battery_soc.value_decimal;
        result.batch=pair.batchId;
        result.powerKw=pair.totals.battery_power;
        result.state=result.powerKw>0?"discharge":result.powerKw<0?"charge":"idle";
      }
    }
    if(cap===null||cap<.01||cap>10000||min===null||min<0||min>100||result.soc===null)return result;
    result.energyKwh=cap*Math.max(0,result.soc-min)/100;
    if(result.state==="discharge")result.hours=result.energyKwh/result.powerKw;
    return result;
  }
  // Keep layout preference validation independent of the DOM and storage.
  const OVERVIEW_KPIS=Object.freeze(["pv","load","battery","grid","generator"]);
  const OVERVIEW_SERIES=Object.freeze(["pv1","pv2","load","battery","grid","generator","soc"]);
  function overviewPreferences(input){
    const p=input&&typeof input==="object"?input:{};
    const unique=(items,allowed)=>[...new Set(items.filter(k=>allowed.includes(k)))];
    const order=Array.isArray(p.kpiOrder)?unique(p.kpiOrder,OVERVIEW_KPIS):[];
    const selected=Array.isArray(p.series)?unique(p.series,OVERVIEW_SERIES):null;
    // V104: repair the historical default that silently hid grid and battery.
    // Preserve other explicit selections and honor all future legend choices.
    const legacyDefault=(p.seriesVersion??0)<3&&selected?.length===4&&["pv1","pv2","load","soc"].every(k=>selected.includes(k));
    const priorFull=(p.seriesVersion??0)<4&&selected?.length===6&&OVERVIEW_SERIES.filter(k=>k!=="generator").every(k=>selected.includes(k));
    const visible=selected===null||legacyDefault||priorFull?[...OVERVIEW_SERIES]:selected;
    return {
      hours:[1,3,6,12,24,72,168].includes(p.hours)?p.hours:24,
      motion:typeof p.motion==="boolean"?p.motion:true,
      scene:["standard","holo","deye"].includes(p.scene)?p.scene:"standard",
      overlaySoc:p.overlaySoc===true,chartFirst:p.chartFirst===true,mobileKpis:p.mobileKpis===true,
      seriesVersion:4,series:visible,
      kpiOrder:[...order,...OVERVIEW_KPIS.filter(k=>!order.includes(k))],
      hiddenKpis:Array.isArray(p.hiddenKpis)?unique(p.hiddenKpis,OVERVIEW_KPIS):[],
      chartDensity:["compact","normal","large"].includes(p.chartDensity)?p.chartDensity:"normal",
      playbackSpeed:[600,1200,2400].includes(p.playbackSpeed)?p.playbackSpeed:1200
    };
  }
  // Existing server forecast: whole UTC hours; each kw is the mean
  // estimated power of that hour. Do not extend a missing forecast hour.
  const forecastDayFmt=new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"});
  function forecastDay(t){const p=Object.fromEntries(forecastDayFmt.formatToParts(new Date(t)).map(x=>[x.type,x.value]));return p.year+"-"+p.month+"-"+p.day;}
  function uiForecastDays(data,now,independentPV){
    const invalid={state:"unavailable",days:[],hours:[],updated:null};
    if(!Number.isFinite(now))return invalid;
    const independent=arguments.length>=3;
    const pv=independent?independentPV:data;
    // Weather and the independently scheduled DC model have different issue
    // times and freshness contracts. Never relabel one with the other's time.
    const info=(source,isIndependent)=>{
      const stamp=Date.parse(source?.updated_at_utc);
      const updated=Number.isFinite(stamp)&&stamp<=now+60000?stamp:null;
      const provider=source?.provider||null;
      let expiry=Infinity;
      if(provider==="NOAA GFS"&&isIndependent){
        const cycle=Date.parse(source?.model_cycle_utc);
        if(updated===null||!Number.isFinite(cycle)||cycle>now)return {state:"unavailable",updated,provider,expiry:null};
        expiry=Math.min(updated+32400000,cycle+64800000);
      }else if(isIndependent&&updated!==null)expiry=updated+21600000;
      else if(provider==="Open-Meteo"&&updated!==null)expiry=updated+1800000;
      const declared=source?.state;
      const valid=updated!==null&&(isIndependent?declared==="available":["available","weather_only"].includes(declared));
      return {state:declared==="stale_or_unavailable"||(valid&&now>=expiry)?"stale":valid?"available":"unavailable",updated,provider,expiry};
    };
    const weatherInfo=info(data,false),pvInfo=info(pv,independent);
    const updated=weatherInfo.updated??pvInfo.updated;
    const today=forecastDay(now),tomorrow=new Date(today+"T12:00:00Z");tomorrow.setUTCDate(tomorrow.getUTCDate()+1);
    const dates=[today,tomorrow.toISOString().slice(0,10)],validSlotRows=rows=>{
      const out=new Map(),duplicates=new Set();
      for(const h of Array.isArray(rows)?rows:[]){
        const a=Date.parse(h.start_utc),z=Date.parse(h.end_utc);
        if(!Number.isFinite(a)||!Number.isFinite(z)||z-a!==3600000||a%3600000!==0||a<now||!dates.includes(forecastDay(a)))continue;
        if(out.has(a)){duplicates.add(a);continue;}
        out.set(a,h);
      }
      for(const a of duplicates)out.delete(a);
      return out;
    };
    const weather=validSlotRows(weatherInfo.state==="available"?data?.weather?.hours:[]),arrayMaps=[1,2].map(slot=>{
      const rows=(pvInfo.state==="available"&&Array.isArray(pv?.arrays)?pv.arrays:[]).filter(a=>Number(a.slot)===slot);
      return rows.length===1?validSlotRows(rows[0].hours):new Map();
    });
    const availableKeys=[...new Set([...weather.keys(),...arrayMaps.flatMap(m=>[...m.keys()])])].sort((a,b)=>a-b),keys=[];
    if(availableKeys.length)for(let t=availableKeys[0];t<=availableKeys.at(-1);t+=3600000)keys.push(t);
    const power=(m,t)=>{const n=NUM(m.get(t)?.kw);return n!==null&&n>=0?n:null;};
    const hours=keys.map(t=>{const pv1=power(arrayMaps[0],t),pv2=power(arrayMaps[1],t);return {start:t,end:t+3600000,pv1,pv2,total:pv1!==null&&pv2!==null?pv1+pv2:null};});
    const field=(rows,key)=>rows.map(h=>NUM(h[key])).filter(v=>v!==null);
    const sum=v=>v.length?v.reduce((a,b)=>a+b,0):null,mean=v=>v.length?sum(v)/v.length:null,max=v=>v.length?Math.max(...v):null,min=v=>v.length?Math.min(...v):null;
    const days=dates.map(date=>{
      const expected=[];const utc=Date.parse(date+"T00:00:00Z");
      for(let t=utc-6*3600000;t<utc+30*3600000;t+=3600000)if(forecastDay(t)===date)expected.push(t);
      const remaining=expected.filter(t=>t>=now).length,rows=[...weather].filter(([t])=>forecastDay(t)===date).map(([,h])=>h);
      const dailyHours=hours.filter(h=>forecastDay(h.start)===date);
      const temp=field(rows,"temperature_2m"),cloud=field(rows,"cloud_cover"),precip=field(rows,"precipitation"),wind=field(rows,"wind_speed_10m"),snow=field(rows,"snowfall"),gti=independent?field([...arrayMaps[0]].filter(([t])=>forecastDay(t)===date).map(([,h])=>h),"gti_w_m2").filter(v=>v>=0):field(rows,"global_tilted_irradiance");
      const pv1=dailyHours.map(h=>h.pv1).filter(v=>v!==null),pv2=dailyHours.map(h=>h.pv2).filter(v=>v!==null),common=dailyHours.map(h=>h.total).filter(v=>v!==null);
      return {date,expected:expected.length,remaining,weatherHours:rows.length,pv1Hours:pv1.length,pv2Hours:pv2.length,commonHours:common.length,
        tempMin:min(temp),tempMax:max(temp),cloud:mean(cloud),precip:sum(precip),wind:max(wind)===null?null:max(wind)/3.6,snow:sum(snow),gti:sum(gti)===null?null:sum(gti)/1000,
        coverage:{temp:temp.length,cloud:cloud.length,precip:precip.length,wind:wind.length,snow:snow.length,gti:gti.length},
        pv1:sum(pv1),pv2:sum(pv2),total:sum(common)};
    });
    const activeExpiry=(source,maps)=>{
      const times=maps.flatMap(map=>[...map.keys()]);
      return times.length?Math.min(source.expiry,Math.max(...times)+3600000):Infinity;
    };
    const expiry=Math.min(activeExpiry(weatherInfo,[weather]),activeExpiry(pvInfo,arrayMaps));
    const stale=weatherInfo.state==="stale"||pvInfo.state==="stale";
    return {state:keys.length?"available":stale?"stale":"unavailable",days,hours,updated,
      provider:weatherInfo.provider??pvInfo.provider,weatherUpdated:weatherInfo.updated,pvUpdated:pvInfo.updated,
      weatherProvider:weatherInfo.provider,pvProvider:pvInfo.provider,
      weatherState:weather.size?"available":weatherInfo.state==="stale"?"stale":"unavailable",
      pvState:hours.some(h=>h.pv1!==null||h.pv2!==null)?"available":pvInfo.state==="stale"?"stale":"unavailable",
      pvPowerScope:pv?.power_scope||null,expiry:Number.isFinite(expiry)?expiry:null};
  }
  function overviewModulePreferences(input){
    const p=input&&typeof input==="object"&&!Array.isArray(input)?input:{};
    return {order:p.order==="weather-first"?"weather-first":"energy-first",
            weather:p.weather!==false,energy:p.energy!==false};
  }
  return Object.freeze({installedMppt,mpptAtCursor,siteHistory,loadSiteHistory,siteEnergySummary,siteHourly,siteHourlyCsv,siteGridComparison,siteGridCsv,kyivHour,SITE_ENERGY_KEYS,siteRollupView,siteRollupCtCheck,siteRollupComparison,siteRollupCsv,siteHistoryRows,siteHistoryCsv,loadCommonHistory,loadAlignedHistory,loadBranchHistory,intervalCoverage,commonHistoryRows,loadPairedHistory,pairedHistoryRows,archivePairAt,loadArchivePair,archivePairValues,archivePairBalance,archiveTopologyBalance,topologyBalance,pairedLosses,archivePairLosses,batteryEstimateDefaults,siteDiagnostics,systemProjection,telemetryState,historyMicros,historyStamp,historyPoint,overviewModulePreferences,overviewPreferences,OVERVIEW_KPIS,OVERVIEW_SERIES,snapshot,uiNumber,uiMetric,uiReading,uiTime,SERIES_COLORS,uiBalanceSettings,uiBalanceReview,uiBalanceComparison,uiPowerSign,uiSampleStats,uiForecastPeak,uiBalanceParts,uiVerifiedReading,uiPhaseState,uiMpptComparison,uiForecastDays,frameBalance,provisionalBalance,pairedBalance,read,fmt,pretty,ukTime,formatNumber,pairedMetricText,displayTime,displayTimeExact,readingFreshness,normalizeHistory,sharedFlow,reportedFlow,overviewReading,overviewFlow,uiExchangeState,reportedInverterFlows,pvFlow,inverterFlows,flowAppearance,evaluateEpisodes,batteryEstimate,batteryEvidence,
    historicalValue,differing,POWER_KEYS,SHARED_KEYS});
});
