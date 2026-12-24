"use strict";
/* Shared product charts. The selected cursor is a real UTC sample, not a rounded millisecond. */
(function(root,factory){
 const api=factory(root);
 if(typeof module==="object"&&module.exports)module.exports=api;
 else root.RakursProductCharts=api;
})(typeof window!=="undefined"?window:globalThis,function(root){
 const entries=new Set();
 let cursor=null,range=null,scheduled=0,observer=null,resizer=null,hoverFrame=0,pendingHover=null,orphanSweep=0;
 const ORPHAN_GRACE_MS=5000;
 const validNumber=v=>{
    if(typeof v!=="number"&&typeof v!=="string")return null;
    if(typeof v==="string"&&!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(v.trim()))return null;
    const n=Number(v);
    return Number.isFinite(n)?n:null;
  };
 function canonical(stamp){
  const t=Date.parse(stamp);if(!Number.isFinite(t))return null;
  const f=String(stamp).match(/\.(\d{1,6})(?:Z|[+-]\d\d:\d\d)$/i)?.[1]||"";
  return new Date(t).toISOString().slice(0,19)+"."+f.padEnd(6,"0")+"Z";
 }
 function canonicalMicros(s){return s?Date.parse(s)*1000+Number(s.slice(23,26)):NaN;}
 function micros(stamp){return canonicalMicros(canonical(stamp));}
 function points(raw,origin,limit){
  return indexedPoints(cursorIndex(raw).indexed,origin,limit);
 }
 function indexedPoints(indexed,origin,limit){
  const input=indexed.map(({p,t})=>({stamp:p.observed_at_utc,x:t-origin,y:validNumber(p.value_decimal),breakBefore:!!p.breakBefore})).filter(p=>Number.isFinite(p.x));
  const gaps=input.slice(1).map((p,i)=>p.x-input[i].x).filter(n=>n>0).sort((a,b)=>a-b);
  const gap=Number.isFinite(limit)?limit*1000:Math.max(1200000000,3*(gaps[Math.floor((gaps.length-1)/2)]||0));
  const data=[],single=[];
  input.forEach((p,i)=>{
   const a=input[i-1],b=input[i+1],before=!a||a.y===null||p.breakBefore||p.x-a.x>gap,after=!b||b.y===null||b.breakBefore||b.x-p.x>gap;
   if(a&&(p.breakBefore||p.x-a.x>gap))data.push([(p.x+a.x)/2,null]);
   data.push([p.x,p.y]);if(p.y!==null&&before&&after)single.push([p.x,p.y]);
  });
  return {input,data,single};
 }
 const axisDayFmt=new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"});
 const axisClockFmt=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
 const axisDateClockFmt=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
 function formatAxisTime(stamp,start,end){
  const value=new Date(stamp),first=new Date(start),last=new Date(end);
  if(!Number.isFinite(value.getTime()))return "—";
  const crossesDay=Number.isFinite(first.getTime())&&Number.isFinite(last.getTime())&&axisDayFmt.format(first)!==axisDayFmt.format(last);
  return (crossesDay?axisDateClockFmt:axisClockFmt).format(value);
 }
 const dateFmt=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit"});
 const timeText=(s,hideSubseconds=false)=>s?dateFmt.format(new Date(s))+(!hideSubseconds&&canonical(s)?.slice(20,26)!=="000000"?"."+canonical(s).slice(20,26):""):"—";
 function color(key,slot=1,dark=false){
  const k=String(key||"");
  if(/^pv/.test(k)||k==="solar")return slot===2?(dark?"#ff9878":"#c44d25"):(dark?"#ffca70":"#ae6808");
  if(/^(battery|bms)/.test(k))return dark?"#73d5b0":"#168269";
  if(/^grid/.test(k))return dark?"#c2aff5":"#7762b5";
  if(/^load/.test(k))return dark?"#70b7ff":"#246bb5";
  return slot===2?(dark?"#ff9878":"#c44d25"):(dark?"#70b7ff":"#246bb5");
 }
 function setRange(start,end){if(!Number.isFinite(start)||!Number.isFinite(end)||start>=end||end-start>31*86400000)return false;range={start,end};return true;}
 function select(stamp,source){
  const next=canonical(stamp);if(next===cursor)return;cursor=next;
  for(const e of entries){
   if(cursor!==next)break;
   if(e!==source&&e.host.isConnected&&e.sync){e.show(next);e.onLinkedSelect?.(next);}
  }
 }
 // Navigation requires a genuine, unique record at the selected UTC
 // coordinate. Contextual neighbours and interval estimates are not records.
 function cursorInRange(stamp,start,end){
  const t=micros(stamp);
  return Number.isFinite(t)&&Number.isFinite(start)&&Number.isFinite(end)&&start<=end&&
    t>=start*1000&&t<=end*1000+(end-start>=31*86400000?0:999);
 }
 function archivePointAt(rows,stamp){
  const key=canonical(stamp);
  if(!key)return null;
  const matches=(rows||[]).filter(p=>canonical(p.observed_at_utc)===key);
  if(matches.length!==1)return null;
  const p=matches[0];
  return validNumber(p.value_decimal)!==null&&
    !["common_interval_mean","physical_batch_coordinate","mppt_interval_sample","gen_interval_sample","gen_interval_sum"].includes(p.source_kind)?p:null;
 }
 // Use the requested time window, not the last available sample of each
 // signal. Different microseconds in the same final millisecond are valid.
 function chartDomain(stamps,start,end){
  const first=micros(stamps[0]),last=micros(stamps.at(-1));
  const origin=Number.isFinite(start)?Math.min(start*1000,first):first;
  const upper=Number.isFinite(end)?end*1000+(Number.isFinite(start)&&end-start>=31*86400000?0:999):last;
  return {origin,end:Math.max(upper,last)};
 }
 function zoomWindow(start,end,factor,minimum=0){
  if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end>100||end<=start||!Number.isFinite(factor)||factor<=0)return {start:0,end:100};
  const width=Math.min(100,Math.max(Math.min(100,Math.max(0,minimum)),(end-start)*factor));
  const left=Math.max(0,Math.min(100-width,(start+end-width)/2));
  return {start:left,end:left+width};
 }
 // Translate the selected UTC window rather than copying percentages.
 // Graphs can have different sample endpoints and requested domains.
 function linkedZoom(source,target,zoom){
  const [a,b]=source,[lo,hi]=target;
  if(![a,b,lo,hi,zoom?.start,zoom?.end].every(Number.isFinite)||a>=b||lo>=hi||zoom.start<0||zoom.end>100||zoom.start>=zoom.end||b<=lo||hi<=a)return null;
  if(zoom.start===0&&zoom.end===100)return {start:0,end:100};
  const left=Math.max(lo,a+(b-a)*zoom.start/100),right=Math.min(hi,a+(b-a)*zoom.end/100);
  if(right<=left)return null;
  return {start:100*(left-lo)/(hi-lo),end:100*(right-lo)/(hi-lo)};
 }
 function syncZoom(source,zoom){
  for(const e of entries)if(e!==source&&e.sync&&e.host.isConnected&&source.timeDomain&&e.timeDomain){
    const next=linkedZoom(source.timeDomain,e.timeDomain,zoom);
    if(next)e.applyZoom?.(next);
  }
 }
 function cancelHover(source){if(pendingHover?.source!==source)return;pendingHover=null;if(hoverFrame)root.cancelAnimationFrame(hoverFrame);hoverFrame=0;}
 function hover(stamp,source){pendingHover={stamp,source};if(!hoverFrame)hoverFrame=root.requestAnimationFrame(()=>{hoverFrame=0;const h=pendingHover;pendingHover=null;if(!h||!entries.has(h.source)||!h.source.host.isConnected)return;for(const e of entries)if(e!==h.source&&e.sync&&e.host.isConnected)e.hover?.(h.stamp);});}
 // Half-open intervals: a gap cannot select a nearby finite sample.
 function intervalSample(rows,target){
  if(!Number.isFinite(target))return null;
  const p=rows.find(p=>p.source_kind==="common_interval_mean"&&
      micros(p.interval_start_utc)<=target&&target<micros(p.interval_end_utc));
  return p&&validNumber(p.value_decimal)!==null?p:null;
 }
 // Nearby raw measurements are context, never a simultaneous or paired sample.
 // Limit to 2 seconds; keep explicit gaps, ambiguous ties and aggregate points unfilled.
 const RAW_CURSOR_MAX_OFFSET_US=2000000;
 function rawCursorPoint(p){
  return !!p&&p.quality==="good"&&!p.breakBefore&&
   (!p.source_kind||p.source_kind==="archive_series")&&
   !Object.hasOwn(p,"bucket_id")&&validNumber(p.value_decimal)!==null;
 }
 function cursorIndex(rows){
  const indexed=(rows||[]).map(p=>{
    const stamp=canonical(p.observed_at_utc);
    return {p,stamp,t:canonicalMicros(stamp)};
  })
   .filter(x=>x.stamp&&Number.isFinite(x.t)).sort((a,b)=>a.t-b.t);
  return {indexed,byStamp:new Map(indexed.map(x=>[x.stamp,x.p]))};
 }
 function cursorReading(index,stamp,allowNearby=false){
  const key=canonical(stamp),target=canonicalMicros(key);
  if(!key||!Number.isFinite(target))return null;
  if(index.byStamp.has(key))return {point:index.byStamp.get(key),offsetUs:0};
  if(!allowNearby||!index.indexed.length)return null;
  const rows=index.indexed;
  let lo=0,hi=rows.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(rows[mid].t<target)lo=mid+1;else hi=mid;}
  const a=rows[lo-1],b=rows[lo],da=a?target-a.t:Infinity,db=b?b.t-target:Infinity;
  if(da===db)return null;
  const chosen=da<db?a:b,offset=chosen.t-target;
  if(Math.abs(offset)>RAW_CURSOR_MAX_OFFSET_US||!rawCursorPoint(chosen.p))return null;
  // A duplicate candidate or explicit break is not trustworthy for contextual matching.
  const i=da<db?lo-1:lo;
  if(rows[i-1]?.t===chosen.t||rows[i+1]?.t===chosen.t||b?.p.breakBefore)return null;
  return {point:chosen.p,offsetUs:offset};
 }
 function nearest(values,target){let lo=0,hi=values.length-1;if(!values.length||!Number.isFinite(target))return -1;while(lo<hi){const m=(lo+hi)>>1;if(values[m]<target)lo=m+1;else hi=m;}return lo&&target-values[lo-1]<=values[lo]-target?lo-1:lo;}
 function available(){return !!(root.echarts?.version==="6.1.0"&&root.document&&typeof root.MutationObserver==="function"&&typeof root.ResizeObserver==="function");}
 function schedule(){if(scheduled)return;scheduled=root.requestAnimationFrame(scan);}
 function scheduleOrphanSweep(delay){
  if(orphanSweep)root.clearTimeout(orphanSweep);
  orphanSweep=root.setTimeout(()=>{orphanSweep=0;schedule();},Math.max(1,Math.ceil(delay)));
 }
 function scan(){
  root.RakursV7?.releaseDetachedCharts?.();
  scheduled=0;const nextTheme=root.document.body?.dataset.theme||"light";
  let nextSweep=Infinity;
  for(const e of entries){
   if(!e.host.isConnected){
    const remaining=ORPHAN_GRACE_MS-(performance.now()-e.created);
    if(e.seen||remaining<=0)e.dispose();else nextSweep=Math.min(nextSweep,remaining);
    continue;
   }
   e.seen=true;
   const width=e.canvas.clientWidth,height=e.canvas.clientHeight;
   if(!width||!height){e.size=null;continue;}
   try{
    if(!e.chart)e.mount();
    else{
     if(!e.size||e.size[0]!==width||e.size[1]!==height)e.chart.resize();
     if(e.theme!==nextTheme||(e.responsiveAxis&&e.axisCompact!==(width<520)))e.redraw();
    }
    e.theme=nextTheme;e.size=[width,height];if(e.responsiveAxis)e.axisCompact=width<520;
   }
   catch(error){console.warn("RAKURS product chart fallback",error);e.fallback();}
  }
  if(Number.isFinite(nextSweep))scheduleOrphanSweep(nextSweep);
  else if(orphanSweep){root.clearTimeout(orphanSweep);orphanSweep=0;}
 }
 function disposeAll(){
  if(scheduled)root.cancelAnimationFrame(scheduled);scheduled=0;
  if(orphanSweep)root.clearTimeout(orphanSweep);orphanSweep=0;
  if(hoverFrame)root.cancelAnimationFrame(hoverFrame);hoverFrame=0;pendingHover=null;
  for(const e of [...entries])e.dispose();
  observer?.disconnect();resizer?.disconnect();observer=null;resizer=null;
 }
 function watch(){
  if(observer)return;
  observer=new MutationObserver(records=>{
   if(records.some(r=>r.type==="attributes"||r.type==="childList"&&[...r.addedNodes,...r.removedNodes].some(n=>n.nodeType===1&&!n.closest?.(".product-echarts-canvas"))))schedule();
  });
  observer.observe(root.document.body,{subtree:true,childList:true,attributes:true,attributeFilter:["data-theme","open","hidden"]});
  resizer=new ResizeObserver(records=>{if(records.some(r=>r.target.__rakursProductEntry))schedule();});
 }
 function bars(config){
  if(!available()||!config.entries?.length)return null;
  const host=document.createElement("div");host.className="product-echarts-bars";
  host.setAttribute("role","img");host.setAttribute("aria-label",config.label);
  const canvas=document.createElement("div");canvas.className="product-echarts-canvas";canvas.style.height=Math.max(110,config.entries.length*27+45)+"px";host.appendChild(canvas);
  let chart=null,disposed=false;
  const e={host,canvas,chart:null,sync:false,created:performance.now(),seen:false,mount,redraw,dispose,fallback,show(){}};
  function redraw(){
   if(!chart)return;const dark=root.document.body.dataset.theme==="dark",ink=dark?"#e8f2fd":"#1b304c",muted=dark?"#b6c9de":"#617891",grid=dark?"#35516a":"#dce6f2";
   const nums=config.entries.map(x=>x.value).filter(v=>v!=null&&Number.isFinite(v));
   const voltZoom=(config.unit==="В"||config.unit==="V")&&nums.length&&Math.min(...nums)>=150;
   const fmtBar=v=>{if(v==null)return "—";if(config.fixedPowerDigits){if(config.unit==="кВт")return root.RakursV7Model.uiNumber(v,3);if(config.unit==="В"||config.unit==="V")return root.RakursV7Model.uiNumber(v,1);if(config.unit==="А"||config.unit==="A")return root.RakursV7Model.uiNumber(v,2);}return String(v).replace(".",",");};
   const xAxis=voltZoom?{type:"value",min:Math.floor((Math.min(...nums)-10)/10)*10,max:Math.ceil((Math.max(...nums)+5)/10)*10,axisLabel:{color:muted},splitLine:{lineStyle:{color:grid}}}:{type:"value",axisLabel:{color:muted},splitLine:{lineStyle:{color:grid}}};
   chart.setOption({animation:false,grid:{left:48,right:62,top:8,bottom:27},xAxis,yAxis:{type:"category",inverse:true,data:config.entries.map(x=>x.name),axisLabel:{color:muted}},tooltip:{trigger:"item",renderMode:"richText",confine:true,backgroundColor:dark?"#152331":"#ffffff",borderColor:grid,textStyle:{color:ink},formatter:p=>p.name+": "+fmtBar(p.value)+" "+config.unit},series:[{type:"bar",barMaxWidth:16,data:config.entries.map((x,i)=>({value:x.value,itemStyle:{color:x.color||color("phase",i%2+1,dark),borderRadius:3}})),label:{show:true,position:"right",color:ink,fontSize:10,formatter:p=>p.value==null?"—":fmtBar(p.value)+" "+config.unit}}]},{notMerge:true});
   host.dataset.engine="echarts";
  }
  function mount(){chart=root.echarts.init(canvas,null,{renderer:"canvas",devicePixelRatio:Math.min(2,root.devicePixelRatio||1)});e.chart=chart;redraw();}
  function dispose(){if(disposed)return;disposed=true;cancelHover(e);resizer?.unobserve(canvas);chart?.dispose();chart=null;e.chart=null;delete canvas.__rakursProductEntry;entries.delete(e);}
  function fallback(){dispose();const legacy=config.fallback?.();if(legacy&&host.isConnected)host.replaceWith(legacy);else canvas.textContent="Діаграма недоступна";}
  watch();entries.add(e);canvas.__rakursProductEntry=e;resizer.observe(canvas);schedule();return host;
 }
 // Browser-local presentation only: bounded schema, no dates or measurements.
 const LEGEND_KEY="rakurs.chart.legends.v1",LEGEND_LIMIT=32;
 function legendPreferences(raw,key,names){
  if(!raw||typeof raw!=="object"||Array.isArray(raw)||!Object.hasOwn(raw,key)||!Array.isArray(raw[key]))return {};
  return Object.fromEntries(names.filter(n=>raw[key].includes(n)).map(n=>[n,false]));
 }
 function legendStorage(){
  try{const raw=JSON.parse(root.localStorage.getItem(LEGEND_KEY)||"{}");return raw&&typeof raw==="object"&&!Array.isArray(raw)?raw:{};}catch(_error){return {};}
 }
 function legendKey(names){
  if(names.length<2||names.length>16||names.some(n=>typeof n!=="string"||n.length>100))return null;
  return JSON.stringify(names);
 }
 function loadLegend(key,names){return key?legendPreferences(legendStorage(),key,names):{};}
 function saveLegend(key,names,selected){
  if(!key)return;
  try{
   const records=Object.entries(legendStorage()).filter(([k,v])=>k!==key&&k.length<=1800&&Array.isArray(v)&&v.length<=16&&v.every(n=>typeof n==="string"&&n.length<=100)).slice(-(LEGEND_LIMIT-1));
   const hidden=names.filter(n=>selected[n]===false);
   if(hidden.length)records.push([key,hidden]);
   root.localStorage.setItem(LEGEND_KEY,JSON.stringify(Object.fromEntries(records)));
  }catch(_error){}
 }
 // CSV includes only received chart records, not interpolated gap markers.
 // Text cells cannot become spreadsheet formulas; signed numeric readings
 // remain numbers and keep the original decimal representation.
 function csvCell(value,numeric=false){
  let s=value==null?"":String(value);
  if(numeric&&s&&!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(s))numeric=false;
  if(!numeric&&/^[\s\u0000-\u001f]*[=+@-]|^[\t\r\n]/.test(s))s="'"+s;
  return '"'+s.replace(/"/g,'""')+'"';
 }
 // Stable, self-describing exports: no invented device attribution.
 function exportContext(lines,unit,origin,end,route=""){
  const slug=s=>String(s||"").normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu,"-").replace(/^-+|-+$/g,"");
  const section=slug(String(route).split("?")[0].replace(/^#?\//,""))||"overview";
  const label={overview:"Огляд",grid:"Мережа",pv:"Сонячна генерація",parallel:"Паралельна система",archive:"Архів",history:"Історія",trends:"Графіки",battery:"АКБ",load:"Навантаження",inverter:"Інвертор"}[section]||section;
  const names=(lines||[]).map(l=>l.label||l.key||"Показник");
  const identities=(lines||[]).map(l=>slug([l.key,l.device_key||l.label].filter(Boolean).join("-"))).filter(Boolean);
  const iso=u=>Number.isFinite(u)?new Date(Math.floor(u/1000)).toISOString().replace(/\.\d{3}Z$/,"Z"):"unknown";
  const from=iso(origin),to=iso(end),span=(from+"_"+to).replace(/:/g,"-");
  return {filename:"rakurs-"+section+"-"+(identities.join("_").slice(0,104)||"series")+"-"+span,
          title:"RAKURS · "+label,series:names,unit:unit||"",from,to};
 }
 function exportQuality(p){
  return p.source_kind==="common_interval_mean"&&validNumber(p.value_decimal)===null&&
      (!p.quality||["estimated","good","valid"].includes(p.quality))?"missing":p.quality;
 }
 // Bounded full-domain envelope: each column represents real time, not row index.
 function previewColumns(data,domain,width=480){
  const bins=new Map();
  for(const [x,y] of data||[]){
   if(!Number.isFinite(x)||!Number.isFinite(y)||x<0||x>domain||!(domain>0))continue;
   const c=Math.min(width-1,Math.floor(x/domain*width)),v=bins.get(c);
   if(v){v.min=Math.min(v.min,y);v.max=Math.max(v.max,y);}else bins.set(c,{x:c,min:y,max:y});
  }
  return [...bins.values()].sort((a,b)=>a.x-b.x);
 }
 function seriesCSV(lines,unit){
  const intervals=(lines||[]).some(l=>(l.points||[]).some(p=>p.source_kind==="common_interval_mean"));
  const paired=(lines||[]).some(l=>(l.points||[]).some(p=>p.source_kind==="physical_batch_coordinate"));
  const mppt=(lines||[]).some(l=>(l.points||[]).some(p=>["mppt_interval_sample","gen_interval_sample","gen_interval_sum"].includes(p.source_kind)));
  const genSum=(lines||[]).some(l=>(l.points||[]).some(p=>p.source_kind==="gen_interval_sum"));
  const out=[[paired||mppt?"coordinate_utc":"observed_at_utc","series","signal_key","unit","value","quality","source_kind",...(intervals||mppt?["interval_start_utc","interval_end_utc"]:[]),...(paired?["batch_id","sample_times_utc"]:[]),...(mppt?["sample_at_utc"]:[]),...(genSum?["counter_sample_times_utc"]:[]),"device_key"].join(",")];
  for(const l of lines||[])for(const p of l.points||[]){
   const stamp=canonical(p.observed_at_utc);if(!stamp)continue;
   out.push([csvCell(stamp),csvCell(l.label),csvCell(l.key||""),csvCell(p.unit||l.unit||unit),csvCell(p.source_kind==="common_interval_mean"&&validNumber(p.value_decimal)===null?null:p.value_decimal,true),csvCell(exportQuality(p)),csvCell(l.forecast?"forecast":p.source_kind==="common_interval_mean"?"common_interval_mean":p.source_kind==="physical_batch_coordinate"?"physical_batch_coordinate":["mppt_interval_sample","gen_interval_sample","gen_interval_sum"].includes(p.source_kind)?p.source_kind:"archive_series"),...(intervals||mppt?[csvCell(p.interval_start_utc),csvCell(p.interval_end_utc)]:[]),...(paired?[csvCell(p.batch_id),csvCell(Array.isArray(p.sample_times_utc)?p.sample_times_utc.join(";"):"")]:[]),...(mppt?[csvCell(p.sample_at_utc)]:[]),...(genSum?[csvCell(Array.isArray(p.sample_times_utc)?p.sample_times_utc.join(";"):"")]:[]),csvCell(p.device_key||l.device_key||"")].join(","));
  }
  return "\ufeff"+out.join("\r\n")+"\r\n";
 }
 function energyCSV(buckets){
  const out=["start_utc,end_utc,signal_key,series,unit,value,status,first_at_utc,last_at_utc,counter_scope,state,complete_hours,expected_hours"];
  for(const b of buckets||[])for(const [key,name] of energyMetrics){
   const r=energyReading(b,key);
   out.push([csvCell(canonical(b.start)),csvCell(canonical(b.end)),csvCell(key),csvCell(name),csvCell("kWh"),csvCell(r.value,true),csvCell(r.status),csvCell(canonical(r.first_at)),csvCell(canonical(r.last_at)),csvCell(b.counter_scope),csvCell(r.state),csvCell(r.complete_hours,true),csvCell(r.expected_hours,true)].join(","));
  }
  return "\ufeff"+out.join("\r\n")+"\r\n";
 }
 function downloadCSV(filename,content){
  const url=root.URL.createObjectURL(new Blob([content],{type:"text/csv;charset=utf-8"}));
  const a=document.createElement("a");a.download=filename+".csv";a.href=url;
  try{a.click();}finally{root.setTimeout(()=>root.URL.revokeObjectURL(url),1000);}
 }
 // Shared controls for the actual visible chart. No external export service.
 async function contextualPNG(chart,context){
  const dark=document.body.dataset.theme==="dark",background=dark?"#14293e":"#ffffff",ink=dark?"#e8f2fd":"#1b304c";
  const image=new Image();image.src=chart.getDataURL({type:"png",pixelRatio:2,backgroundColor:background});await image.decode();
  const canvas=document.createElement("canvas");canvas.width=Math.max(360,image.naturalWidth);
  const ctx=canvas.getContext("2d");if(!ctx)throw Error("PNG canvas unavailable");
  const lines=[];ctx.font="24px system-ui,sans-serif";
  function wrap(value){
   let line="";
   for(const word of String(value).split(/\s+/)){
    if(line&&ctx.measureText(line+" "+word).width>canvas.width-40){lines.push(line);line="";}
    line+=(line?" ":"")+word;
   }
   if(line)lines.push(line);
  }
  wrap(context.title);
  if(context.series?.length)wrap("Показники та джерела: "+context.series.join(" · "));
  if(context.unit)wrap("Одиниця: "+context.unit);
  if(context.from&&context.to)wrap("Період завантажених даних (UTC): "+context.from+" — "+context.to);
  wrap("Шкала часу графіка: Europe/Kyiv · PNG відображає поточний масштаб і легенду");
  const h=lines.length*34+30;canvas.height=h+image.naturalHeight;
  ctx.fillStyle=background;ctx.fillRect(0,0,canvas.width,canvas.height);ctx.fillStyle=ink;ctx.font="24px system-ui,sans-serif";
  lines.forEach((line,i)=>ctx.fillText(line,20,30+i*34,canvas.width-40));
  ctx.drawImage(image,0,h);
  return canvas.toDataURL("image/png");
 }
 function chartActions(host,getChart,filename="rakurs-chart",resetZoom=null,zoomBy=null,csv=null,resetLegend=null,context=null,compact=false){
  const row=document.createElement("div");row.className="rakurs-chart-actions";
  const button=(label,action,parent=row)=>{const b=document.createElement("button");b.type="button";b.className="rv7-range rakurs-chart-action";b.textContent=label;b.onclick=action;parent.appendChild(b);return b;};
  const status=document.createElement("span");status.setAttribute("role","status");status.className="subtle";
  const full=button("На весь екран",async()=>{
   try{if(document.fullscreenElement===host){await document.exitFullscreen();return;}
    if(!host.requestFullscreen)throw Error("fullscreen unavailable");await host.requestFullscreen();}
   catch(_error){status.textContent="Повноекранний режим недоступний у цьому браузері.";}
  });
  // Host-local listener: removed with its chart, never retained by document.
  const fullscreenState=()=>{
   const active=document.fullscreenElement===host;
   full.textContent=compact?(active?"⊡":"⛶"):active?"Вийти з повного екрана":"На весь екран";
   full.title=active?"Вийти з повного екрана":"На весь екран";
   full.setAttribute("aria-label",active?"Вийти з повноекранного графіка":"Повноекранний графік");
   full.setAttribute("aria-pressed",String(active));
   if(active)status.textContent="";
  };
  host.addEventListener("fullscreenchange",fullscreenState);
  fullscreenState();
  if(zoomBy){
   const plus=button("＋",()=>{if(getChart())zoomBy(.5);});plus.setAttribute("aria-label","Збільшити масштаб");plus.title="Збільшити масштаб";
   const minus=button("−",()=>{if(getChart())zoomBy(2);});minus.setAttribute("aria-label","Зменшити масштаб");minus.title="Зменшити масштаб";
  }
  if(resetZoom){const b=button(compact?"↺":"Скинути масштаб",()=>{if(getChart())resetZoom();});b.setAttribute("aria-label","Скинути масштаб");b.title="Скинути масштаб";}
  const menu=compact?document.createElement("details"):null;
  const exportParent=menu||row;
  if(menu){menu.className="rakurs-chart-export";const summary=document.createElement("summary");summary.textContent="⇩";summary.setAttribute("aria-label","Експорт графіка");summary.title="Експорт CSV / PNG";menu.appendChild(summary);row.appendChild(menu);}
  button("PNG",async()=>{
   try{const chart=getChart();if(!chart){status.textContent="Графік ще не готовий до експорту.";return;}const info=typeof context==="function"?context():context;const a=document.createElement("a");a.download=(info?.filename||filename)+".png";
    a.href=await contextualPNG(chart,info||{title:"RAKURS · "+filename});a.click();}
   catch(_error){status.textContent="Не вдалося експортувати графік.";}
   if(menu)menu.open=false;
  },exportParent);
  if(csv){
   const exportButton=button("CSV",()=>{try{downloadCSV(filename,csv());status.textContent="CSV: завантажені дані графіка (усі серії, без інтерполяції).";}catch(_error){status.textContent="Не вдалося експортувати CSV.";}if(menu)menu.open=false;},exportParent);
   exportButton.setAttribute("aria-label","CSV · завантажені дані графіка");
   exportButton.title="Усі завантажені серії; масштаб і легенда не фільтрують CSV. Для повного архіву використовуйте Архів.";
  }
  if(resetLegend)button("Усі серії",resetLegend).setAttribute("aria-label","Показати всі серії графіка");
  row.appendChild(status);return row;
 }
 const energyMetrics=[
  ["pv","Сонячна генерація","pv",1],
  ["battery_discharge_total","Розряд АКБ","battery",1],
  ["grid_import_total","Імпорт","grid",1],
  ["load_energy_total","Споживання","load",-1],
  ["battery_charge_total","Заряд АКБ","battery",-1],
  ["grid_export_total","Експорт","grid",-1]
 ];
 function calendarReading(r){
  const n=validNumber(r?.value),available=validNumber(r?.available_kwh),complete=r?.complete_hours,expected=r?.expected_hours;
  if(!Number.isInteger(complete)||!Number.isInteger(expected)||expected<=0||complete<0||complete>expected)return {value:null,status:"invalid"};
  const full=complete===expected&&["exact","estimated"].includes(r.state)&&n!==null&&n>=0;
  const partial=r.state==="partial"&&complete>0&&complete<expected&&available!==null&&available>=0;
  return {...r,value:full?n:partial?available:null,status:full?"full":partial?"partial":r.state==="partial"?"partial":["reset","invalid","future","missing"].includes(r.state)?r.state:"missing",
          first_at:null,last_at:null};
 }
 function energyReading(bucket,key){
  if(bucket.counter_scope==="branch_gross_sum")return calendarReading(bucket.channels?.[key]);
  const valid=r=>r&&["full","partial"].includes(r.status)&&validNumber(r.value)!==null&&Number(r.value)>=0;
  if(key!=="pv"){const r=bucket.channels?.[key];return valid(r)?{...r,value:Number(r.value)}:{...r,value:null,status:r?.status||"missing"};}
  const a=bucket.channels?.pv1,b=bucket.channels?.pv2;
  if(!valid(a)||!valid(b)||canonical(a.first_at)!==canonical(b.first_at)||canonical(a.last_at)!==canonical(b.last_at)||!canonical(a.first_at)||!canonical(a.last_at))return {value:null,status:"missing"};
  return {...a,value:Number(a.value)+Number(b.value),status:a.status==="full"&&b.status==="full"?"full":"partial"};
 }
 function energySummary(buckets){
  if((buckets||[]).some(b=>b.counter_scope==="branch_gross_sum")){
   const rows=buckets.filter(b=>b.counter_scope==="branch_gross_sum"&&Number.isInteger(b.common?.matched_hours)&&b.common.matched_hours>0&&b.common.matched_hours<=b.expected_hours&&energyMetrics.every(([k])=>validNumber(b.common?.channels?.[k])!==null&&Number(b.common.channels[k])>=0));
   const hours=rows.reduce((s,b)=>s+b.common.matched_hours,0);
   return {covered:rows.length,total:buckets.length,hours,expectedHours:buckets.reduce((s,b)=>s+(b.expected_hours||0),0),seconds:hours*3600,
      totals:Object.fromEntries(energyMetrics.map(([k])=>[k,rows.length?rows.reduce((s,b)=>s+Number(b.common.channels[k]),0):null]))};
  }
  const covered=(buckets||[]).filter(b=>energyMetrics.every(([k])=>energyReading(b,k).status==="full"&&energyReading(b,k).value!==null));
  const totals=Object.fromEntries(energyMetrics.map(([k])=>[k,covered.length?covered.reduce((sum,b)=>sum+energyReading(b,k).value,0):null]));
  return {covered:covered.length,total:(buckets||[]).length,seconds:covered.reduce((s,b)=>s+(Date.parse(b.end)-Date.parse(b.start))/1000,0),totals};
 }
 function energyColor(key,dark){
  const palette=root.RakursV7Model?.SERIES_COLORS;
  if(root.document?.body?.dataset.route==="overview"&&palette){
   if(key==="pv")return palette.pv1;
   if(/^battery/.test(key))return palette.battery;
   if(/^grid/.test(key))return palette.grid;
   if(/^load/.test(key))return palette.load;
   if(/^generator/.test(key))return palette.generator;
  }
  if(key==="battery_charge_total")return dark?"#3ea68e":"#176f60";
  if(key==="grid_export_total")return dark?"#e6a3bc":"#b65079";
  return color(key==="pv"?"pv_power":key,1,dark);
 }
 // Accounting Sankey: all links end at a common ledger, never infer source-to-sink attribution.
 const balanceFlows=[
  ["pv1","PV Deye №1","in"],["pv2","PV Deye №2","in"],
  ["grid_import_total","Імпорт мережі","in"],["battery_discharge_total","Розряд АКБ","in"],
  ["load_energy_total","Офіс","out"],["grid_export_total","Експорт мережі","out"],
  ["battery_charge_total","Заряд АКБ","out"]
 ];
 function balanceFlowModel(summary){
  if(!summary?.channels||!(summary.matched_buckets>0))return null;
  const flows=balanceFlows.map(([key,label,side])=>({key,label,side,value:validNumber(summary.channels[key])}));
  if(flows.some(f=>f.value===null||f.value<0))return null;
  const incoming=flows.filter(f=>f.side==="in").reduce((s,f)=>s+f.value,0);
  const outgoing=flows.filter(f=>f.side==="out").reduce((s,f)=>s+f.value,0);
  const residual=validNumber(summary.residual_kwh), reportedIn=validNumber(summary.incoming_kwh),reportedOut=validNumber(summary.outgoing_kwh);
  const tolerance=1e-9*Math.max(1,incoming,outgoing);
  if(residual===null||reportedIn===null||reportedOut===null||Math.abs(incoming-reportedIn)>tolerance||Math.abs(outgoing-reportedOut)>tolerance||Math.abs(incoming-outgoing-residual)>tolerance)return null;
  if(residual!==0)flows.push({key:"residual",label:"Нев’язка обліку",side:residual>0?"out":"in",value:Math.abs(residual)});
  return {flows,incoming,outgoing,residual,total:Math.max(incoming,outgoing)};
 }
 function balanceComparison(current,reference){
  const a=balanceFlowModel(current),b=balanceFlowModel(reference);
  if(!a||!b)return null;
  const complete=s=>Number(s.expected_seconds)>0&&Number(s.matched_seconds)===Number(s.expected_seconds)&&Number(s.full_buckets)===Number(s.expected_buckets);
  const comparable=complete(current)&&complete(reference);
  return {comparable,rows:balanceFlows.map(([key,label])=>{
   const value=a.flows.find(f=>f.key===key).value,previous=b.flows.find(f=>f.key===key).value;
   return {key,label,value,previous,delta:comparable?value-previous:null,percent:comparable&&previous>0?100*(value-previous)/previous:null};
  })};
 }
 function balanceDiagram(summary){
  const model=balanceFlowModel(summary);if(!model||!root.document)return null;
  const host=document.createElement("section");host.className="product-balance-flow";
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("viewBox","0 0 720 350");svg.setAttribute("width","100%");svg.setAttribute("role","img");svg.setAttribute("aria-label","Потоки за узгодженими лічильниками через спільний вузол обліку");host.appendChild(svg);
  const make=(tag,attrs,content)=>{const el=document.createElementNS(svg.namespaceURI,tag);for(const [k,v] of Object.entries(attrs))el.setAttribute(k,String(v));if(content!==undefined)el.textContent=content;svg.appendChild(el);return el;};
  const fmt=v=>v.toLocaleString("uk-UA",{maximumFractionDigits:3})+" кВт·год";
  const detail=document.createElement("p");detail.className="subtle";detail.setAttribute("role","status");detail.textContent="Оберіть канал для перегляду його частки.";
  const controls=document.createElement("div");controls.className="rakurs-energy-legend";controls.setAttribute("aria-label","Канали енергобалансу");
  const paths=[],buttons=[];let active=null;
  function choose(key){
   active=active===key?null:key;
   for(const item of paths)item.path.setAttribute("opacity",active===null||active===item.key?".82":".15");
   for(const b of buttons)b.setAttribute("aria-pressed",String(b.dataset.flow===active));
   const flow=model.flows.find(f=>f.key===active);
   detail.textContent=flow?flow.label+": "+fmt(flow.value)+(model.total>0?" · "+(100*flow.value/model.total).toLocaleString("uk-UA",{maximumFractionDigits:2})+"% від більшої сторони балансу":""):"Оберіть канал для перегляду його частки.";
  }
  const palette={pv1:"#d89b26",pv2:"#d46b35",grid_import_total:"#8266b8",grid_export_total:"#8266b8",battery_discharge_total:"#259b83",battery_charge_total:"#259b83",load_energy_total:"#367fc5",residual:"#86909d"};
  const scale=model.total>0?194/model.total:0;
  const hubX=350,hubW=20;
  make("rect",{x:hubX,y:52,width:hubW,height:194,rx:4,fill:"currentColor",opacity:.24});
  make("text",{x:360,y:31,"text-anchor":"middle",fill:"currentColor","font-size":13},"Вузол обліку");
  for(const side of ["in","out"]){
   const rows=model.flows.filter(f=>f.side===side);let offset=52,edge=30;
   rows.forEach((f,i)=>{
    const left=side==="in",thickness=f.value*scale,center=offset+thickness/2,y=edge+thickness/2;
    edge+=thickness+24;
    const start=left?158:hubX+hubW,end=left?hubX:562,sy=left?y:center,ey=left?center:y;
    if(thickness>0){const path=make("path",{d:"M "+start+" "+sy+" C "+(start+70)+" "+sy+" "+(end-70)+" "+ey+" "+end+" "+ey,fill:"none",stroke:palette[f.key],"stroke-width":thickness,opacity:.82});paths.push({key:f.key,path});}
    offset+=thickness;
    const x=left?8:712,anchor=left?"start":"end";
    make("text",{x,y:y-3,fill:"currentColor","font-size":13,"text-anchor":anchor},f.label);
    make("text",{x,y:y+10,fill:"currentColor","font-size":11,"font-weight":650,"text-anchor":anchor,"data-flow-value":f.key},fmt(f.value));
    const b=document.createElement("button");b.type="button";b.dataset.flow=f.key;b.textContent=f.label+" · "+fmt(f.value);b.setAttribute("aria-pressed","false");b.onclick=()=>choose(f.key);controls.appendChild(b);buttons.push(b);
   });
  }
  host.append(controls,detail);return host;
 }
 function energyProfile(config){
  const metrics=config.metricKeys?energyMetrics.filter(([key])=>config.metricKeys.includes(key)):energyMetrics;
  if(!metrics.length)return null;
  const hasMeasurements=config.buckets?.some(b=>metrics.some(([key])=>energyReading(b,key).value!==null));
  if(!available()||!config.buckets?.length||(!hasMeasurements&&!(config.route==="overview"&&config.showEmpty===true)))return null;
  const host=document.createElement("div");host.className="product-echarts product-energy-profile";host.dataset.empty=String(!hasMeasurements);
  const canvas=document.createElement("div");canvas.className="product-echarts-canvas";host.appendChild(canvas);
  const names=metrics.map(m=>m[1]),prefKey=config.preferenceKey||"energy-profile";
  let chart=null,disposed=false,selected=config.initialIndex??config.buckets.length-1,legendSelection=loadLegend(prefKey,names),zoom=null;
  function choose(index,operator=true){if(!Number.isInteger(index)||index<0||index>=config.buckets.length)return;selected=index;host.dataset.energyInterval=String(index);chart?.setOption({series:[{id:metrics[0][0],markLine:{data:[{xAxis:String(index)}]}}]});config.onSelect?.(index,operator);}
  host.selectEnergyInterval=choose;host.dataset.energyInterval=String(selected);
  const legend=document.createElement("div");legend.className="rakurs-energy-legend";legend.setAttribute("aria-label","Серії енергопрофілю");
  for(const [key,name] of metrics){
   const b=document.createElement("button");b.type="button";b.dataset.energySeries=key;b.setAttribute("aria-pressed",String(legendSelection[name]!==false));
   const dot=document.createElement("i");dot.dataset.energyKey=key;b.append(dot,document.createTextNode(name));
   b.onclick=()=>{legendSelection[name]=legendSelection[name]===false;b.setAttribute("aria-pressed",String(legendSelection[name]));saveLegend(prefKey,names,legendSelection);chart?.dispatchAction({type:legendSelection[name]?"legendSelect":"legendUnSelect",name});};
   legend.appendChild(b);
  }
  host.prepend(legend);
  const e={host,canvas,chart:null,sync:false,responsiveAxis:config.route==="overview",created:performance.now(),seen:false,mount,redraw,dispose,fallback,show(){}};
  const resetLegend=()=>{legendSelection={};saveLegend(prefKey,names,legendSelection);for(const b of legend.children)b.setAttribute("aria-pressed","true");for(const name of names)chart?.dispatchAction({type:"legendSelect",name});};
  const zoomBy=factor=>{
   const z=chart?.getOption().dataZoom?.[0];if(!z)return;
   chart.dispatchAction({type:"dataZoom",...zoomWindow(z.start,z.end,factor,100/config.buckets.length)});
  };
  const exportInfo=exportContext(metrics.map(([key,label])=>({key,label})), "кВт·год",Date.parse(config.buckets[0].start)*1000,Date.parse(config.buckets.at(-1).end)*1000,config.route||"energy-profile");
  host.appendChild(chartActions(host,()=>chart,exportInfo.filename,()=>{zoom=null;chart?.dispatchAction({type:"dataZoom",start:0,end:100});},zoomBy,config.csv||(()=>energyCSV(config.buckets)),resetLegend,exportInfo,config.route==="overview"));
  function redraw(){
   if(!chart)return;
   const dark=document.body.dataset.theme==="dark",ink=dark?"#e8f2fd":"#1b304c",muted=dark?"#b6c9de":"#617891",grid=dark?"#35516a":"#dce6f2";
   const overviewAxis=config.route==="overview",axisInk=overviewAxis?ink:muted,axisGrid=overviewAxis?(dark?"#52697f":"#a9bbcd"):grid;
   const labels=config.buckets.map((b,i)=>String(i));
   const duplicates=new Set(),seen=new Set();for(const b of config.buckets){if(seen.has(b.label))duplicates.add(b.label);seen.add(b.label);}
   const labelAt=i=>{
     const b=config.buckets[Number(i)];if(!b)return "";
     const label=duplicates.has(b.label)?b.local_key:b.label;
     if(!overviewAxis)return label;
     const now=config.asOf??Date.now(),start=Date.parse(b.start),end=Date.parse(b.end);
     if(start>now)return "{future|"+label+"}";
     if(end>now)return "{pending|"+label+"}";
     if(!metrics.some(([key])=>energyReading(b,key).value!==null))return "{missing|"+label+"}";
     return label;
   };
   const series=metrics.map(([key,name,,sign])=>({
    name,id:key,type:"bar",stack:"energy",stackStrategy:"samesign",barMaxWidth:28,
    itemStyle:{color:energyColor(key,dark)},data:config.buckets.map(b=>{
     const r=energyReading(b,key);
     return {value:r.value===null?null:sign*r.value,
       itemStyle:r.status==="partial"?{opacity:.48,decal:{symbol:"rect",dashArrayX:[1,2],dashArrayY:[3,3],rotation:Math.PI/4}}:undefined};
    })
   }));
   series[0].markLine={silent:true,symbol:"none",label:{show:false},lineStyle:{color:ink,width:1.5,type:"dashed"},data:[{xAxis:String(selected)}]};
   chart.setOption({animation:false,legend:{show:false,data:metrics.map(m=>m[1]),selected:legendSelection},grid:{left:48,right:12,top:28,bottom:48},xAxis:{type:"category",data:labels,axisLabel:{color:axisInk,hideOverlap:true,formatter:labelAt,...(config.route==="overview"?{fontSize:canvas.clientWidth<520?12:13,rich:{future:{color:muted},pending:{color:dark?"#f8bd63":"#92520b",fontWeight:"bold"},missing:{color:dark?"#f6a5a5":"#b42318"}}}:{})},axisLine:{lineStyle:{color:axisGrid}}},yAxis:{type:"value",name:"кВт·год",nameTextStyle:{color:axisInk,...(config.route==="overview"?{fontSize:canvas.clientWidth<520?12:13}:{})},axisLabel:{color:axisInk,...(config.route==="overview"?{fontSize:canvas.clientWidth<520?12:13}:{})},splitLine:{lineStyle:{color:axisGrid}}},tooltip:{trigger:"axis",renderMode:"richText",confine:true,backgroundColor:dark?"#152331":"#ffffff",borderColor:grid,textStyle:{color:ink},formatter:p=>{const b=config.buckets[p[0]?.dataIndex];if(!b)return "";const overview=config.route==="overview";
    const heading=overview&&config.intervalLabel?config.intervalLabel(b):b.label;
    return [heading,...metrics.filter(([,n])=>legendSelection[n]!==false).map(([k,n])=>{const r=energyReading(b,k);return n+": "+(r.value===null?"—":(overview?root.RakursV7Model.uiMetric(r.value,"кВт·год"):r.value.toLocaleString("uk-UA",{maximumFractionDigits:2})+" кВт·год")+(r.status==="partial"?" · частково":"")+(r.expected_hours!=null?" · "+r.complete_hours+"/"+r.expected_hours+" год":""));})].join("\n");}},dataZoom:[{type:"slider",height:18,bottom:7,filterMode:"none",...zoom},{type:"inside",filterMode:"none",zoomOnMouseWheel:"ctrl",...zoom}],series},{notMerge:true});
   host.dataset.engine="echarts";
  }
  function mount(){
   chart=root.echarts.init(canvas,null,{renderer:"canvas",devicePixelRatio:Math.min(2,root.devicePixelRatio||1)});e.chart=chart;
   chart.on("legendselectchanged",event=>{legendSelection=event.selected;saveLegend(prefKey,names,legendSelection);for(const b of legend.children){const name=metrics.find(m=>m[0]===b.dataset.energySeries)?.[1];b.setAttribute("aria-pressed",String(legendSelection[name]!==false));}});
   chart.on("datazoom",()=>{const z=chart.getOption().dataZoom?.[0];if(z)zoom={start:z.start,end:z.end};});
   chart.getZr().on("click",event=>{if(!chart.containPixel({gridIndex:0},[event.offsetX,event.offsetY]))return;const p=chart.convertFromPixel({gridIndex:0},[event.offsetX,event.offsetY]);const index=Math.round(p[0]);if(index>=0&&index<config.buckets.length){choose(index);}});
   redraw();
  }
  function dispose(){if(disposed)return;disposed=true;cancelHover(e);resizer?.unobserve(canvas);chart?.dispose();chart=null;e.chart=null;delete canvas.__rakursProductEntry;entries.delete(e);}
  function fallback(){dispose();canvas.textContent="Графік недоступний. Значення доступні в таблиці.";host.dataset.engine="error";}
  host.tabIndex=0;host.setAttribute("aria-label",config.label||"Профіль енергії. Стрілки вибирають інтервал.");
  host.addEventListener("keydown",event=>{if(event.target!==host||!["ArrowLeft","ArrowRight","Home","End"].includes(event.key))return;event.preventDefault();choose(event.key==="Home"?0:event.key==="End"?config.buckets.length-1:Math.max(0,Math.min(config.buckets.length-1,selected+(event.key==="ArrowLeft"?-1:1))));});
  watch();entries.add(e);canvas.__rakursProductEntry=e;resizer.observe(canvas);schedule();return host;
 }
 // Conditional points are a visual-only scatter, never line/cursor/CSV input.
 function conditionalScatter(rows,origin,end){
  if(!Array.isArray(rows)||rows.length>32)return [];
  return rows.flatMap(p=>{
   const t=micros(p.observed_at_utc),v=validNumber(p.value_decimal);
   if(p.quality!=="conditional_unapproved"||!Number.isFinite(t)||t<origin||t>end||v===null||
      ![1271477,1271506,1271534,1271538].includes(p.frame_id))return [];
   return [{value:[t-origin,v],stamp:canonical(p.observed_at_utc),frame_id:p.frame_id,label:String(p.label||"Показник")}];
  });
 }
 function create(config){
  if(!available())return null;
  const host=document.createElement("div");host.className="chart product-timeseries product-echarts";host.tabIndex=0;host.setAttribute("role","group");host.setAttribute("aria-label",config.label||"Інтерактивний графік · стрілки вибирають запис");
  const caption=document.createElement("div");caption.className="product-chart-label";
  const canvas=document.createElement("div");canvas.className="product-echarts-canvas";
  host.append(caption,canvas);
  const prepared=(config.lines||[]).map(l=>({...l,points:l.points||[],cursorIndex:cursorIndex(l.points||[])}));
  const measured=prepared.some(l=>!l.forecast&&l.points.some(p=>validNumber(p.value_decimal)!==null));
  // Reuse the cursor index for the domain, coordinates and line data.
  // Keep raw timestamps for selection and gaps in the rendered series.
  const byStamp=new Map();
  for(const line of prepared){
   if(measured&&line.forecast)continue;
   for(const {stamp,p,t} of line.cursorIndex.indexed){
    if(config.calendarIntervals||validNumber(p.value_decimal)!==null)byStamp.set(stamp,[stamp,p.observed_at_utc,t]);
   }
  }
  const stamps=[...byStamp.values()].sort((a,b)=>a[2]-b[2]);
  if(!stamps.length)return null;
  const {origin,end}=config.calendarIntervals&&Number.isFinite(config.start)&&Number.isFinite(config.end)&&config.end>config.start?{origin:config.start*1000,end:config.end*1000}:chartDomain([stamps[0][0],stamps.at(-1)[0]],config.start,config.end);
  const max=Math.max(1,end-origin),coords=stamps.map(([, ,t])=>t-origin);
  const conditional=config.calendarIntervals?[]:conditionalScatter(config.conditionalPoints,origin,end);
  const conditionalName="Умовні точки V1066";
  const preparedData=prepared.map(l=>indexedPoints(l.cursorIndex.indexed,origin,config.maxGap));
  let selected=config.preserveEmptySelection?canonical(config.initialStamp):config.initialStamp?canonical(config.initialStamp):config.sync!==false&&cursor&&micros(cursor)>=origin&&micros(cursor)<=end?cursor:stamps.at(-1)[0];
  const names=prepared.map(l=>l.label||config.unit||"Показник"),prefKey=legendKey(names);
  let chart=null,disposed=false,zoom=null,hoverStamp=null,paintedCursor=undefined,legendSelection=loadLegend(prefKey,names);
  const e={host,canvas,chart:null,sync:config.sync!==false,responsiveAxis:config.overviewPresentation===true,created:performance.now(),seen:false,mount,redraw,show,dispose,fallback,hover:showHover,domain:origin+"|"+end,timeDomain:[origin,end],applyZoom:applyLinkedZoom,onLinkedSelect:config.onLinkedSelect};
  function show(stamp){
   selected=canonical(stamp);
   host.dataset.stamp=selected||"";
   const interval=config.calendarIntervals&&prepared[0]?.cursorIndex.byStamp.get(selected);
   caption.textContent=interval?"Інтервал · "+timeText(canonical(interval.interval_start_utc),config.hideSubseconds)+" — "+timeText(canonical(interval.interval_end_utc),config.hideSubseconds):timeText(selected,config.hideSubseconds)+(selected&&(micros(selected)<origin||micros(selected)>end||(config.calendarIntervals&&micros(selected)===end))?" · поза періодом":config.calendarIntervals&&selected?" · не межа календарного інтервалу":"");
   paintPreviewCursor();
   if(!chart||paintedCursor===selected)return;
   paintedCursor=selected;
   const x=micros(selected)-origin;
   chart.setOption({series:[{id:"shared-cursor",markLine:{data:Number.isFinite(x)&&x>=0&&x<=max?[{xAxis:x}]:[]}}]});
  }
  function showHover(stamp){
   if(!chart)return;const x=micros(stamp)-origin;if(stamp===hoverStamp)return;hoverStamp=stamp;
   chart.setOption({series:[{id:"shared-hover",markLine:{data:Number.isFinite(x)&&x>=0&&x<=max?[{xAxis:x}]:[]}}]});
  }
  function pick(index){
   if(index<0||index>=stamps.length)return;
   const [s,raw]=stamps[index];show(s);if(e.sync)select(s,e);config.onSelect?.(raw,Date.parse(raw));
  }
  function intervalIndex(x){
   const rows=prepared[0]?.points||[],target=origin+x;
   // Weather buckets are selectable even when the value is missing. Do not
   // substitute a neighbouring bucket or change common-interval mean semantics.
   const p=config.calendarIntervals?rows.find(p=>micros(p.interval_start_utc)<=target&&target<micros(p.interval_end_utc)):intervalSample(rows,target);
   const key=p&&canonical(p.observed_at_utc);
   return key?stamps.findIndex(([s])=>s===key):-1;
  }
  const pointerIndex=x=>(config.intervalSelection||config.calendarIntervals)?intervalIndex(x):nearest(coords,x);
  let preview=null,previewCursor=null;
  const makeSvg=(tag,attrs)=>{const n=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const [k,v] of Object.entries(attrs||{}))n.setAttribute(k,v);return n;};
  if(config.zoom){
   preview=makeSvg("svg",{class:"product-time-preview",viewBox:"0 0 480 28",preserveAspectRatio:"none","aria-label":"Огляд повного часового періоду; виберіть час","role":"img"});
   preview.dataset.domainUs=String(max);
   preview.addEventListener("click",ev=>{const r=preview.getBoundingClientRect();if(r.width>0){const x=Math.max(0,Math.min(1,(ev.clientX-r.left)/r.width))*max;const i=pointerIndex(x);if(i>=0)pick(i);}});
   host.appendChild(preview);
  }
  function drawPreview(dark){
   if(!preview)return;
   preview.replaceChildren();
   const columns=preparedData.map(p=>previewColumns(p.data,max));
   const valid=columns.flatMap(a=>a.flatMap(v=>[v.min,v.max]));
   if(valid.length){
    const lo=valid.reduce((a,b)=>Math.min(a,b)),hi=valid.reduce((a,b)=>Math.max(a,b)),span=Math.max(1e-12,hi-lo);
    const y=v=>hi===lo?14:25-(v-lo)/span*22;
    columns.forEach((bins,i)=>{if(!bins.length)return;const c=prepared[i].color||color(prepared[i].key||config.key,prepared[i].slot||1,dark);
     const path=bins.map(b=>"M"+(b.x+.5)+" "+y(b.min).toFixed(2)+"L"+(b.x+.5)+" "+y(b.max).toFixed(2)).join(" ");
     preview.appendChild(makeSvg("path",{d:path,fill:"none",stroke:c,"stroke-width":1.5,"stroke-linecap":"round","data-preview-series":String(i)}));});
   }
   previewCursor=makeSvg("line",{y1:0,y2:28,stroke:"currentColor","stroke-width":1,"stroke-dasharray":"2 2"});
   preview.appendChild(previewCursor);paintPreviewCursor();
  }
  function paintPreviewCursor(){
   if(!previewCursor)return;const x=micros(selected)-origin;previewCursor.setAttribute("visibility",Number.isFinite(x)&&x>=0&&x<=max?"visible":"hidden");
   if(Number.isFinite(x)){previewCursor.setAttribute("x1",String(x/max*480));previewCursor.setAttribute("x2",String(x/max*480));}
  }
  function applyLinkedZoom(next){if(!config.zoom)return;zoom={...next};if(chart)chart.dispatchAction({type:"dataZoom",...zoom},{silent:true});}
  function redraw(){
   if(!chart||disposed)return;
   const dark=root.document.body.dataset.theme==="dark",style=getComputedStyle(host),ink=dark?"#e8f2fd":"#1b304c",muted=dark?"#b6c9de":"#617891",grid=dark?"#35516a":"#dce6f2",bg=dark?"#14293e":"#fff";
   const overviewAxis=config.overviewPresentation===true,axisInk=overviewAxis?ink:muted,axisGrid=overviewAxis?(dark?"#52697f":"#a9bbcd"):grid,axisSize=overviewAxis?(canvas.clientWidth<520?12:13):12;
   const series=[];
   prepared.forEach((l,i)=>{
    const c=l.color||color(l.key||config.key,l.slot||1,dark),p=preparedData[i];
    series.push({id:"line-"+i,name:l.label||config.unit||"Показник",type:"line",data:p.data,connectNulls:false,showSymbol:false,smooth:false,animation:false,lineStyle:{color:c,width:2.4,type:l.dashed||l.forecast?"dashed":"solid"},itemStyle:{color:c},emphasis:{disabled:true},...(config.area?{areaStyle:{color:new root.echarts.graphic.LinearGradient(0,0,0,1,[{offset:0,color:c+"30"},{offset:1,color:c+"04"}])}}:{})});
    // The isolated-point overlay must be governed by the same legend item.
    if(p.single.length)series.push({id:"single-"+i,name:l.label||config.unit||"Показник",type:"scatter",data:p.single,symbolSize:5,itemStyle:{color:c},silent:true,tooltip:{show:false}});
   });
   if(conditional.length)series.push({id:"conditional-v1066",name:conditionalName,type:"scatter",data:conditional,
    symbol:"diamond",symbolSize:10,z:12,itemStyle:{color:"#eab308",borderColor:dark?"#fef3c7":"#92400e",borderWidth:1.5},
    tooltip:{trigger:"item",formatter:p=>{const d=p.data;return conditionalName+" · не підтверджено\n"+timeText(d.stamp)+"\n"+d.label+": "+d.value[1]+" "+config.unit+"\nКадр "+d.frame_id;}}});
   const x=micros(selected)-origin;
   series.push({id:"shared-cursor",type:"line",data:[],silent:true,tooltip:{show:false},markLine:{silent:true,symbol:"none",label:{show:false},lineStyle:{color:dark?"#dce9ff":"#35516a",width:1.5,type:"dashed"},data:Number.isFinite(x)&&x>=0&&x<=max?[{xAxis:x}]:[]}});
   series.push({id:"shared-hover",type:"line",data:[],silent:true,tooltip:{show:false},markLine:{silent:true,symbol:"none",label:{show:false},lineStyle:{color:muted,width:1,type:"dotted"},data:[]}});
   if(config.guides?.length)series.push({id:"guides",type:"line",data:[],silent:true,markLine:{symbol:"none",label:{show:false},lineStyle:{color:"#b57219",type:"dashed"},data:config.guides.map(y=>({yAxis:y}))}});
   const areas=(config.band||[]).filter(b=>Number.isFinite(Number(b.low))&&Number.isFinite(Number(b.high))).map(b=>[{coord:[micros(b.start)-origin,Number(b.low)]},{coord:[micros(b.end)-origin,Number(b.high)]}]);
   if(config.highlight)areas.push([{xAxis:config.highlight[0]*1000-origin},{xAxis:config.highlight[1]*1000-origin}]);
   if(areas.length)series.push({id:"bands",type:"line",data:[],silent:true,markArea:{silent:true,itemStyle:{color:"#8794a340"},data:areas}});
   const tooltip=params=>{
    const idx=pointerIndex(Number(params?.[0]?.axisValue));if(idx<0)return (config.intervalSelection||config.calendarIntervals)?"Немає інтервалу":"";
    const stamp=stamps[idx][0];
    const nearby=prepared.length>1&&!config.intervalSelection&&!config.calendarIntervals&&prepared.some(l=>!l.forecast&&rawCursorPoint(l.cursorIndex.byStamp.get(stamp)));
    return [...(config.hideTooltipTimestamps?[]:[timeText(stamp,config.hideSubseconds)]),...prepared.filter((l,i)=>legendSelection[names[i]]!==false).map(l=>{
     const r=cursorReading(l.cursorIndex,stamp,nearby&&!l.forecast),p=r?.point,v=validNumber(p?.value_decimal);
     const kind=!config.hideTooltipTimestamps&&["mppt_interval_sample","gen_interval_sample","gen_interval_sum"].includes(p?.source_kind)&&p.sample_at_utc?" · вимір "+timeText(p.sample_at_utc,config.hideSubseconds):"";
     const context=!config.hideTooltipTimestamps&&r?.offsetUs?" · сусідній вимір "+timeText(canonical(p.observed_at_utc),config.hideSubseconds)+" · Δt "+(r.offsetUs>0?"+":"")+(r.offsetUs/1000000).toFixed(config.hideSubseconds?3:6)+" с":"";
     return (l.label||"Показник")+": "+(v===null?"—":new Intl.NumberFormat("uk-UA",{maximumFractionDigits:config.unit==="%"?1:Math.min(8,Math.max(3,v!==0?Math.ceil(-Math.log10(Math.abs(v)))+1:0)),useGrouping:false}).format(v)+" "+config.unit+kind+context);
    })].join("\n");
   };
   const ticks=[1,5,10,15,30,60,120,180,360,720,1440,2880,4320,10080].map(m=>m*60000000);
   const interval=ticks.find(t=>t>=max/(canvas.clientWidth<500?3:7))||ticks.at(-1);
   chart.setOption({animation:false,backgroundColor:"transparent",textStyle:{fontFamily:"system-ui,sans-serif",color:ink},legend:prepared.length>1||conditional.length?{top:0,left:8,right:8,type:"scroll",data:[...names,...(conditional.length?[conditionalName]:[])],textStyle:{color:ink,fontSize:overviewAxis?axisSize:11},itemWidth:14,itemHeight:8,selectedMode:true,selected:legendSelection}:undefined,grid:{left:51,right:14,top:prepared.length>1||conditional.length?(overviewAxis?58:48):20,bottom:config.zoom?54:30},xAxis:{type:"value",min:0,max,interval,axisLabel:{color:axisInk,...(overviewAxis?{fontSize:axisSize}:{}),hideOverlap:true,formatter:v=>formatAxisTime((origin+v)/1000,origin/1000,(origin+max)/1000)},axisLine:{lineStyle:{color:axisGrid}},splitLine:{lineStyle:{color:axisGrid,opacity:.5}}},yAxis:{type:"value",scale:!config.zero,...(config.bounds?{min:config.bounds[0],max:config.bounds[1]}:{}),name:config.unit||"",nameGap:10,nameTextStyle:{color:axisInk,...(overviewAxis?{fontSize:axisSize}:{})},axisLabel:{color:axisInk,...(overviewAxis?{fontSize:axisSize}:{}),formatter:v=>new Intl.NumberFormat("uk-UA",{maximumSignificantDigits:5,useGrouping:false}).format(v)},splitLine:{lineStyle:{color:axisGrid,type:"dashed"}}},tooltip:{trigger:"axis",renderMode:"richText",confine:true,formatter:tooltip,backgroundColor:bg,textStyle:{color:ink},axisPointer:{type:"line"}},...(config.zoom?{dataZoom:[{type:"inside",filterMode:"none",zoomOnMouseWheel:"ctrl",...zoom},{type:"slider",filterMode:"none",bottom:8,height:18,showDetail:false,showDataShadow:false,...zoom}]}:{}),series},{notMerge:true});
   drawPreview(dark);host.dataset.engine="echarts";hoverStamp=null;paintedCursor=selected;
  }
  function mount(){
   chart=root.echarts.init(canvas,null,{renderer:"canvas",devicePixelRatio:Math.min(2,root.devicePixelRatio||1)});e.chart=chart;
   const updateLegend=event=>{if(event.selected){legendSelection=event.selected;saveLegend(prefKey,names,legendSelection);}};
   for(const type of ["legendselectchanged","legendselected","legendunselected"])chart.on(type,updateLegend);
   chart.on("datazoom",()=>{const z=chart.getOption().dataZoom?.[0];if(z){zoom={start:z.start,end:z.end};if(e.sync)syncZoom(e,zoom);config.onZoomChange?.((origin+max*zoom.start/100)/1000,(origin+max*zoom.end/100)/1000);}});
   chart.getZr().on("click",ev=>{if(!chart.containPixel({gridIndex:0},[ev.offsetX,ev.offsetY]))return;const p=chart.convertFromPixel({gridIndex:0},[ev.offsetX,ev.offsetY]);const idx=pointerIndex(p[0]);if(idx>=0)pick(idx);else if(config.intervalSelection||config.calendarIntervals){show(null);if(e.sync)select(null,e);config.onSelect?.(null,NaN);}});
   chart.getZr().on("mousemove",ev=>{if(!e.sync)return;if(!chart.containPixel({gridIndex:0},[ev.offsetX,ev.offsetY])){hover(null,e);return;}const p=chart.convertFromPixel({gridIndex:0},[ev.offsetX,ev.offsetY]);const idx=pointerIndex(p[0]);if(idx>=0)hover(stamps[idx][0],e);else if(config.intervalSelection||config.calendarIntervals)hover(null,e);});
   chart.getZr().on("globalout",()=>{if(e.sync)hover(null,e);});
   redraw();show(selected);
  }
  function dispose(){if(disposed)return;disposed=true;cancelHover(e);resizer?.unobserve(canvas);if(chart)chart.dispose();chart=null;e.chart=null;delete canvas.__rakursProductEntry;entries.delete(e);}
  function fallback(){dispose();const legacy=config.fallback?.();if(legacy&&host.isConnected)host.replaceWith(legacy);else{canvas.textContent="Графік тимчасово недоступний";host.dataset.engine="error";}}
  host.showStamp=(ms,active,exact)=>show(exact||(Number.isFinite(ms)?new Date(ms).toISOString():null));
  host.addEventListener("keydown",ev=>{
   if(ev.target!==host||!["Home","End","ArrowLeft","ArrowRight"].includes(ev.key))return;
   ev.preventDefault();if(config.onNavigate){config.onNavigate(ev.key);return;}const index=nearest(coords,micros(selected)-origin);
   pick(ev.key==="Home"?0:ev.key==="End"?coords.length-1:Math.max(0,Math.min(coords.length-1,index+(ev.key==="ArrowLeft"?-1:1))));
  });
  host.resetZoom=()=>{zoom=null;chart?.dispatchAction({type:"dataZoom",start:0,end:100});if(e.sync)syncZoom(e,{start:0,end:100});config.onZoomChange?.(origin/1000,end/1000);};
  host.chartInstance=()=>chart;
  const zoomBy=factor=>{
   if(!chart)return;
   const z=chart.getOption().dataZoom?.[0];
   if(!z)return;
   // Preserve the centre of the visible window, with a one-minute floor
   // (or the whole period if the requested domain is shorter).
   const next=zoomWindow(z.start,z.end,factor,60000000/max*100);
   chart.dispatchAction({type:"dataZoom",...next});
  };
  const resetLegend=prefKey?()=>{legendSelection={};saveLegend(prefKey,names,legendSelection);for(const name of names)chart?.dispatchAction({type:"legendSelect",name});}:null;
  const exportInfo=exportContext(prepared,config.unit,origin,end,root.location?.hash||"");
  if(conditional.length){exportInfo.series.push(conditionalName+" · не підтверджено");exportInfo.title+=" · умовні точки";}
  host.appendChild(chartActions(host,()=>chart,exportInfo.filename,config.zoom?host.resetZoom:null,config.zoom&&config.zoomButtons!==false?zoomBy:null,()=>seriesCSV(prepared,config.unit),resetLegend,exportInfo));
  show(selected);watch();entries.add(e);canvas.__rakursProductEntry=e;resizer.observe(canvas);schedule();
  return host;
 }
 return Object.freeze({canonical,micros,formatAxisTime,points,conditionalScatter,intervalSample,cursorIndex,cursorReading,cursorInRange,archivePointAt,chartDomain,zoomWindow,linkedZoom,csvCell,seriesCSV,energyCSV,downloadCSV,exportContext,previewColumns,legendPreferences,legendKey,color,available,create,bars,chartActions,energyMetrics,energyReading,energySummary,energyColor,energyProfile,balanceFlowModel,balanceComparison,balanceDiagram,disposeAll,select,setRange,getCursor:()=>cursor,getRange:()=>range,diagnostics:()=>({instances:[...entries].filter(e=>e.chart).length,pending:[...entries].filter(e=>!e.chart).length,hoverPending:!!pendingHover,hoverFrame:!!hoverFrame})});
});

