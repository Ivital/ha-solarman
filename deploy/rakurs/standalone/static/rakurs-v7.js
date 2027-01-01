"use strict";
/* Rakurs V7: data-driven SVG dispatch, read-only archive & engineering mode.
   No telemetry is fabricated; V7 is the canonical overview. */
(function(root){
 const M=root.RakursV7Model,NS="http://www.w3.org/2000/svg";
 let stored=null;
 try{stored=JSON.parse(root.localStorage.getItem("rakurs.overview.preferences")||"null");}catch(_error){}
 const prefs=M.overviewPreferences(stored),defaultKpis=M.OVERVIEW_KPIS,defaultViews=M.OVERVIEW_SERIES;
 let mode="overview",hours=prefs.hours,chosenTime=null,motionEnabled=prefs.motion,sceneMode=prefs.scene,flowPhase=0,overlaySoc=prefs.overlaySoc,chartFirst=prefs.chartFirst;
 let kpiOrder=prefs.kpiOrder,hiddenKpis=new Set(prefs.hiddenKpis),chartDensity=prefs.chartDensity,playbackSpeed=prefs.playbackSpeed,mobileKpis=prefs.mobileKpis;
 const views=new Set(prefs.series);
 let balanceReviewSettings=M.uiBalanceSettings(null);
 // Battery passport for the autonomy estimate: loaded once per page.
 const batteryPassport={request:null,value:undefined};
 // Expected residual (own supply of both inverters): median of night hours
 // without PV over the last days. Loaded once per page, refreshed hourly.
 const residualBaseline={request:null,value:undefined,at:0};
 try{balanceReviewSettings=M.uiBalanceSettings(JSON.parse(root.localStorage.getItem("rakurs.overview.balance-review.v1")||"null"));}catch(_error){}
 function saveBalanceSettings(){try{root.localStorage.setItem("rakurs.overview.balance-review.v1",JSON.stringify(balanceReviewSettings));}catch(_error){}}
 function savePreferences(){try{root.localStorage.setItem("rakurs.overview.preferences",JSON.stringify({hours,motion:motionEnabled,scene:sceneMode,overlaySoc,chartFirst,seriesVersion:4,series:[...views],kpiOrder,hiddenKpis:[...hiddenKpis],chartDensity,playbackSpeed,mobileKpis}));}catch(_error){}}
 // Persist a one-time migration before a profile/legend selection is made.
 if(stored&&stored.seriesVersion!==4)savePreferences();
 const handlers=new WeakMap(),activeScopes=new Set();
 // Reuse document-lifetime media queries. Creating a new native MediaQueryList
 // for every render is unnecessary and can extend detached view lifetimes.
 const mobileLayout=typeof root.matchMedia==="function"?root.matchMedia("(max-width: 600px)"):null;
 const reducedMotion=typeof root.matchMedia==="function"?root.matchMedia("(prefers-reduced-motion: reduce)"):{matches:false};
 // The archive loader and exact-frame loader both normalize before passing
 // these immutable-by-convention arrays to the view. Build once per array.
 // Cursor readout: original measurement time, bounded earlier value only.
 function priorPoint(points,stamp){
   if(root.RakursChart?.priorPoint)return root.RakursChart.priorPoint(points,stamp);
   if(!Array.isArray(points)||!stamp)return null;
   const t=Date.parse(stamp);if(!Number.isFinite(t))return null;
   let lo=0,hi=points.length;
   while(lo<hi){const mid=(lo+hi)>>>1;if(points[mid].timestamp<=stamp)lo=mid+1;else hi=mid;}
   const p=points[lo-1];return p&&t-Date.parse(p.timestamp)>=0&&t-Date.parse(p.timestamp)<=90000?p:null;
 }
 function cursorValue(p,line,stamp){
   if(!p||!Number.isFinite(p.number))return "—";
   const unit=p.unit||(line.id==="soc"?"%":"кВт");
   if(line.paired||line.common)return M.uiMetric(p.number,unit);
   const lag=Math.max(0,Math.round((Date.parse(stamp)-Date.parse(p.timestamp))/1000));
   return M.uiMetric(p.number,unit)+(root.RakursChart?.lagLabel?root.RakursChart.lagLabel(p,stamp):(p.timestamp!==stamp?" · −"+lag+" с":""));
 }
 const exactPointIndexes=new WeakMap();
 function exactPoint(points,stamp){
  if(!points?.length)return null;
  let index=exactPointIndexes.get(points);
  if(!index){index=new Map();for(const p of points)if(!index.has(p.timestamp))index.set(p.timestamp,p);exactPointIndexes.set(points,index);}
  return index.get(stamp)||null;
 }
 function disposeScope(scope){
  if(!scope||scope.cancelled)return;
  scope.cancelled=true;
  if(scope.balanceTimer!=null){root.clearTimeout(scope.balanceTimer);scope.balanceTimer=null;}
  if(scope.ageTimer!=null){root.clearInterval(scope.ageTimer);scope.ageTimer=null;}
  if(scope.flowFrame)root.cancelAnimationFrame(scope.flowFrame);
  scope.flowFrame=0;
  scope.disposeMotion?.();
  if(scope.onDispose)scope.onDispose();
  if(scope.balanceDispose)scope.balanceDispose();
  if(scope.dialogClose)scope.dialogClose();
  if(handlers.get(scope.host)===scope)handlers.delete(scope.host);
  activeScopes.delete(scope);
  // Sever route-owned callbacks after cleanup, including the closure graph
  // reached by a native observer or an archive request finishing later.
  scope.disposeMotion=null;scope.onDispose=null;scope.balanceDispose=null;scope.dialogClose=null;
  scope.pausePlayback=null;scope.canAutoRefresh=null;scope.engineeringNode=null;scope.selectProfile=null;scope.highlightInterval=null;scope.energyInterval=null;
  scope.updateLive=null;scope.refreshHistory=null;scope.config=null;scope.host=null;
 }
 const classes={pv1:"pv",pv2:"pv",inv1:"bus",inv2:"bus",bus:"bus",load:"load",battery:"battery",grid:"grid"};
 const labels={pv1:"PV · Deye №1",pv2:"PV · Deye №2",bus:"Спільні енергетичні вузли",inv1:"Deye №1",inv2:"Deye №2",
  load:"Офіс",battery:"Акумулятор",grid:"Мережа",generator:"Генератор"};
 const metrics=["pv_power","load_power","battery_power","grid_power","battery_soc"];
 function h(name,cls,value){
  const e=document.createElement(name);if(cls)e.className=cls;
  if(value!==undefined)e.textContent=String(value);return e;
 }
 function s(name,attrs,value){
  const e=document.createElementNS(NS,name);
  for(const [k,v] of Object.entries(attrs||{}))e.setAttribute(k,String(v));
  if(value!==undefined)e.textContent=String(value);return e;
 }
 function put(parent,...children){for(const child of children)parent.appendChild(child);return parent;}
 function metric(value,cls=""){
  const strong=h("strong",cls),match=String(value).match(/^(.*?)( (?:кВт(?:·год)?|%))(.*)$/);
  if(!match){strong.textContent=String(value);return strong;}
  strong.append(document.createTextNode(match[1]),h("span","rv7-value-unit",match[2]));
  if(match[3])strong.appendChild(h("span","rv7-value-unit",match[3]));
  return strong;
 }
 function exchangeState(snap,key){return M.uiExchangeState(M.overviewReading(snap,key),M.overviewFlow(snap,key),key);}
 function operationalFlow(snap,key){
  const flow=M.overviewFlow(snap,key),reading=M.overviewReading(snap,key);
  if(!reading?.valid)return "Немає даних";
  const label=flow.label.split(" · ")[0];
  if(label==="Звіт")return "Напрямок невідомий";
  if(label==="Різні звіти")return "Розбіжність даних";
  if(label==="Нульова потужність"||label==="Очікування")return "Потік відсутній";
  return label;
 }
 function operationalStatus(snap){
  const e=M.telemetryState(snap);
  return e.pair==="live_pair"?"Актуальні дані":e.pair==="archive_pair"?"Архів":snap.data_state==="live"?"Дані неповні":snap.data_state==="archive"?"Архів":"Немає даних";
 }
 function paintStatus(node,snap){const label=operationalStatus(snap);node.textContent=label;node.title=M.telemetryState(snap).data;node.dataset.quality=label==="Дані неповні"?"partial":label==="Немає даних"?"missing":label==="Архів"?"archive":"complete";}
 function pairedEstimate(r){return ["paired_archive_estimate","paired_live_estimate"].includes(r?.scope);}
 function overviewFmt(snap,r){return M.uiReading(r);}
 function source(snap,id){
  if(id==="pv1")return snap.sources[0].reading;
  if(id==="pv2")return snap.sources[1].reading;
  if(id==="inv1"||id==="inv2"){
   const slot=Number(id.slice(-1))-1,device=snap.sources[slot]?.device;
   const report=M.read(device?.values,"output_power",device);
   return M.inverterFlows(snap)[slot]||(!device?.telemetry_error&&report.valid&&report.register_verified&&report.reported_quality==="good"?report:null);
  }
  if(id==="load")return M.overviewReading(snap,"load_power");
  if(id==="grid")return M.overviewReading(snap,"grid_power");
  if(id==="battery")return snap.reports.battery_soc.reading;
  if(id==="generator")return generatorNodeReading(snap);
  return null;
 }
 function geometry(mobile,style="standard"){
  if(mobile&&style==="holo")return {w:380,h:448,scale:.77,hub:[190,275],
   nodes:{pv1:[68,52],pv2:[312,52],inv1:[110,182],inv2:[270,182],battery:[64,350],load:[190,350],grid:[316,350]},
   paths:[["pv1","M33 52H24Q15 52 15 63V168Q15 182 29 182H85"],["pv2","M347 52H356Q365 52 365 63V168Q365 182 351 182H295"],
    ["inv1","M139 182C165 182 169 239 174 275"],["inv2","M241 182C215 182 211 239 206 275"],
    ["battery","M175 290C152 312 85 301 64 319"],["load","M190 291V320"],["grid","M205 290C228 312 295 301 316 319"]]};
  if(mobile)return {w:380,h:448,scale:.77,hub:[190,276],
   nodes:{pv1:[100,52],pv2:[280,52],inv1:[100,184],inv2:[280,184],battery:[190,350],load:[64,350],grid:[316,350]},
   paths:[["pv1","M60 52H41Q31 52 31 62V174Q31 184 41 184H73"],["pv2","M320 52H339Q349 52 349 62V174Q349 184 339 184H307"],
    ["inv1","M130 184H153Q162 184 162 195V260Q162 276 174 276"],["inv2","M250 184H227Q218 184 218 195V260Q218 276 206 276"],
    ["load","M174 276H80Q64 276 64 292V319"],["battery","M190 292V320"],["grid","M206 276H300Q316 276 316 292V319"]]};
  if(style==="holo")return {w:1120,h:410,scale:1,hub:[560,170],
   nodes:{pv1:[110,73],pv2:[1010,73],inv1:[330,73],inv2:[790,73],battery:[260,287],load:[560,287],grid:[860,287]},
   paths:[["pv1","M156 73H297"],["pv2","M964 73H829"],["inv1","M369 73C458 73 457 170 523 170"],["inv2","M757 73C662 73 663 170 597 170"],["battery","M530 192C450 230 310 206 260 250"],["load","M560 207V249"],["grid","M590 192C670 230 810 206 860 250"]]};
  return {w:1120,h:370,scale:1,hub:[576,170],
   nodes:{pv1:[112,76],pv2:[112,244],inv1:[340,76],inv2:[340,244],battery:[824,57],load:[1010,170],grid:[824,251]},
   paths:[["pv1","M158 76H307"],["pv2","M158 244H307"],["inv1","M379 76H466Q486 76 486 96V150Q486 170 506 170H556"],["inv2","M379 244H466Q486 244 486 224V190Q486 170 506 170H556"],["battery","M588 156H650Q670 156 670 136V77Q670 57 690 57H790"],["load","M596 170H974"],["grid","M588 184H650Q670 184 670 204V231Q670 251 690 251H790"]]};
 }
 // Equipment artwork adapted from the approved Energy Monitor mockup.
 // Only static geometry and finite/clamped SOC are interpolated.
 function equipment(group,id,holo,soc,uid){
  const art=s("g",{class:"rv7-equipment rv7-monitor-art","aria-hidden":"true"});
  const fill=holo?"url(#"+uid+"-glass)":"url(#"+uid+"-metal)",stroke=holo?"#6ce6ff":"#9eb0c3",line=holo?"#58d7f5":"#536c85";
  const shape=(tag,attrs)=>art.appendChild(s(tag,attrs));
  const p=(d,f="none",st=stroke,sw=1)=>shape("path",{d,fill:f,stroke:st,"stroke-width":sw,"stroke-linejoin":"round"});
  const r=(x,y,width,height,rx,f,st="none")=>shape("rect",{x,y,width,height,rx,fill:f,stroke:st});
  if(id.startsWith("pv")){
   p("M-30 13v18m60-18v18M-39 31h18m42 0h18","none",line,3);
   p("M-39-29H39L49 20H-49Z",fill);
   p("M-35-25H35L44 16H-44Z",holo?"#0c243b":"url(#"+uid+"-solar)");
   for(let i=0;i<7;i++)p("M"+(-35+i*10)+" -25L"+(-44+i*12.57)+" 16","none",holo?"#50cbe5":"#789ac1",.6);
   for(const y of [-15,-5,5])p("M"+(-35-(y+25)*.22)+" "+y+"H"+(35+(y+25)*.22),"none",line,.7);
   p("M-30-23H10L-5 14H-42Z","#ffffff14","none");
   p("M-39-29H39L49 20H-49Z","none",holo?"#a4f6ff":"#dbe8f2",1.3);
   p("M-1-25L-1 16","none",holo?"#8ce4f6":"#aec4d9",1.3);
   for(const [x,y] of [[-35,-23],[35,-23],[-43,14],[43,14]])shape("circle",{cx:x,cy:y,r:.9,fill:stroke});
   p("M-29 25H29","none",line,1);
   for(let col=0;col<7;col++)for(let row=0;row<4;row++){const y=-23+row*10,x=-33+col*10-(row*1.9);p("M"+x+" "+y+"h6","none",holo?"#6fe5ff55":"#dcefff48",.45);}
   p("M-38-28H38","none","#ffffff80",1.1);p("M-45 17H44","none","#d2e7ff66",.9);
  }else if(id.startsWith("inv")){
   p("M28-39l11 6v64l-11 8z",holo?"#103747":"url(#"+uid+"-side)");
   r(-33,-39,62,77,8,fill,stroke);p("M-29-6h54","none",stroke);
   r(-24,-28,45,23,4,"#162e3c",line);r(-20,-24,37,12,2,"#163b46");
   p("M-17-18h6l3-4 4 7 5-5h12","none","#72e0b5",1.2);
   art.appendChild(s("text",{x:-2,y:10,"font-size":10,"font-weight":800,"text-anchor":"middle",fill:holo?"#86e7ff":"#2e6390"},"Deye"));
   p("M-28-34Q-31-34-31-28V30","none",holo?"#a6faff":"#fff",1.5);
   p("M-24-4H22","none",holo?"#46cbdc":"#a7b6c5",.9);
   for(const x of [-17,-8,1,10,19])shape("circle",{cx:x,cy:1,r:1.1,fill:holo?"#8dd8e6":"#879ca9"});
   for(const y of [17,21,25,29])p("M-22 "+y+"H18","none",line,.7);
   for(const [x,y] of [[-27,-32],[23,-32],[-27,32],[23,32]])shape("circle",{cx:x,cy:y,r:1.15,fill:line});
   for(const x of [-22,-11,0,11,22]){r(x-3,38,6,5,1,line);p("M"+(x-2)+" 40h4","none",holo?"#8ce4f6":"#e1edf4",.55);}
   p("M-25-26H19","none","#ffffff55",.9);
   r(-23,-23,36,1.5,.6,"#8bdbc755");for(const x of [-21,-15,-9])r(x,-8,3,1,.4,"#7aa6a9");p("M28-35V32","none",holo?"#6ce6ff":"#dbe5ef",.7);
   r(-11,12,20,2,1,holo?"#6ce6ff55":"#bac9d6");p("M35-24V24M33-18h3M33-10h3M33-2h3M33 6h3M33 14h3","none",line,.65);
  }else if(id==="battery"){
   p("M31-32l10 6v51l-10 8z",holo?"#164437":"url(#"+uid+"-side)");
   r(-35,-33,67,66,7,fill,stroke);r(-27,-24,52,46,4,"#243e45");r(-23,-20,44,38,2,"#385b5f");
   if(Number.isFinite(soc)&&soc>=0&&soc<=100)r(-23,18-38*soc/100,44,38*soc/100,2,"var(--rv7-equipment-state,var(--v7-battery))");
   for(const y of [-11,0,11])p("M-23 "+y+"H21","none","#152e37",.8);
   if(!Number.isFinite(soc))p("M2-15L-8 0H0L-4 13 10-4H2Z","#d3fff1","none");r(-12,-38,24,6,2,stroke);
   p("M-30-28V25","none",holo?"#a6faff":"#fff",1.3);
   for(const y of [-18,-6,6,18])shape("circle",{cx:33,cy:y,r:.9,fill:line});
   r(-7,24,14,3,1,line);
   p("M-21-18H19","none","#ffffff55",.7);
   p("M-34-25H-30M-34-20H-30M-34 20H-30M-34 25H-30","none",line,.8);r(9,24,13,3,1,"#738a95");p("M-28 29H25","none",holo?"#76dcca55":"#7e92a4",.9);
  }else if(id==="load"){
   // Office building, not a domestic house. Same footprint and connection.
   r(-39,-28,78,58,3,holo?"#103447":"#b7c9d8",stroke);
   p("M-43-28H43V-35H-43Z",holo?"#1a566c":"#577895");
   p("M-42 30H42","none",line,2);
   for(const y of [-20,-3])for(const x of [-30,-10,10,30])
    r(x-6,y,12,11,1,holo?"#2a93bd":"#456d92",stroke);
   r(-8,13,16,17,1,line,stroke);p("M0 14V30","none",stroke,.8);
   p("M-36 10H36M-36-23H36","none",line,.8);
   p("M-35-30H35","none",holo?"#9bf2ff":"#dbe9f1",1.2);
  }else if(id==="generator"){
   r(-44,-27,88,55,7,fill,stroke);r(-38,-21,53,38,4,holo?"#12394b":"#50677e",stroke);
   for(const y of [-15,-9,-3,3,9])p("M-33 "+y+"H10","none",holo?"#8ae5f7":"#bccbd8",1.2);
   r(21,-18,17,16,3,"#173448",line);p("M24-10h3l2-3 3 6 3-3","none","#71d5ac",1.2);
   r(22,4,15,9,2,line);p("M-40 30H40M-34 29v5M34 29v5M-31-27v-8h11","none",line,2);
   for(const x of [-28,28])shape("circle",{cx:x,cy:32,r:5,fill:line});
  }else{
   p("M0-39L-25 34M0-39L25 34M-8-16H8M-15 4H15M-22 25H22M-8-16L15 4M8-16L-15 4M-15 4L22 25M15 4L-22 25M-30-24H30M-39-3H39M-30-24v7M30-24v7M-39-3v7M39-3v7M-30 34H30","none","var(--rv7-equipment-state,var(--v7-muted))",2);
  }
  group.appendChild(art);
 }
 function modal(parent,snap,id,trigger,scope){
  scope?.pausePlayback?.();
  if(scope?.dialogClose)scope.dialogClose();
  // Mount outside the animated content tree: transformed ancestors change the containing block of fixed descendants.
  const portal=h("div","rv7 rv7-dialog-root");
  const scrollPosition={left:root.scrollX,top:root.scrollY};
  const restoreScroll=()=>{if(root.scrollX!==scrollPosition.left||root.scrollY!==scrollPosition.top)root.scrollTo({...scrollPosition,behavior:"instant"});};
  const background=document.querySelector(".layout");
  const wasInert=background?.inert||false;
  if(background)background.inert=true;
  document.documentElement.classList.add("rv7-dialog-open");
  const backdrop=h("div","rv7-panel-backdrop"),sheet=h("section","rv7-panel");
  sheet.setAttribute("role","dialog");sheet.setAttribute("aria-modal","true");
  sheet.setAttribute("aria-label","Деталі вузла");
  const title=h("div","rv7-panel-header"),close=h("button","rv7-panel-close","×");
  close.type="button";close.setAttribute("aria-label","Закрити деталі");
  put(title,h("h2","",labels[id]),close);sheet.appendChild(title);
  const reading=source(snap,id);
  sheet.appendChild(h("div","rv7-panel-big",id==="generator"?generatorSummary(snap):id==="bus"?"Логічна енергетична шина":id.startsWith("inv")?labels[id]:overviewFmt(snap,reading)));
  if(id==="generator"){
   sheet.appendChild(h("p","rv7-panel-meta","Generator Input — потужність на схемі з того самого пакета MASTER, що в балансі. Незалежні звіти обох Deye наведено окремо. Енергія та напрацювання — сума лічильників за правилом оператора; не незалежно перевірений моторесурс."));
   const combined=h("div","rv7-panel-item");combined.appendChild(h("strong","","Генератор · підсумок"));
   for(const [key,label,units] of GEN_FIELDS){const r=generatorTotal(snap,key,units);combined.appendChild(h("div","",label+": "+M.uiReading(r)));}
   sheet.appendChild(combined);
   phaseDetails(sheet,snap,"generator");
   sheet.appendChild(h("p","rv7-panel-meta","Робота двигуна: не підтверджено. Біт стану та напруга входу не є доказом обертання двигуна."));
   for(const slot of [1,2]){
    const row=h("div","rv7-panel-item");row.dataset.generatorDetail=String(slot);row.appendChild(h("strong","","Deye №"+slot));
    for(const [key,label,units] of GEN_FIELDS){const r=generatorReading(snap,slot,key,units);row.appendChild(h("div","",label+": "+M.uiReading(r)+(r.valid?" · "+M.uiTime(r.observed_at_utc):"")));}
    sheet.appendChild(row);
   }
  }else if(id!=="bus"&&!id.startsWith("inv")){
   const data=[
    ...(id==="battery"?[["Потужність АКБ (+ розряд / − заряд)",overviewFmt(snap,M.overviewReading(snap,"battery_power"))],["Напрямок",M.overviewFlow(snap,"battery_power").label]]:id==="grid"?[["Напрямок",M.overviewFlow(snap,"grid_power").label]]:[]),
    ["Джерело",pairedEstimate(reading)?"Deye №1 + Deye №2":reading?.slot_no?"Deye №"+reading.slot_no:"—"],
    [pairedEstimate(reading)?"Координата пакета":"Дата запису",M.uiTime(reading?.coordinate_at_utc||reading?.observed_at_utc)],
    ["Якість",{missing:"Немає даних",archive:"Архів",live:"Поточні дані",conflicting:"Розбіжність звітів",unverified:"Недостатньо відомостей"}[reading?.quality]||"Немає даних"],
    ["Область даних",pairedEstimate(reading)?"Розрахункова сума двох звітів":reading?.scope==="device_report"?"Звіт окремого Deye":"Не прив’язано до пристрою"],
    ["Адреса регістра",reading?.register_address??"Не визначено"],
    ["Підтвердження регістра",pairedEstimate(reading)?"Не окремий регістр":reading?.register_verified?"Так":"Немає"]
   ];
   const key=id==="battery"?"battery_power":id==="load"?"load_power":
    id==="grid"?"grid_power":null;
   for(const [name,value] of data){
    const el=h("div","rv7-panel-item");
    put(el,h("small","",name),h("strong","",value));sheet.appendChild(el);
   }
   if(id==="grid")phaseDetails(sheet,snap,"grid");
   if(id==="battery"){
    const box=h("div","rv7-panel-item");box.appendChild(h("strong","","BMS · Deye №1"));
    for(const [key,label,units] of [["bms_soc","SOC",["%"]],["bms_voltage","Напруга",["В","V"]],["bms_current","Струм",["А","A"]],["bms_temperature","Температура",["°C"]]]){
     const r=M.uiVerifiedReading(snap,1,key,units);box.appendChild(h("div","",label+": "+M.uiReading(r)+(r.valid?" · "+M.uiTime(r.observed_at_utc):"")));
    }sheet.appendChild(box);
   }
   if(key){
    for(const reportKey of (id==="battery"?["battery_soc","battery_power"]:[key])){
     const report=snap.reports[reportKey],group=h("div","rv7-panel-item");
     group.appendChild(h("small","",reportKey==="battery_soc"?"SOC двох Deye (не сума)":reportKey==="battery_power"?"Потужність АКБ за звітами двох Deye":"Покази двох Deye (не сума)"));
     for(const slot of [1,2]){
      const row=report.reports.find(r=>Number(r.slot_no)===slot);
      group.appendChild(h("div","","Deye №"+slot+": "+overviewFmt(snap,row)+" · "+M.uiTime(row?.observed_at_utc)));
     }
     const c=report.comparison;
     const delta=["aligned","paired"].includes(c?.status)?M.pretty(c.delta)+" "+(reportKey==="battery_soc"&&c.unit==="%"?"в. п.":c.unit)+(c.status==="paired"?" · парний пакет":""):c?.status==="unaligned"?"Різні часові мітки":c?.status==="unit_mismatch"?"Різні одиниці":"Недостатньо даних";
     group.appendChild(h("strong","","Різниця: "+delta));
     sheet.appendChild(group);
    }
   }
  }else if(id.startsWith("inv")){
   const slot=Number(id.slice(-1)),dev=snap.sources[slot-1].device;
   sheet.appendChild(h("p","rv7-panel-meta",dev?"Окремий звіт інвертора · "+M.uiTime(snap.sources[slot-1].reading.observed_at_utc):"Джерело телеметрії відсутнє"));
   for(const key of [...metrics,"output_power"]){const row=h("div","rv7-panel-item");put(row,h("small","",key==="output_power"?"Вихід AC (− споживання з мережі)":key),h("strong","",M.uiReading(M.read(dev?.values,key,dev))));sheet.appendChild(row);}
  }else sheet.appendChild(h("p","rv7-panel-meta",
   "Два PV окремо. АКБ, мережа й навантаження — фізично спільні. Неперевірені звіти не сумуються."));
  if(/^pv[12]$/.test(id)){
   const slot=Number(id.slice(-1));
   const comparison=M.uiMpptComparison(snap,slot,scope?.config?.pvTopology?.trackers);
   const check=h("div","rv7-panel-item");
   check.appendChild(h("strong","","Контроль суми підключених MPPT"));
   check.appendChild(h("div","",comparison?"Σ MPPT "+M.uiMetric(comparison.sum,"кВт")+" · PV "+M.uiMetric(comparison.total,"кВт")+" · Δ "+(comparison.residual>0?"+":"")+M.uiMetric(comparison.residual,"кВт")+" · "+M.uiTime(comparison.at):"Недостатньо підтверджених одночасних вимірювань"));
   sheet.appendChild(check);
   for(const n of [1,2]){
    const tr=scope?.config?.pvTopology?.trackers?.find(t=>t.slot===slot&&t.mppt===n);
    if(tr&&tr.strings===0)continue;
    const row=h("div","rv7-panel-item");row.dataset.mpptDetail=slot+"-"+n;
    put(row,h("strong","","MPPT "+n),h("small","",tr?(tr.strings?tr.strings+" × "+tr.panels_per_string+" · "+M.pretty(tr.kwp)+" кВтₚ":"Не підключено"):"Паспорт не доступний"));
    const readings=[["power","Потужність"],["voltage","Напруга"],["current","Струм"]].map(([field,label])=>[label,trackerReading(snap,slot,n,field)]);
    for(const [label,r] of readings)row.appendChild(h("div","",label+": "+M.uiReading(r)+(r.valid?" · "+M.uiTime(r.observed_at_utc):"")));
    if(readings.every(([,r])=>r.valid)&&new Set(readings.map(([,r])=>r.observed_at_utc)).size!==1)row.appendChild(h("small","","P/U/I виміряно в різний час; це не єдиний синхронний кадр."));
    sheet.appendChild(row);
   }
  }
  const link=h("a","rv7-link",/^pv[12]$/.test(id)?"Сонце · MPPT":"Інвертори");link.href=/^pv[12]$/.test(id)?"#/pv":"#/parallel";
  const actions=h("div","rv7-panel-actions");actions.appendChild(link);sheet.appendChild(actions);
  const dismiss=()=>{
   portal.remove();document.documentElement.classList.remove("rv7-dialog-open");
   if(background)background.inert=wasInert;
   document.removeEventListener("keydown",keyHandler);
   if(scope?.dialogClose===dismiss)scope.dialogClose=null;
   if(trigger?.isConnected&&trigger.focus)trigger.focus({preventScroll:true});
   // Removing inert/overflow locks can cause Chromium to re-anchor the page.
   if(!scope?.cancelled&&trigger?.isConnected)restoreScroll();
  };
  if(scope)scope.dialogClose=dismiss;
  function keyHandler(e){
   if(e.key==="Escape"){e.preventDefault();dismiss();}
   if(e.key==="Tab"){
    if(e.shiftKey&&document.activeElement===close){e.preventDefault();link.focus();}
    if(!e.shiftKey&&document.activeElement===link){e.preventDefault();close.focus();}
   }
  }
  backdrop.addEventListener("click",dismiss);close.addEventListener("click",dismiss);
  document.addEventListener("keydown",keyHandler);
  put(portal,backdrop,sheet);document.body.appendChild(portal);close.focus({preventScroll:true});
  restoreScroll();
  root.requestAnimationFrame(()=>{if(portal.isConnected)restoreScroll();});
 }
 let sceneSerial=0;
 function reportIssue(reports){
  if(reports.some(r=>r?.comparison?.status==="unit_mismatch"))return {code:"unit_mismatch",label:"Різні одиниці виміру"};
  if(reports.some(r=>r?.conflict))return {code:"conflict",label:"Розбіжність синхронних звітів"};
  if(reports.some(r=>r?.comparison?.status==="unaligned"))return {code:"unaligned",label:"Різні часові мітки"};
  if(reports.some(r=>r?.reading?.report_only))return {code:"report_only",label:"Звіт · не сума"};
  return null;
 }
 function trackerReading(snap,slot,mppt,field="power"){
  const d=snap.sources[slot-1]?.device,key="pv"+mppt+"_"+field,r=M.read(d?.values,key,d);
  const age=snap.now_utc_ms-Date.parse(r.observed_at_utc);
  const valid=!d?.telemetry_error&&r.valid&&r.reported_quality==="good"&&Number.isFinite(age)&&age>=-1000&&age<=120000&&r.register_verified&&r.physical_source&&r.number>=0&&({power:["кВт","kW"],voltage:["В","V"],current:["А","A"]}[field]||[]).includes(r.unit);
  return {...r,valid};
 }
 const GEN_FIELDS=[["generator_status","Біт стану генератора (не підтвердження роботи двигуна)",["біт"]],["generator_frequency","Частота",["Гц","Hz"]],["generator_power","Потужність генератора",["кВт","kW"]],...["1","2","3"].flatMap(n=>[["generator_l"+n+"_voltage","L"+n+" · напруга",["В","V"]],["generator_l"+n+"_power","L"+n+" · потужність",["кВт","kW"]]]),["generator_energy_today","Енергія за добу",["кВт·год","кВт⋅год","kWh"]],["generator_energy_total","Енергія загалом",["кВт·год","кВт⋅год","kWh"]],["generator_total_hours","Напрацювання",["год","h"]],["generator_day_hours","Напрацювання за добу",["год","h"]]];
 function generatorReading(snap,slot,key,units){
  const d=snap.sources[slot-1]?.device,r=M.read(d?.values,key,d),age=snap.now_utc_ms-Date.parse(r.observed_at_utc);
  return {...r,valid:!d?.telemetry_error&&r.valid&&r.physical_source&&r.register_verified&&r.reported_quality==="good"&&Number.isFinite(age)&&age>=-1000&&age<=120000&&units.includes(r.unit)&&(key!=="generator_status"||[0,1].includes(r.number))};
 }
 const GEN_COUNTERS=new Set(["generator_energy_today","generator_energy_total","generator_total_hours","generator_day_hours"]);
 function generatorNodeReading(snap){
  // The operational GEN node and energy balance use exactly the same
  // verified MASTER sample. Separate per-device reports remain in details.
  const balance=snap.archive_pair_requested?M.archiveTopologyBalance(snap.archive_pair):M.topologyBalance(snap);
  const valid=balance.state==="available"&&balance.generator_source==="master_only"&&Number.isFinite(balance.totals?.generator_power);
  return {key:"generator_power",unit:"кВт",number:valid?balance.totals.generator_power:null,valid,
    observed_at_utc:valid?balance.generator_at:null,slot_no:1,register_verified:valid,physical_source:valid,
    reported_quality:valid?"good":"missing",quality:valid?(snap.archive_pair_requested?"archive":"live"):"missing",report_only:true,sign_verified:false};
 }
 function generatorTotal(snap,key,units){
  if(key==="generator_power")return generatorNodeReading(snap);
  const a=generatorReading(snap,1,key,units);
  if(!GEN_COUNTERS.has(key))return a;
  const b=generatorReading(snap,2,key,units);
  const skew=Math.abs(Date.parse(a.observed_at_utc)-Date.parse(b.observed_at_utc));
  const day=t=>new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date(t));
  const valid=a.valid&&b.valid&&a.number>=0&&b.number>=0&&skew<=120000&&(!["generator_energy_today","generator_day_hours"].includes(key)||day(a.observed_at_utc)===day(b.observed_at_utc));
  return {...a,valid,number:valid?a.number+b.number:null,observed_at_utc:null};
 }
 function phaseLabel(state,prefix="grid"){return ({all_low:prefix==="generator"?"Генератор не працює (<100 В)":"Напруга відсутня (≤30 В)",partial_low:prefix==="generator"?"Низька напруга на частині фаз":"Втрата напруги на фазі",present:"Напруга на трьох фазах",outside_window:"Відхилення напруги",unknown:"Напруга: невідомо"})[state];}
 function phaseDetails(sheet,snap,prefix){
  const proof=M.uiPhaseState(snap,prefix),box=h("div","rv7-panel-item");
  box.appendChild(h("strong","",phaseLabel(proof.state,prefix)));
  box.appendChild(h("small","","Deye №1 · локальний фазний звіт"));
  proof.readings.forEach((r,i)=>box.appendChild(h("div","","L"+(i+1)+": "+M.uiReading(r)+(r.valid?" · "+M.uiTime(r.observed_at_utc):""))));
  if(proof.state==="unknown")box.appendChild(h("small","","Для визначення стану потрібні три підтверджені напруги з однаковим часом."));
  sheet.appendChild(box);
 }
 function generatorSummary(snap){
  const r=generatorNodeReading(snap);return M.uiReading(r);
 }
 // Render each installed module at a legible size while preserving string count.
 function panelArtwork(group,tr,uid,holo,mobile){
  const rows=tr.strings,cols=tr.panels_per_string,w=mobile?82:112,h=rows===1?29:14,left=mobile?-68:-86;
  const art=s("g",{class:"rv7-monitor-art rv7-pv-panels","data-panel-count":tr.panels});
  for(let row=0;row<rows;row++){
   const y=-17+row*(h+3),cw=w/cols;
   for(let i=0;i<cols;i++){
    const x=left+i*cw;
    art.appendChild(s("rect",{x,y,width:Math.max(1,cw-1),height:h,rx:.7,fill:"url(#"+uid+"-solar)",stroke:holo?"#a1efff":"#b8d3e9","stroke-width":.9,"data-pv-module":i+1}));
    art.appendChild(s("path",{d:"M"+(x+cw*.5)+" "+(y+1)+"v"+(h-2),stroke:"#c0d8e980","stroke-width":.45}));
    for(const f of [.33,.66])art.appendChild(s("path",{d:"M"+(x+.5)+" "+(y+h*f)+"h"+Math.max(0,cw-1.8),stroke:"#a4cbe766","stroke-width":.4}));
   }
   art.appendChild(s("path",{d:"M"+(left-1)+" "+(y+h+1)+"h"+(w+2),stroke:"var(--v7-muted)","stroke-width":.8}));
  }
  group.appendChild(art);
 }
 // Each installed tracker gets a unique physical route; translated vertical
 // paths used to share the same lane in mobile layouts.
 function trackerBranchPath(g,mobile,holo,slot,mppt,count){
  const [px,py]=g.nodes["pv"+slot],[ix,iy]=g.nodes["inv"+slot];
  const dy=count>1?(mppt===1?-23:23)*g.scale:0;
  if(!mobile){
   const side=holo&&slot===2?-1:1;
   const x=px+side*96,y=py+dy,end=ix-side*39,ey=iy+(count>1?(mppt===1?-15:15):0);
   const mid=(x+end)/2;
   return "M"+x+" "+y+"C"+mid+" "+y+" "+mid+" "+ey+" "+end+" "+ey;
  }
  const side=holo?(slot===1?1:-1):(slot===1?-1:1);
  const x=px+side*74*g.scale,y=py+dy,end=ix+side*39*g.scale;
  const lane=holo?(slot===1?(mppt===1?158:146):234):(slot===1?(mppt===1?18:33):347);
  // The outer route ends below the inner route to avoid a crossing.
  const ey=iy+(count>1?(mppt===1?15:-15)*g.scale:0);
  return "M"+x+" "+y+"H"+lane+"V"+ey+"H"+end;
 }
 function centralStatus(snap){
  const inverters=(Array.isArray(snap.devices)?snap.devices:[])
   .filter(d=>/^deye_inverter_[12]$/.test(String(d.device_key||"")));
  if(inverters.length!==2)return {state:"unknown",text:"—",description:"Немає свіжих даних про помилки обох інверторів"};
  const accepted=sample=>sample&&sample.metadata_report===true&&sample.quality==="good"&&
   sample.ingest_source==="rakurs_verified_decoder"&&sample.freshness_state==="online";
  const validMask=sample=>{
   if(!accepted(sample)||typeof sample.raw_value!=="string"||!/^0x[0-9a-f]{1,16}$/i.test(sample.raw_value))return null;
   try{return BigInt(sample.raw_value);}catch(_){return null;}
  };
  // Device state register p3_0146 (R500): 0 standby, 1 self-check, 2 normal, 3 alarm, 4 fault, 5 activating.
  // On this site it read 2 for both inverters and 3 for the only recorded alarm.
  const STATE_NAMES=["Standby","самоперевірка","Normal","тривога","помилка","запуск"];
  const validState=sample=>{
   if(!accepted(sample)||typeof sample.raw_value!=="string")return null;
   const m=/^Код: ([0-5])$/.exec(sample.raw_value);return m?Number(m[1]):null;
  };
  // Priority: fault > alarm > confirmed normal > standby/self-check/start > unknown.
  // A missing mask or device state is never read as "normal".
  let complete=true,first=null;
  const faults=[],alarms=[],states=[],stateText=[];
  for(const [index,device] of inverters.entries()){
   const slot=Number(String(device.device_key).slice(-1))||index+1;
   const fault=validMask(device.values?.inverter_fault);
   if(fault===null){complete=false;}else{
    const codes=[];
    for(let bit=0;bit<64;bit++)if((fault&(1n<<BigInt(bit)))!==0n){
     const code="F"+String(bit+1).padStart(2,"0");
     codes.push(code);
     if(first===null||Number(code.slice(1))<Number(first.slice(1)))first=code;
    }
    if(codes.length)faults.push("Deye №"+slot+": "+codes.join(", "));
   }
   const warning=validMask(device.values?.inverter_alarm);
   if(warning===null){complete=false;}else if(warning!==0n)alarms.push("Deye №"+slot);
   const state=validState(device.values?.inverter_status);
   states.push(state);
   if(state!==null)stateText.push("Deye №"+slot+": "+STATE_NAMES[state]);
  }
  if(first!==null)return {state:"fault",text:first,description:"Активні помилки інверторів — "+faults.join("; ")};
  if(states.includes(4))return {state:"fault",text:"ERR",description:"Інвертор повідомляє стан «помилка» без активного коду — "+stateText.join("; ")};
  if(alarms.length)return {state:"alarm",text:"AL",description:"Активне попередження інвертора — "+alarms.join("; ")};
  if(states.includes(3))return {state:"alarm",text:"AL",description:"Інвертор повідомляє стан «тривога» — "+stateText.join("; ")};
  if(complete&&states.every(v=>v!==null)){
   if(states.every(v=>v===2))return {state:"on",text:"ON",description:"Обидва інвертори в стані Normal; помилок і попереджень немає."};
   return {state:"unknown",text:states.includes(1)?"CHK":states.includes(5)?"START":"STB",description:"Помилок немає, але не обидва інвертори в стані Normal — "+stateText.join("; ")};
  }
  if(complete)return {state:"unknown",text:"—",description:"Помилок і попереджень немає, але режим інверторів не підтверджено."};
  return {state:"unknown",text:"—",description:"Немає свіжих даних про помилки та попередження обох інверторів"};
 }
 function deyeDiagram(snap,onDetails,mobile){

  const w=mobile?340:640,h=mobile?300:340,sc=mobile?.96:1,hx=w/2,hy=mobile?150:170,hubR=mobile?32:34;

  const paired=Boolean(snap.paired_mode||(Array.isArray(snap.devices)&&snap.devices.length>1));

  const maxKw={pv:26,grid:20,battery:20,load:20};

  const svg=s("svg",{viewBox:"0 0 "+w+" "+h,class:"rv7-diagram rv7-monitor rv7-deye "+(mobile?"rv7-mobile":"rv7-desktop"),role:"group","aria-label":"Схема у стилі дисплея Deye: PV, мережа, АКБ, навантаження"});

  const streams=[];svg.rakursStreams=streams;

  const activate=(group,id)=>{const action=()=>onDetails(id,group);group.addEventListener("click",action);group.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();action();}});};

  const pv1=source(snap,"pv1"),pv2=source(snap,"pv2"),pvOverview=M.overviewReading(snap,"pv_power");

  const pvReading=pvOverview?.valid?pvOverview:(pv1?.valid||pv2?.valid)?{valid:true,number:(pv1?.valid?pv1.number:0)+(pv2?.valid?pv2.number:0),unit:"кВт"}:null;

  const gridReading=M.overviewReading(snap,"grid_power"),batReading=M.overviewReading(snap,"battery_power"),loadReading=M.overviewReading(snap,"load_power"),socReading=source(snap,"battery");

  const gridEx=exchangeState(snap,"grid_power"),batEx=exchangeState(snap,"battery_power");

  const paths=mobile?[

   ["pv","M 111 66 H 124 V 142 H 135",pvReading,pvReading?.valid&&pvReading.number>=.05?"forward":"none"],

   ["grid","M 229 66 H 216 V 142 H 205",gridReading,gridEx==="export"?"reverse":gridEx==="import"?"forward":"none"],

   ["battery","M 135 158 H 124 V 224 H 111",batReading,batEx==="discharge"?"reverse":batEx==="charge"?"forward":"none"],

   ["load","M 205 158 H 216 V 224 H 229",loadReading,loadReading?.valid&&Math.abs(loadReading.number)>=.05?"forward":"none"]

  ]:[

   ["pv","M 200 92 H 242 V 162 H 282",pvReading,pvReading?.valid&&pvReading.number>=.05?"forward":"none"],

   ["grid","M 440 92 H 398 V 162 H 358",gridReading,gridEx==="export"?"reverse":gridEx==="import"?"forward":"none"],

   ["battery","M 282 178 H 242 V 248 H 200",batReading,batEx==="discharge"?"reverse":batEx==="charge"?"forward":"none"],

   ["load","M 358 178 H 398 V 248 H 440",loadReading,loadReading?.valid&&Math.abs(loadReading.number)>=.05?"forward":"none"]

  ];

  for(const [id,d,reading,direction] of paths){

   const active=direction!=="none"&&snap.data_state==="live";

   svg.appendChild(s("path",{d,class:"rv7-deye-wire"+(active?" is-active":""),"data-flow":id}));

   const track=s("path",{d,class:"rv7-deye-track","data-motion":id,"data-direction":direction});svg.appendChild(track);

   const dots=s("g",{class:"rv7-deye-dots","aria-hidden":"true","pointer-events":"none"});svg.appendChild(dots);

   if(active){const appearance=M.flowAppearance(reading,direction)||{width:3,speed:1,count:1};streams.push({track,dots,appearance,direction,particles:null,path:d});}

   const len=track.getTotalLength(),at=direction==="reverse"?4:Math.max(0,len-4),pt=track.getPointAtLength(at);

   const a=track.getPointAtLength(Math.max(0,at-2)),b=track.getPointAtLength(Math.min(len,at+2));

   const ang=Math.atan2(b.y-a.y,b.x-a.x)*180/Math.PI+(direction==="reverse"?180:0);

   svg.appendChild(s("path",{d:"M -6 -4 L 2 0 L -6 4 L -3 0 Z",transform:"translate("+pt.x+" "+pt.y+") rotate("+ang+")",class:"rv7-deye-arrow"+(active?" is-active":""),"aria-hidden":"true"}));

  }

  const status=centralStatus(snap);

  const hub=s("g",{"data-node":"bus","data-status":status.state,role:"button",tabindex:"0","aria-label":labels.bus+": "+status.description});

  hub.appendChild(s("circle",{cx:hx,cy:hy,r:hubR,class:"rv7-deye-hub"}));

  hub.appendChild(s("text",{x:hx,y:hy-8,"text-anchor":"middle",class:"rv7-deye-hub-id"},paired?"M01+02":"M01"));

  hub.appendChild(s("text",{x:hx,y:hy+13,"text-anchor":"middle",class:"rv7-deye-hub-status"},status.text));

  activate(hub,"bus");svg.appendChild(hub);

  const ARC="M -32.53 32.53 A 46 46 0 1 1 32.53 32.53",ARC_LEN=216.8;

  const dials=[

   {id:"pv1",key:"pv",x:mobile?64:145,y:mobile?66:92,r:pvReading,max:maxKw.pv,label:"PV"},

   {id:"grid",key:"grid",x:mobile?276:495,y:mobile?66:92,r:gridReading,max:maxKw.grid,label:"Мережа"},

   {id:"battery",key:"battery",x:mobile?64:145,y:mobile?224:248,r:batReading,max:maxKw.battery,label:"АКБ",soc:socReading},

   {id:"load",key:"load",x:mobile?276:495,y:mobile?224:248,r:loadReading,max:maxKw.load,label:"Навантаження"}

  ];

  const drawIcon=(g,key,soc)=>{

   if(key==="pv"){

    g.appendChild(s("circle",{cx:-14,cy:-14,r:6,class:"rv7-deye-icon-stroke"}));

    g.appendChild(s("path",{d:"M -14 -24 V -21 M -24 -14 H -21 M -21 -21 L -19 -19 M -7 -21 L -9 -19",class:"rv7-deye-icon-stroke"}));

    g.appendChild(s("path",{d:"M -14 -8 H 18 L 24 12 H -20 Z M -6 -8 L -9 12 M 2 -8 V 12 M 10 -8 L 13 12 M -16 -1 H 20 M -18 5 H 22",class:"rv7-deye-icon-stroke"}));

   }else if(key==="grid"){

    g.appendChild(s("path",{d:"M 0 -22 L -11 16 M 0 -22 L 11 16 M -16 -10 H 16 M -19 2 H 19 M -8 6 L 8 -4 M 8 6 L -8 -4 M -14 16 H 14",class:"rv7-deye-icon-stroke"}));

   }else if(key==="battery"){

    g.appendChild(s("text",{x:0,y:-12,"text-anchor":"middle",class:"rv7-deye-soc"},soc?.valid?Math.round(soc.number)+"%":"—"));

    g.appendChild(s("rect",{x:-20,y:-4,width:38,height:18,rx:3,class:"rv7-deye-icon-stroke"}));

    g.appendChild(s("rect",{x:18,y:1,width:4,height:8,rx:1,class:"rv7-deye-icon-fill"}));

    g.appendChild(s("path",{d:"M 2 -1 L -5 6 H 0 L -2 11 L 6 4 H 1 Z",class:"rv7-deye-icon-fill"}));

   }else{

    g.appendChild(s("path",{d:"M -20 -2 L 0 -18 L 20 -2 M -14 -2 V 16 H 14 V -2 M -6 3 H 6 V 16 H -6 Z",class:"rv7-deye-icon-stroke"}));

   }

  };

  for(const d of dials){

   const grp=s("g",{"data-node":d.id,role:"button",tabindex:"0",transform:"translate("+d.x+" "+d.y+") scale("+sc+")","aria-label":d.label+(d.r?.valid?": "+d.r.number.toFixed(3)+" кВт":"")});

   grp.appendChild(s("circle",{cx:0,cy:0,r:54,fill:"transparent","pointer-events":"all"}));

   grp.appendChild(s("path",{d:ARC,class:"rv7-deye-arc-bg"}));

   const pct=d.r?.valid?Math.min(1,Math.max(0,Math.abs(d.r.number)/d.max)):0;

   if(pct>.002)grp.appendChild(s("path",{d:ARC,class:"rv7-deye-arc-val is-"+d.key,"stroke-dasharray":(ARC_LEN*pct).toFixed(1)+" "+ARC_LEN}));

   drawIcon(grp,d.key,d.soc);

   grp.appendChild(s("text",{x:-46,y:48,"text-anchor":"middle",class:"rv7-deye-bound"},"0"));

   grp.appendChild(s("text",{x:46,y:48,"text-anchor":"middle",class:"rv7-deye-bound"},String(d.max)));

   grp.appendChild(s("text",{x:0,y:45,"text-anchor":"middle",class:"rv7-deye-kw"},d.r?.valid?d.r.number.toFixed(3):"—"));

   grp.appendChild(s("text",{x:0,y:58,"text-anchor":"middle",class:"rv7-deye-unit"},"kW"));

   activate(grp,d.id);svg.appendChild(grp);

  }

  return svg;

 }

 function diagram(snap,onDetails,mobile,style=sceneMode,topology=null){
  if(style==="deye")return deyeDiagram(snap,onDetails,mobile);
  const g=geometry(mobile,style),holo=style==="holo";
  const split=topology?.state==="configured"&&Array.isArray(topology.trackers)&&topology.trackers.length===4;
  const showGenerator=split||snap.paired_mode||snap.archive_pair_requested||snap.devices.some(d=>GEN_FIELDS.some(([key])=>d.values?.[key]?.ingest_source==="rakurs_verified_decoder"));
  if(showGenerator){
   if(mobile){g.nodes.generator=[190,486];g.h=580;}
   else if(holo)g.nodes.generator=[100,287];
   else {g.nodes.generator=[570,270];g.h=390;}
   // Logical GEN route in the existing layout; never route through a node.
   const genPath=mobile?"M156 486H127V306Q127 290 143 290H173":holo?"M100 242V218Q100 207 112 207H477Q504 207 523 181":"M570 225V204Q570 195 576 186";
   g.paths.push(["generator",genPath]);
  }
  const svg=s("svg",{viewBox:"0 0 "+g.w+" "+g.h,class:"rv7-diagram rv7-monitor "+(mobile?"rv7-mobile":"rv7-desktop")+(holo?" rv7-holo":""),role:"group","aria-label":(split?"Підключені MPPT, два Deye":"Два PV, два Deye")+", спільні АКБ, офіс і мережа"+(showGenerator?", генератор (звіт)":"")});
  const uid="rv7-scene-"+(++sceneSerial),defs=s("defs");
  for(const [name,colors] of [["metal",["#fafcff","#e3e9ef","#a6b7c7"]],["solar",["#3b6d98","#24476b","#132b4b"]],["side",["#9bafc2","#8194aa","#53677c"]],["glass",["#25586c","#103a4e","#0b2736"]]]){
   const gradient=s("linearGradient",{id:uid+"-"+name,x1:"0%",y1:"0%",x2:"100%",y2:"100%"});
   colors.forEach((color,index)=>gradient.appendChild(s("stop",{offset:index*50+"%","stop-color":color})));defs.appendChild(gradient);
  }
  svg.appendChild(defs);
  const streams=[];svg.rakursStreams=streams;
  const [hx,hy]=g.hub,hubRadius=holo&&!mobile?36:16;
  if(holo){
   for(const radius of (mobile?[26,39]:[49,61,84]))svg.appendChild(s("circle",{cx:hx,cy:hy,r:radius,class:"rv7-holo-ring",fill:"none","stroke-dasharray":radius===61?"2 8":"none","aria-hidden":"true"}));
  }
  const outputs=M.reportedInverterFlows(snap);
  const paths=g.paths.flatMap(([id,path])=>split&&/^pv[12]$/.test(id)?topology.trackers.filter(t=>t.slot===Number(id.slice(-1))&&t.strings>0).map(t=>[id+"-mppt"+t.mppt,path,t.slot,t.mppt]):[[id,path]]);
  for(const [id,originalPath,slot,mppt] of paths){
   const branch=mppt!=null,installed=branch?topology.trackers.find(t=>t.slot===slot&&t.mppt===mppt):null;
   const count=branch?topology.trackers.filter(t=>t.slot===slot&&t.strings>0).length:0;
   const path=branch?trackerBranchPath(g,mobile,holo,slot,mppt,count):originalPath;
   const target=branch?s("g",{"data-tracker-branch":slot+"-"+mppt,"data-connected":String(!!installed?.strings)}):svg;
   if(branch)svg.appendChild(target);
   const inv=id.startsWith("inv"),output=inv?outputs[Number(id.slice(-1))-1]:null;
   // An archive measurement can be displayed without authorizing motion.
   const archiveOutput=inv&&snap.archive_pair_requested?
    M.uiVerifiedReading(snap,Number(id.slice(-1)),"output_power",["кВт","kW","Вт","W"]):null;
   const reading=branch?trackerReading(snap,slot,mppt):inv?(output?.valid?output:archiveOutput?.valid?archiveOutput:null):id==="battery"?M.overviewReading(snap,"battery_power"):source(snap,id);
   const direction=id==="generator"?(reading?.valid&&reading.number!==0?(reading.number>0?"forward":"reverse"):"unknown"):inv?(output?.valid&&output.number!==0?(output.number>0?"forward":"reverse"):"unknown"):id==="battery"?M.overviewFlow(snap,"battery_power").direction:id==="grid"?M.overviewFlow(snap,"grid_power").direction:id==="load"&&(reading?.report_only||pairedEstimate(reading))?M.overviewFlow(snap,"load_power").direction:branch?(reading?.valid&&reading.number>=.05&&snap.data_state==="live"?"forward":"none"):M.pvFlow(snap,reading);
   const appearance=branch&&!installed?.strings?null:M.flowAppearance(reading,direction);
   const equipmentState=id==="grid"?exchangeState(snap,"grid_power"):id==="battery"?exchangeState(snap,"battery_power"):null;
   const gridProof=id==="grid"?M.uiPhaseState(snap,"grid").state:null;
   const stateTone=id==="grid"&&!appearance&&gridProof==="all_low"?"off":equipmentState;
   const tone=(id.startsWith("pv2")?"pv2":id.startsWith("pv")?"pv":inv?(appearance?"output":"neutral"):id==="generator"?"generator":id)+(stateTone?" flow-state-"+stateTone:"");
   const wire=s("path",{d:path,"data-flow":id,...(reading?.valid?{"data-flow-kw":reading.number}:{}),class:"rv7-monitor-wire flow-"+tone+(appearance?" is-active":" is-idle")});
   if(inv&&reading?.valid)wire.appendChild(s("title",{},"AC-вихід: "+M.uiReading(reading)+(reading.report_direction?" · напрямок за знаком звіту":"")));
   if(pairedEstimate(reading))wire.appendChild(s("title",{},"Розрахункова сума звітів двох Deye · не підтверджений системний підсумок"));
   if(id==="generator"&&reading?.valid)wire.appendChild(s("title",{},"Генератор · знак парного звіту; фізичний напрямок не підтверджений"));
   else if(reading?.report_only)wire.appendChild(s("title",{},"Напрямок за звітом Deye №"+reading.slot_no+" · не системна сума"));
   if(branch&&!installed?.strings){wire.setAttribute("stroke-dasharray","4 6");wire.setAttribute("opacity",".35");}
   target.appendChild(wire);
   if(!appearance)continue;
   wire.setAttribute("stroke-width",appearance.width+5);
   target.appendChild(s("path",{d:path,class:"rv7-stream-halo flow-"+tone,"stroke-width":appearance.width+8,"aria-hidden":"true"}));
   const track=s("path",{d:path,class:"rv7-monitor-track flow-"+tone,"stroke-width":appearance.width,"data-motion":id,"data-direction":direction});
   target.appendChild(track);
   target.appendChild(s("path",{d:path,class:"rv7-stream-core flow-"+tone,"stroke-width":Math.max(1,appearance.width*.35),"aria-hidden":"true"}));
   const dots=s("g",{class:"rv7-monitor-comets flow-"+tone,"aria-hidden":"true","pointer-events":"none"});
   target.appendChild(dots);
   // Arc length is cached; every repaint reuses the same clock, not invented telemetry.
   streams.push({track,dots,appearance,direction,particles:null,path});
   // Static contrast-outlined chevrons remain visible when motion is paused.
   // A second chevron on long links makes direction legible at a glance.
   const length=track.getTotalLength();
   const arrows=s("g",{"data-arrow":id,"data-direction":direction,class:"rv7-direction-markers flow-"+tone,"aria-hidden":"true"});
   for(const fraction of (length>=160?[.32,.68]:[.5])){
    const at=length*fraction,p=track.getPointAtLength(at);
    const a=track.getPointAtLength(Math.max(0,at-2)),b=track.getPointAtLength(Math.min(length,at+2));
    const angle=Math.atan2(b.y-a.y,b.x-a.x)*180/Math.PI+(direction==="reverse"?180:0);
    arrows.appendChild(s("path",{d:"M-7 -6 L1 -6 L8 0 L1 6 L-7 6 L0 0 Z",transform:"translate("+p.x+" "+p.y+") rotate("+angle+")",class:"rv7-monitor-arrow","data-position":fraction}));
   }
   target.appendChild(arrows);
  }
  const status=centralStatus(snap);
  const hub=s("g",{"data-node":"bus","data-status":status.state,role:"button",tabindex:"0","aria-label":labels.bus+": "+status.description});
  hub.appendChild(s("circle",{cx:hx,cy:hy,r:hubRadius,class:"rv7-monitor-hub"}));
  hub.appendChild(s("circle",{cx:hx,cy:hy,r:holo&&!mobile?16:9,class:"rv7-monitor-hub-core"}));
  hub.appendChild(s("text",{x:hx,y:hy+3,"text-anchor":"middle",class:"rv7-monitor-hub-status"},status.text));
  hub.appendChild(s("text",{x:hx,y:hy+(holo&&!mobile?23:-23),"text-anchor":"middle",class:"rv7-monitor-sub"},"Баланс"));
  function activate(group,id){const action=()=>onDetails(id,group);group.addEventListener("click",action);group.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();action();}});}
  activate(hub,"bus");svg.appendChild(hub);
  for(const [id,[x,y]] of Object.entries(g.nodes)){
   const reading=source(snap,id),inv=id.startsWith("inv"),dev=inv?snap.sources[Number(id.slice(-1))-1].device:null;
   const group=s("g",{"data-node":id,role:"button",tabindex:"0",transform:"translate("+x+" "+y+") scale("+g.scale+")","aria-label":labels[id]+(reading?": "+M.uiReading(reading):"")});
   const pv=split&&/^pv[12]$/.test(id),halfWidth=pv&&!mobile?96:74;
   group.appendChild(s("rect",{x:-halfWidth,y:pv?-49:-45,width:halfWidth*2,height:pv?146:(["grid","generator"].includes(id)?157:142),rx:12,class:"rv7-node-bg"}));
   if(split&&/^pv[12]$/.test(id)){
    const slot=Number(id.slice(-1));
    const connected=topology.trackers.filter(t=>t.slot===slot&&t.strings>0);
    for(const tr of connected){
     const n=tr.mppt,r=trackerReading(snap,slot,n),dy=connected.length>1?(n===1?-23:23):0;
     const mini=s("g",{"data-pv-tracker":slot+"-"+n,"data-connected":"true",role:"button",tabindex:"0","aria-label":"Deye №"+slot+" MPPT "+n,transform:"translate(0 "+dy+")"});
     const open=e=>{e.stopPropagation();onDetails(id,mini);const detail=document.querySelector(".rv7-panel [data-mppt-detail=\""+slot+"-"+n+"\"]");detail?.scrollIntoView({block:"nearest"});};
     mini.addEventListener("click",open);mini.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();open(e);}});
     mini.appendChild(s("rect",{x:mobile?-69:-87,y:-21,width:mobile?145:179,height:43,fill:"transparent",class:"rv7-mppt-target","pointer-events":"all"}));
     panelArtwork(mini,tr,uid,holo,mobile);
     const tx=mobile?19:32;
     mini.appendChild(s("text",{x:tx,y:-3,class:"rv7-mppt-label"},"MPPT "+n));
     mini.appendChild(s("text",{x:tx,y:13,class:"rv7-mppt-value"},r.valid?M.uiReading(r):"—"));
     mini.appendChild(s("title",{},"Deye №"+slot+" / MPPT "+n+" · "+tr.strings+" × "+tr.panels_per_string+" панелей · "+M.pretty(tr.kwp)+" кВтₚ · "+(r.valid?M.uiTime(r.observed_at_utc):"Немає підтвердженого вимірювання")));
     group.appendChild(mini);
    }
   }else equipment(group,id,holo,id==="battery"&&reading?.valid?reading.number:null,uid);
   const title=inv?"Гібридний інвертор":id==="pv1"?"PV · Deye №1":id==="pv2"?"PV · Deye №2":labels[id];
   group.appendChild(s("text",{y:52,"text-anchor":"middle",class:"rv7-monitor-label"},title));
   const batteryPower=id==="battery"?M.overviewReading(snap,"battery_power"):null;
   const shown=batteryPower||reading;
   const knownExchange=id==="battery"?exchangeState(snap,"battery_power"):id==="grid"?exchangeState(snap,"grid_power"):"unknown";
   const magnitude=shown?.valid&&knownExchange!=="unknown"?{...shown,number:Math.abs(shown.number)}:shown;
   group.appendChild(s("text",{y:75,"text-anchor":"middle",class:"rv7-monitor-value rv7-node-value"},inv?labels[id]:id==="generator"?generatorSummary(snap):overviewFmt(snap,magnitude)));
   let sub="",phaseSub="";
   if(inv){const temp=M.read(dev?.values,"inverter_temperature",dev);sub=!dev?"Немає даних":dev.telemetry_error?"Помилка API":reading?.valid?["Вихід AC: "+M.uiReading(reading),temp.valid?M.uiReading(temp):""].filter(Boolean).join(" · "):temp.valid?M.uiReading(temp):"";}
   if(id==="battery")sub=operationalFlow(snap,"battery_power");
   if(id==="grid"){
    const proof=M.uiPhaseState(snap,"grid"),power=M.overviewReading(snap,"grid_power"),flow=operationalFlow(snap,"grid_power");
    const state=proof.state==="all_low"?"off":proof.state==="partial_low"?"phase-loss":proof.state==="outside_window"?"voltage-warning":proof.state==="unknown"?"unknown":knownExchange;
    group.dataset.gridState=state;
    group.dataset.exchangeState=knownExchange;
    sub=power.valid?(knownExchange==="idle"&&proof.state==="present"?"Нульовий обмін":flow):"Немає даних";
    phaseSub=proof.state==="present"?"Мережа наявна":proof.state==="all_low"?"Мережа відсутня":phaseLabel(proof.state);
    group.appendChild(s("title",{},phaseLabel(proof.state)+" · "+flow+(proof.at?" · "+M.uiTime(proof.at):"")));
   }
   if(id==="generator"){const r=generatorNodeReading(snap);group.setAttribute("aria-label","Генератор · Generator Input · Deye №1: "+generatorSummary(snap));sub=r.valid?(r.number===0?"Потік відсутній":r.number>0?"Надходження":"Зворотний потік"):"Немає даних";group.appendChild(s("title",{},"Generator Input — та сама потужність MASTER, що в балансі. Напрямок за знаком звіту."));}
   if(id==="generator"){
    const proof=M.uiPhaseState(snap,"generator");
    group.dataset.generatorVoltage=proof.state;
    const bit=generatorReading(snap,1,"generator_status",["біт"]);
    group.dataset.generatorStatus=bit.valid&&[0,1].includes(bit.number)?String(bit.number):"unknown";
    phaseSub=proof.state==="present"?"Напруга наявна":proof.state==="all_low"?"Не подає напругу":phaseLabel(proof.state,"generator");
    group.appendChild(s("title",{},phaseLabel(proof.state,"generator")+" · Робота двигуна не підтверджена"));
   }
   if(id==="battery"){
    const state=knownExchange;
    group.dataset.batteryOperating=state;
    if(reading?.valid)group.appendChild(s("text",{x:-1,y:4,"text-anchor":"middle",class:"rv7-battery-soc-inset"},M.uiNumber(reading.number,1)+"%"));
   }
   if(id==="load"&&!reading?.valid)sub="Немає даних";
   if(sub)group.appendChild(s("text",{y:91,"text-anchor":"middle",class:"rv7-monitor-sub"+(id==="battery"?" rv7-battery-power":""),...(id==="battery"?{"data-battery-state":M.overviewFlow(snap,"battery_power").direction}:{})},sub));
   if(phaseSub)group.appendChild(s("text",{y:106,"text-anchor":"middle",class:"rv7-monitor-sub rv7-phase-state"},phaseSub));
   const issue=(snap.archive_pair||snap.live_pair)&&["battery","load","grid"].includes(id)?{code:"report_only",label:"Сума звітів · оцінка"}:reportIssue(id==="battery"?[snap.reports.battery_power,snap.reports.battery_soc]:id==="load"?[snap.reports.load_power]:id==="grid"?[snap.reports.grid_power]:[]);
   if(issue){
    group.setAttribute("data-report-issue",issue.code);
    if(issue.code==="conflict")group.setAttribute("data-conflict","true");
    group.setAttribute("aria-label",group.getAttribute("aria-label")+". "+issue.label);
    const informational=issue.code==="report_only"||issue.code==="unaligned";
    // Keep the estimate provenance on the focusable equipment node. Only
    // actual conflicts receive a visible warning glyph.
    group.appendChild(s("title",{},issue.label));
    if(!informational){
     const warning=s("g",{class:"rv7-node-conflict","aria-hidden":"true"});
     warning.appendChild(s("title",{},issue.label));
     warning.appendChild(s("circle",{cx:49,cy:-29,r:9}));
     warning.appendChild(s("text",{x:49,y:-25,"text-anchor":"middle"},"!"));
     group.appendChild(warning);
    }
   }
   activate(group,id);svg.appendChild(group);
  }
  return svg;
 }
 // Geometry is identical across successive archive frames. Bound the cache to
 // the fixed scene variants; it contains coordinates, never DOM references.
 const streamGeometry=new Map();
 function geometrySamples(path,track){
  let value=streamGeometry.get(path);
  if(value)return value;
  const length=track.getTotalLength();
  if(!length)return null;
  const steps=Math.max(2,Math.ceil(length/2));
  value={length,steps,samples:Array.from({length:steps+1},(_,i)=>track.getPointAtLength(length*i/steps))};
  if(streamGeometry.size>=64)streamGeometry.delete(streamGeometry.keys().next().value);
  streamGeometry.set(path,value);return value;
 }
 function drawFlow(svg,phase){
  for(const stream of svg.rakursStreams||[]){
   if(!stream.particles){
    const geometry=geometrySamples(stream.path,stream.track);if(!geometry)continue;
    const {length,steps,samples}=geometry,count=Math.max(1,Math.ceil(length/112)),particles=[];
    for(let i=0;i<count;i++){
     const aura=s("path",{d:stream.path,class:"rv7-stream-aura","stroke-width":Math.max(4.5,stream.appearance.width*1.1),opacity:.18});
     const trail=s("path",{d:stream.path,class:"rv7-stream-tail","stroke-width":Math.max(2.5,stream.appearance.width*.7),opacity:.54});
     const light=s("path",{d:stream.path,class:"rv7-stream-light","stroke-width":Math.max(1.4,stream.appearance.width*.3),opacity:.88});
     const head=s("circle",{r:Math.max(2.6,stream.appearance.width*.45),class:"rv7-monitor-comet-head"});
     stream.dots.append(aura,trail,light,head);particles.push({aura,trail,light,head});
    }
    stream.length=length;stream.samples=samples;stream.steps=steps;stream.particles=particles;
   }
   const length=stream.length,reverse=stream.direction==="reverse",count=stream.particles.length;
   const at=pos=>{const a=Math.max(0,Math.min(length,pos))*stream.steps/length,i=Math.min(stream.steps-1,Math.floor(a)),f=a-i,p=stream.samples[i],q=stream.samples[i+1];return {x:p.x+(q.x-p.x)*f,y:p.y+(q.y-p.y)*f};};
   // SVG computes the curve itself: static geometry, bounded dash windows.
   // No new path strings or sampled polyline arrays per animation frame.
   const tail=(node,pos,distance)=>{
    const start=reverse?pos:Math.max(0,pos-distance),end=reverse?Math.min(length,pos+distance):pos;
    node.setAttribute("stroke-dasharray",Math.max(.01,end-start).toFixed(2)+" "+(length*2).toFixed(2));
    node.setAttribute("stroke-dashoffset",(-start).toFixed(2));
   };
   stream.particles.forEach((particle,i)=>{
    let pos=(phase*stream.appearance.speed+i*length/count)%length;if(reverse)pos=length-pos;
    const p=at(pos);particle.head.setAttribute("cx",p.x);particle.head.setAttribute("cy",p.y);
    tail(particle.aura,pos,Math.min(78,27+stream.appearance.speed*.3));
    tail(particle.trail,pos,Math.min(55,18+stream.appearance.speed*.23));
    tail(particle.light,pos,Math.min(20,8+stream.appearance.speed*.08));
   });
  }
 }
 function engineering(snap){
  // Bottom-of-page, collapsed by default: source table, settings and equipment links.
  const zone=h("details","rv7-card rv7-engineering-section");zone.id="rv7-engineering";
  zone.appendChild(h("summary","rv7-engineering-summary","Інженерний режим"));
  const body=h("div","rv7-engineer");zone.appendChild(body);
  body.appendChild(h("p","rv7-layout-help","Джерела, відмінності показників, налаштування огляду й регістри · тільки читання"));
  const card=h("details","rv7-engineer-sources rv7-eng-row"),box=h("div","rv7-engineer-table");
  {const head=h("summary"),note=h("span","rv7-eng-state");note.dataset.note="Таблиця";
   head.append(h("b","rv7-eng-title","Джерела показників"),h("span","rv7-eng-hint","Показники Deye №1 і Deye №2 та відмінності спільних вузлів"),note);card.appendChild(head);}
  const table=h("table"),tr=h("tr");
  for(const text of ["Показник","Deye №1","Deye №2","Статус"])
   tr.appendChild(h("th","",text));
  const thead=h("thead");thead.appendChild(tr);table.appendChild(thead);
  const tbody=h("tbody");
  for(const [key,name] of [["pv_power","PV"],["load_power","Офіс"],
   ["battery_power","Потужність АКБ"],["battery_soc","SOC"],["grid_power","Мережа"]]){
   const row=h("tr");row.appendChild(h("td","",name));
   const readings=snap.devices.map(dev=>M.read(dev.values,key,dev));
   for(const slot of [1,2]){
    const sample=readings.find(item=>Number(item.slot_no)===slot);
    row.appendChild(h("td","",sample?M.uiReading(sample):"—"));
   }
   row.appendChild(h("td","",key==="pv_power"?"Окремі PV":
    snap.reports[key].conflict?"Спільний вузол · відмінні звіти":"Спільний вузол"));
   tbody.appendChild(row);
  }
  table.appendChild(tbody);box.appendChild(table);card.appendChild(box);
  const nav=h("nav","rv7-engineer-nav");
  for(const [route,text] of [["parallel","Інвертори"],["registers","Регістри V105.3"],
   ["modbus","Modbus"],["history","Історія"],["events","Події"]]){
   const link=h("a","rv7-link",text);link.href="#/"+route;nav.appendChild(link);
  }
  card.appendChild(nav);body.appendChild(card);
  return zone;
 }
 // Convert a calendar date to the end of that day in Europe/Kyiv,
 // including summer/winter time independently of the browser's timezone.
 const kyivParts=new Intl.DateTimeFormat("en-GB",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
 function kyivDay(t){const p=Object.fromEntries(kyivParts.formatToParts(new Date(t)).map(x=>[x.type,x.value]));return p.year+"-"+p.month+"-"+p.day;}
 function kyivDayEnd(day){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day))return NaN;
  const target=Date.parse(day+"T00:00:00Z")+86400000;
  if(!Number.isFinite(target))return NaN;
  let guess=target;
  for(let i=0;i<3;i++){const p=Object.fromEntries(kyivParts.formatToParts(new Date(guess)).map(x=>[x.type,x.value]));const local=Date.UTC(+p.year,+p.month-1,+p.day,+p.hour,+p.minute,+p.second);guess+=target-local;}
  return guess-1;
 }
 function paintHistory(container,snap,config,scope,onFrame,onRestore){
  const card=h("section","rv7-card rv7-chart-card"),heading=h("div","rv7-card-head");
  heading.appendChild(h("strong","rv7-card-title","Потужність, кВт · SOC, %"));
  const ranges=h("div","rv7-ranges");ranges.setAttribute("role","group");ranges.setAttribute("aria-label","Період графіка потужності");
  heading.appendChild(ranges);card.appendChild(heading);
  // The archive is independent of the newest physical pair. A missing or
  // rejected live batch must not disable the historical range or trigger
  // individual-device fallback. This is a query boundary, not a sample time.
  const latestObserved=Date.parse(snap.updated_at_utc);
  const archiveBoundary=typeof config.commonHistoryLoader==="function"&&snap.devices.length===2&&Number.isFinite(snap.now_utc_ms)?snap.now_utc_ms:NaN;
  let latest=Number.isFinite(latestObserved)?latestObserved:archiveBoundary;
  const hasRange=Number.isFinite(latest)&&typeof config.historyRangeLoader==="function";
  let endTime=config.range?.end??(hasRange?latest:null);
  let startTime=config.range?.start??(endTime-hours*3600000);
  if(hasRange)config.rememberRange?.(startTime,endTime);
  if(config.range)hours=(endTime-startTime)/3600000;
  const editor=hasRange && config.rangeEditor?config.rangeEditor({start:startTime,end:endTime},()=>root.dispatchEvent(new Event("hashchange"))):null;
  if(editor){
   const custom=h("details","rv7-custom-period");custom.appendChild(h("summary","","Вибрати дату й час"));
   custom.appendChild(editor);card.appendChild(custom);
  }
  const calendar=h("div","rv7-calendar"),day=h("input","rv7-date");day.type="date";day.setAttribute("aria-label","Кінцева дата архіву");
  const periodLabel=h("span","rv7-period-label");
  if(hasRange){day.max=kyivDay(latest);day.value=kyivDay(endTime);put(calendar,h("label","","До дати"),day,periodLabel);card.appendChild(calendar);}
  day.addEventListener("change",()=>{const selected=kyivDayEnd(day.value);if(!Number.isFinite(selected)){day.value=kyivDay(endTime);return;}endTime=Math.min(latest,selected);startTime=endTime-hours*3600000;config.setRange?.(startTime,endTime);day.value=kyivDay(endTime);chosenTime=null;explicitSelection=endTime!==latest;if(!explicitSelection)onRestore?.();fetchSeries();});
  const profiles=[["load","Усі показники",[...defaultViews]],["power","Потужність",defaultViews.filter(key=>key!=="soc")],["soc","SOC",["soc"]],["grid","Мережа",["grid","load","soc"]],["battery","АКБ",["battery","soc"]]];
  const profileBar=h("div","rv7-profiles");profileBar.setAttribute("role","group");profileBar.setAttribute("aria-label","Показники графіка потужності");
  const applyProfile=(id,persist=true)=>{
   const profile=profiles.find(row=>row[0]===id);
   if(!profile)return;
   views.clear();profile[2].forEach(key=>views.add(key));if(persist)savePreferences();
   legend.querySelectorAll("button").forEach(b=>b.setAttribute("aria-pressed",String(views.has(b.dataset.series))));
   if(series.length)chart();
  };
  scope.selectProfile=applyProfile;
  for(const [id,label] of profiles){
   const b=h("button","rv7-range",label);b.type="button";b.dataset.profile=id;
   b.onclick=()=>applyProfile(id);profileBar.appendChild(b);
  }
  card.insertBefore(profileBar,heading.nextSibling);
  const chartbox=h("div","rv7-chart-box"),legend=h("div","rv7-series");
  const socMode=h("button","rv7-range",overlaySoc?"SOC окремо":"SOC разом");socMode.type="button";socMode.setAttribute("aria-pressed",String(overlaySoc));socMode.setAttribute("aria-label","Суміщений графік потужності та SOC");
  socMode.onclick=()=>{overlaySoc=!overlaySoc;savePreferences();socMode.textContent=overlaySoc?"SOC окремо":"SOC разом";socMode.setAttribute("aria-pressed",String(overlaySoc));chartAdapter?.setOverlay(overlaySoc);chart();};ranges.appendChild(socMode);
  const time=h("div","rv7-history-time"),control=h("div","rv7-time-control");
  const intervalInfo=h("p","rv7-energy-range-info");intervalInfo.hidden=true;card.appendChild(intervalInfo);
  card.appendChild(chartbox);card.appendChild(legend);
  card.appendChild(time);card.appendChild(control);
  const sampleStats=h("details","rv7-sample-statistics"),statsTable=h("div","rv7-sample-statistics-body");
  put(sampleStats,h("summary","","Мінімум, максимум та середнє за період"),statsTable);
  card.appendChild(sampleStats);
  const statsCache=new WeakMap();let statsLines=null;
  function paintStats(lines){
   if(statsLines&&statsLines.length===lines.length&&lines.every((line,i)=>line===statsLines[i]))return;
   statsLines=lines;
   const table=h("table","rv7-sample-table"),head=h("thead"),tr=h("tr");
   for(const name of ["Показник","Мінімум","Максимум","Середнє","Точок"]){const th=h("th","",name);th.scope="col";tr.appendChild(th);}
   head.appendChild(tr);table.appendChild(head);
   const body=h("tbody");
   for(const line of lines){
    if(!statsCache.has(line.points))statsCache.set(line.points,M.uiSampleStats(line.points,line.id));
    const stat=statsCache.get(line.points),unit=line.id==="soc"?"%":"кВт",row=h("tr"),name=h("th","",line.label);name.scope="row";
    row.appendChild(name);
    for(const key of ["min","max","mean"])row.appendChild(h("td","",stat?M.uiMetric(stat[key],unit):"—"));
    row.appendChild(h("td","",stat?String(stat.count):"0"));body.appendChild(row);
   }
   table.appendChild(body);
   statsTable.replaceChildren(h("p","rv7-frame-explanation","Статистика показаних точок за весь завантажений період. Пропуски виключено; середнє арифметичне не є середньозваженим за часом."),table);
  }
  const historyNote=h("p","rv7-note","Час за Києвом · SOC — Deye №1");
  card.appendChild(historyNote);
  // `.rv7-note` is display:none on purpose; these two lines are the visible part: grid fallback warning, preliminary tail, link gaps.
  const historyGridWarn=h("p","rv7-gap-note rv7-grid-warn");historyGridWarn.hidden=true;
  const historyGaps=h("p","rv7-gap-note");historyGaps.hidden=true;
  card.append(historyGridWarn,historyGaps);
  container.appendChild(card);
  let series=[],revision=0,explicitSelection=!!config.sharedCursor||hasRange&&endTime!==latest,timer=null,availableTimes=[];
  if(config.sharedCursor)chosenTime=config.sharedCursor;
  let failedHistoryRequests=0,frameRevision=0,baseTimes=[],activePaired=false,activePairReport=null;
  // One owned prefetch per chart revision. Never carry an unverified pair
  // across a selection change or a disposed route.
  let prefetchedPair=null;
  function setFramePending(pending){
   time.style.visibility=pending?"hidden":"";
   scope.setFramePending?.(pending);
  }
  // Frame publication is scoped to the chart that initiated the request.
  // Bounded per-view archive cache; coalesce concurrent requests for one timestamp.
  const exactFrames=new Map(),pendingFrames=new Map();
  function loadExactFrame(stamp){
   if(exactFrames.has(stamp)){const data=exactFrames.get(stamp);exactFrames.delete(stamp);exactFrames.set(stamp,data);return Promise.resolve(data);}
   if(pendingFrames.has(stamp))return pendingFrames.get(stamp);
   const request=Promise.resolve().then(()=>config.frameLoader(stamp)).then(data=>{
    if(!scope.cancelled){exactFrames.set(stamp,data);if(exactFrames.size>48)exactFrames.delete(exactFrames.keys().next().value);}
    return data;
   }).finally(()=>pendingFrames.delete(stamp));
   pendingFrames.set(stamp,request);return request;
  }
  let slider=null;
  const historyError=h("p","rv7-history-error");
  historyError.setAttribute("role","status");
  card.insertBefore(historyError,time);
  const play=h("button","rv7-play","▶ Відтворити архів");
  play.type="button";
  play.setAttribute("aria-pressed","false");
  function stopPlayback(){
   if(timer!==null){clearInterval(timer);timer=null;}
   play.setAttribute("aria-pressed","false");
   play.textContent="▶ Відтворити архів";
   card.classList.remove("is-playing");
  }
  let chartAdapter=null,chartHost=null,zoomReset=null,chartTools=null,exportInfo=null,exportCSV=null;
  scope.energyInterval=config.energyInterval||null;
  scope.highlightInterval=next=>{
   if(scope.cancelled)return false;
   scope.energyInterval=next&&Number.isFinite(next.start)&&Number.isFinite(next.end)&&next.end>next.start?{start:next.start,end:next.end}:null;
   const visible=chartAdapter?.setInterval(scope.energyInterval)===true;
   intervalInfo.hidden=!scope.energyInterval;
   intervalInfo.textContent=scope.energyInterval?"Вибраний інтервал енергії: "+M.uiTime(new Date(scope.energyInterval.start).toISOString())+" — "+M.uiTime(new Date(scope.energyInterval.end).toISOString())+(visible?"":" · поза доступною ділянкою графіка або немає вимірювань"):"";
   return visible;
  };
  function disposeChart(){historyGaps.hidden=true;chartAdapter?.dispose();chartAdapter=null;chartHost=null;zoomReset?.remove();zoomReset=null;chartTools?.remove();chartTools=null;}
  function renderInteractive(present,timestamps){
   if(!root.RakursChart||!root.echarts)return false;
   chartbox.querySelector(".rv7-chart-status")?.remove();
   try{
    if(!chartAdapter){
     chartHost=h("div","rv7-echarts");chartHost.setAttribute("role","img");chartHost.setAttribute("aria-label","Інтерактивний графік потужності та заряду АКБ");
     chartbox.replaceChildren(chartHost);
     chartAdapter=root.RakursChart.create(chartHost,stamp=>{
      if(scope.cancelled||!availableTimes.includes(stamp))return;
      stopPlayback();scope.highlightInterval(null);explicitSelection=true;chosenTime=stamp;config.onCursor?.(stamp);chart();
     },{overlay:overlaySoc});
     if(!chartAdapter){disposeChart();return false;}
     if(root.RakursProductCharts?.chartActions){
      const zoomBy=factor=>{const instance=chartAdapter?.instance(),z=instance?.getOption()?.dataZoom?.[0];if(z){const bounds=root.RakursProductCharts.zoomWindow(z.start,z.end,factor,.1);instance.dispatchAction({type:"dataZoom",...bounds});}};
      chartTools=root.RakursProductCharts.chartActions(chartbox,()=>chartAdapter?.instance(),"rakurs-power",()=>chartAdapter?.resetZoom(),zoomBy,()=>exportCSV?.()||"",null,()=>exportInfo,true);
      chartbox.appendChild(chartTools);
     }else{zoomReset=h("button","rv7-range rv7-reset-zoom","Скинути масштаб");zoomReset.type="button";zoomReset.addEventListener("click",()=>chartAdapter?.resetZoom());ranges.appendChild(zoomReset);}
    }
    if(root.RakursProductCharts?.exportContext){
     const lines=present.map(line=>{
      const scopeLabel=line.id==="generator"?"MASTER · Deye №1":line.id==="soc"?"Deye №1":line.id==="pv1"?"Deye №1":line.id==="pv2"?"Deye №2":line.paired?"спільна сума фізичного пакета":line.common?"спільний інтервал":line.device?.device_key||"джерело не підтверджено";
      return {key:line.id+"-"+line.key,label:line.label+" · "+scopeLabel,device_key:line.id==="generator"||line.id==="soc"||line.id==="pv1"||line.id==="pv2"?line.device?.device_key||scopeLabel:undefined};
     });
     const lo=hasRange?startTime:Date.parse(timestamps[0]),hi=hasRange?endTime:Date.parse(timestamps.at(-1));
     const units=[...(present.some(l=>l.id!=="soc")?["кВт"]:[]),...(present.some(l=>l.id==="soc")?["%"]:[])].join(" / ");
     exportInfo=root.RakursProductCharts.exportContext(lines,units,lo*1000,hi*1000,"overview");
     const fromMicros=us=>Number.isSafeInteger(us)?new Date(Math.floor(us/1000)).toISOString().replace(/Z$/,String(us%1000).padStart(3,"0")+"Z"):null;
     exportCSV=()=>root.RakursProductCharts.seriesCSV(series.filter(l=>!l.diagnostic).map(l=>({label:l.label,key:l.key,device_key:l.device?.device_key,
       points:l.points.map(p=>({observed_at_utc:p.timestamp,value_decimal:p.number,unit:p.unit,quality:p.quality,
        source_kind:l.common?"common_interval_mean":l.paired?"physical_batch_coordinate":"archive_series",
        interval_start_utc:l.common?fromMicros(p.intervalStart):undefined,interval_end_utc:l.common?fromMicros(p.intervalEnd):undefined,
        batch_id:p.batchId,sample_times_utc:p.observedTimes}))})),units);
    }
    chartHost.classList.toggle("has-soc",present.some(l=>l.id==="soc")&&present.some(l=>l.id!=="soc")&&!overlaySoc);
    chartAdapter.update(present,timestamps,chosenTime);
    {const list=chartHost.dataset.gapList||"",tail=Number(chartHost.dataset.tailCount||0)>0,parts=[];
     if(tail)parts.push("Пунктир у кінці ліній — попередні значення останніх 2 хв: пізні записи ще можуть їх уточнити");
     if(list)parts.push("Прогалини зв’язку (на графіку рожеві): "+list);
     historyGaps.hidden=!parts.length;historyGaps.textContent=parts.join(" · ");}
    if(scope.energyInterval)scope.highlightInterval(scope.energyInterval);
    return true;
   }catch(error){
    console.warn("RAKURS: ECharts fallback",error);disposeChart();return false;
   }
  }
  scope.onDispose=()=>{stopPlayback();disposeChart();};scope.pausePlayback=stopPlayback;scope.canAutoRefresh=()=>!scope.cancelled&&!explicitSelection&&timer===null&&!scope.dialogClose&&!scope.historyBusy
   &&!scope.host?.querySelector(".rv7-layout-settings[open],.rv7-custom-period[open]")
   &&!scope.engineeringNode?.querySelector(".rv7-layout-settings[open],.overview-module-settings[open]")
   &&!(document.fullscreenElement&&scope.host?.contains(document.fullscreenElement))
   &&!(scope.host?.contains(document.activeElement)&&document.activeElement?.matches("input,select,textarea,[contenteditable=true]"));
  play.addEventListener("click",()=>{
   if(timer!==null){stopPlayback();return;}
   if(availableTimes.length<2)return;
   play.setAttribute("aria-pressed","true");
   play.textContent="⏸ Пауза";
   card.classList.add("is-playing");
   timer=setInterval(()=>{
    if(scope.cancelled){stopPlayback();return;}
    const i=availableTimes.indexOf(chosenTime);
    chosenTime=availableTimes[(i+1)%availableTimes.length];
    scope.highlightInterval(null);explicitSelection=true;config.onCursor?.(chosenTime);
    chart();
   },playbackSpeed);
  });
  const metadata=[
   ["pv1","PV · Deye №1","pv_power",1,M.SERIES_COLORS.pv1],
   ["pv2","PV · Deye №2","pv_power",2,M.SERIES_COLORS.pv2],
   ["load","Офіс","load_power",0,M.SERIES_COLORS.load],
   ["battery","АКБ","battery_power",0,M.SERIES_COLORS.battery],
   ["grid","Мережа","grid_power",0,M.SERIES_COLORS.grid],
   ["generator","Генератор","generator_power",1,M.SERIES_COLORS.generator],
   ["soc","SOC","battery_soc",0,M.SERIES_COLORS.soc]
  ];
  function activateArchiveCard(stat,line,point){
   const eligible=!!(config.openArchivePoint&&point&&Number.isFinite(point.number)&&!line.common&&!line.paired&&line.device?.device_key);
   if(!eligible){stat.removeAttribute("role");stat.removeAttribute("tabindex");stat.removeAttribute("aria-label");stat.removeAttribute("title");stat.onclick=null;stat.onkeydown=null;return;}
   stat.setAttribute("role","button");stat.tabIndex=0;stat.setAttribute("aria-label","Відкрити в архіві · "+line.label);stat.title="Відкрити в архіві · "+M.uiTime(point.timestamp);
   stat.onclick=()=>config.openArchivePoint(line.key,point.timestamp,line.device.device_key);
   stat.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();stat.click();}};
  }
  function chart(){
   for(const [id,,keys] of profiles)profileBar.querySelector('[data-profile="'+id+'"]').setAttribute("aria-pressed",String(keys.length===views.size&&keys.every(k=>views.has(k))));
   const present=series.filter(line=>!line.diagnostic&&views.has(line.id)&&line.points.length);paintStats(present);
   let timestamps=baseTimes;
   // A cursor inherited from a different signal can be a real sample omitted
   // by this chart's decimation. Preserve its exact time, not a synthetic value.
   if(explicitSelection&&chosenTime&&(hasRange||timestamps.length)){
    const t=Date.parse(chosenTime),lo=hasRange?startTime:Date.parse(timestamps[0]),hi=hasRange?endTime:Date.parse(timestamps.at(-1));
    if(t>=lo&&t<=hi&&!timestamps.includes(chosenTime)){timestamps=[...timestamps,chosenTime].sort();}
   }
   availableTimes=timestamps;
   if(!timestamps.length){
    disposeChart();stopPlayback();
    chartbox.replaceChildren(h("div","rv7-chart-status",
     failedHistoryRequests?"Архів тимчасово недоступний — помилка API":
       "За цей період немає архівних вимірювань"));
    const emptyRestore=h("button","rv7-latest","Останній запис");emptyRestore.type="button";emptyRestore.title="Повернутися до поточних даних";
    emptyRestore.addEventListener("click",()=>{explicitSelection=false;chosenTime=null;config.onCursor?.(null);onRestore?.();if(hasRange){endTime=latest;startTime=endTime-hours*3600000;config.setRange?.(startTime,endTime);day.value=kyivDay(latest);}fetchSeries();});
    control.replaceChildren(emptyRestore);time.textContent="";
    if(explicitSelection&&hasRange)onFrame?.(chosenTime||new Date(endTime).toISOString(),[]);
    else onRestore?.();
    setFramePending(false);
    return;
   }
   if(!chosenTime||!timestamps.includes(chosenTime)){
    // Select the most recent fully populated visible interval for initial
    // display only. Explicit cursor/slider selection still exposes gaps.
    const available=present.filter(line=>line.points.some(p=>Number.isFinite(p.number)));
    chosenTime=!explicitSelection&&available.length?timestamps.findLast(stamp=>available.every(line=>Number.isFinite(exactPoint(line.points,stamp)?.number)))||timestamps.at(-1):timestamps.at(-1);
   }
   const active=present.map(line=>{
    const v=M.historyPoint(line,chosenTime,(points,stamp)=>exactPoint(points,stamp)||priorPoint(points,stamp));
    const stat=h("div","rv7-chart-stat");stat.style.setProperty("--series-color",line.color);
    const label=h("small","",line.label);label.style.color=line.color;
    put(stat,label,metric(cursorValue(v,line,chosenTime)));
    if(["battery","grid"].includes(line.id)){
      const direction=h("span","rv7-cursor-direction",M.uiPowerSign(v?.number,line.id));
      direction.title="Напрямок за знаком значення графіка";stat.appendChild(direction);
    }
    if(config.openArchivePoint && v && !line.common && !line.paired){
      activateArchiveCard(stat,line,v);
    }
    return stat;
   });
   time.replaceChildren(h("div","rv7-chart-date",(explicitSelection?"Архівний кадр · ":"Координата графіка · ")+M.uiTime(chosenTime)),put(h("div","rv7-chart-stats"),...active));
    // In explicit archive mode the cards represent the selected frame, not
    // the independent chart interval means. Plot samples remain unchanged.
    function paintFrameCards(frame){
     present.forEach((line,i)=>{
      const r=frame?(line.id==="battery"?M.overviewReading(frame,"battery_power"):
        line.id==="soc"?frame.reports.battery_soc.reading:source(frame,line.id)):null;
      const stat=active[i],value=stat.querySelector("strong");
      if(value)value.replaceWith(metric(M.uiReading(r)));
      const direction=stat.querySelector(".rv7-cursor-direction");
      if(direction)direction.textContent=frame&&r?.valid?operationalFlow(frame,line.id==="battery"?"battery_power":"grid_power"):"";
      activateArchiveCard(stat,line,null);
      if(r?.valid){
       const stamps=r.sample_times_utc||[r.observed_at_utc].filter(Boolean);
       stat.title=stamps.length?"Час джерела: "+stamps.map(M.uiTime).join(" / "):"Час джерела невідомий";
       if(!line.common&&!line.paired&&line.device?.device_key&&r.observed_at_utc&&r.device_key===line.device.device_key)
        activateArchiveCard(stat,line,{number:r.number,timestamp:r.observed_at_utc});
      }
     });
    }
   const finishFrame=frame=>{paintFrameCards(frame);setFramePending(false);};
   const frameToken=++frameRevision,selectedStamp=chosenTime;
   if(explicitSelection&&typeof onFrame==="function"){
    // Keep strict plot coordinates exact. A typed minute may also select
    // the exact completion timestamp of a verified packet in that report.
    const priorPair=activePaired?M.archivePairAt(activePairReport,selectedStamp,"prior"):null;
    const pairContext={requested:typeof config.pairedHistoryLoader==="function",strict:activePaired,
      pair:activePaired?(M.archivePairAt(activePairReport,selectedStamp)||
       (priorPair&&M.historyMicros(priorPair.lastAt)===M.historyMicros(selectedStamp)?priorPair:null)):null};
    // Never publish a provisional archive frame (or relabel the live frame)
    // while either of the two authoritative reads is still pending.
    if(typeof config.frameLoader==="function"){
     setFramePending(true);
     const cancelled=()=>scope.cancelled||frameToken!==frameRevision||selectedStamp!==chosenTime;
     const pairRequest=pairContext.requested&&!pairContext.strict?
      (prefetchedPair?.stamp===selectedStamp?prefetchedPair.promise:
       M.loadArchivePair(config.pairedHistoryLoader,selectedStamp,cancelled).catch(()=>null)):
      Promise.resolve(pairContext.pair);
     Promise.all([loadExactFrame(selectedStamp).catch(()=>null),pairRequest]).then(([result,pair])=>{
      if(cancelled())return;
      const context={...pairContext,pair};
      if(!result){finishFrame(onFrame(selectedStamp,[],false,context));historyError.textContent="Архівний кадр недоступний. Показано лише підтверджені дані.";return;}
      const exact=series.filter(l=>l.device).map(l=>{const d=(result.devices||[]).find(d=>d.device_key===l.device?.device_key),r=d?.values?.[l.key];const tracker=/^pv[12]_(power|voltage|current)$|^generator_|^grid_l[123]_voltage$|^bms_/.test(l.key);const points=result.frame_mode==='prior'?M.normalizeHistory(r?[r]:[]):r?M.normalizeHistory([r]):l.paired?[]:l.points;return {...l,points:tracker?points.map(p=>({...p,tracker_verified:r?.archive_evidence_state==="recorded"&&r?.ingest_source==="rakurs_verified_decoder"&&r?.quality==="good"&&Number.isSafeInteger(r.cursor_lag_us)&&r.cursor_lag_us>=0&&r.cursor_lag_us<=90000000})):points};});
      // Preserve exact retained register evidence for the independent AC
      // output reports. Never promote an unsigned report to a verified direction.
      const outputs=(result.devices||[]).flatMap(d=>{
       const r=d.values?.output_power,stamp=M.historyMicros(r?.observed_at_utc),cursor=M.historyMicros(selectedStamp);
       if(!r)return [];
       const verified=result.data_source==="mysql"&&result.frame_mode==="prior"&&
        M.historyMicros(result.at)===cursor&&r.signal_key==="output_power"&&
        ["кВт","kW","Вт","W"].includes(r.unit)&&r.archive_evidence_state==="recorded"&&
        r.ingest_source==="rakurs_verified_decoder"&&r.quality==="good"&&
        Number.isSafeInteger(stamp)&&Number.isSafeInteger(cursor)&&
        Number.isSafeInteger(r.cursor_lag_us)&&cursor-stamp===r.cursor_lag_us&&
        r.cursor_lag_us>=0&&r.cursor_lag_us<=90000000;
       return [{device:d,key:"output_power",points:M.normalizeHistory([r]).map(p=>({...p,tracker_verified:verified}))}];
      });
      finishFrame(onFrame(selectedStamp,[...exact,...outputs],false,context));
     }).catch(()=>{if(!scope.cancelled&&frameToken===frameRevision){finishFrame(onFrame(selectedStamp,[],false,pairContext));historyError.textContent="Архівний кадр недоступний. Показано лише підтверджені дані.";}});
    }else finishFrame(onFrame(selectedStamp,series.filter(l=>!l.common&&!l.paired),false,pairContext));
   }else if(!explicitSelection){onRestore?.();setFramePending(false);}
   function select(index){
    scope.highlightInterval(null);explicitSelection=true;
    chosenTime=timestamps[Math.max(0,Math.min(timestamps.length-1,index))];config.onCursor?.(chosenTime);
    chart();
   }
   if(!renderInteractive(present,timestamps)){
    // Build the legacy SVG only on demand; ECharts does not need its geometry.
   const layer=s("svg",{viewBox:"0 0 480 180",class:"rv7-chart",
    role:"img","aria-label":"Архівний графік"});
   const strip=s("svg",{viewBox:"0 0 480 104",class:"rv7-chart rv7-soc-strip",role:"img","aria-label":"Заряд АКБ, %"});
   for(const y of [12,47,82])strip.appendChild(s("line",{x1:42,x2:440,y1:y,y2:y,class:"rv7-chart-gridline"}));
   for(const y of [12,81.5,151])layer.appendChild(s("line",{
    x1:42,y1:y,x2:440,y2:y,class:"rv7-chart-gridline"}));
   if(!present.length)layer.appendChild(s("text",{x:241,y:85,"text-anchor":"middle",class:"rv7-axis"},"Оберіть показники в легенді"));
   const plotNumber=(p,line)=>!Number.isFinite(p?.number)?null:line.id==="soc"?p.number:["W","Вт"].includes(p.unit)?p.number/1000:p.number;
   const nums=present.filter(line=>line.id!=="soc").flatMap(line=>line.points.map(p=>plotNumber(p,line)).filter(Number.isFinite));
   const lo=Math.min(0,...nums),hi=Math.max(0,...nums),delta=Math.max(1,hi-lo);
   const first=Date.parse(timestamps[0]),last=Date.parse(timestamps.at(-1));
   const x=t=>first===last?241:42+(Date.parse(t)-first)/(last-first)*398;
   const y=n=>151-(n-lo)/delta*139;
   const socY=n=>82-n/100*70;
   for(const frac of [0,.5,1]){
    const val=lo+delta*frac;
    if(nums.length)layer.appendChild(s("text",{x:35,y:y(val)+3,"text-anchor":"end",class:"rv7-axis"},M.pretty(val,1)));
    if(present.some(line=>line.id==="soc"))strip.appendChild(s("text",{x:35,"text-anchor":"end",y:socY(frac*100)+3,class:"rv7-axis"},Math.round(frac*100)+"%"));
   }
   for(const frac of first===last?[.5]:[0,.33,.67,1]){
    const stamp=new Date(first+(last-first)*frac);
    const label=last-first>86400000?stamp.toLocaleString("uk-UA",{timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"}):stamp.toLocaleTimeString("uk-UA",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit"});
    layer.appendChild(s("text",{x:42+398*frac,y:174,"text-anchor":frac===0?"start":frac===1?"end":"middle",class:"rv7-axis"},label));
   }
   for(const line of present){
    const plot=line.id==="soc"?strip:layer;
    let d="";
    const intervals=line.points.slice(1).map((p,i)=>Date.parse(p.timestamp)-Date.parse(line.points[i].timestamp)).filter(n=>n>0).sort((a,b)=>a-b);
    const cadence=intervals.length?intervals[Math.floor((intervals.length-1)/2)]:0;
    const gapLimit=line.paired?25000:Math.max(1200000,3*cadence);
    for(const [i,p] of line.points.entries()){
     const n=plotNumber(p,line);if(n===null)continue;
     const gap=i&&(plotNumber(line.points[i-1],line)===null||Date.parse(p.timestamp)-Date.parse(line.points[i-1].timestamp)>gapLimit);
     d+=(i&&!gap?" L":" M")+x(p.timestamp).toFixed(1)+" "+(line.id==="soc"?socY(n):y(n)).toFixed(1);
    }
    plot.appendChild(s("path",{d,stroke:line.color,class:"rv7-chart-line"+(line.id==="soc"?" rv7-chart-soc":""),"data-series":line.id}));
    for(const [i,p] of line.points.entries()){
     const stamp=Date.parse(p.timestamp);
     const n=plotNumber(p,line);if(n===null)continue;
     const isolatedBefore=i===0||plotNumber(line.points[i-1],line)===null||stamp-Date.parse(line.points[i-1].timestamp)>gapLimit;
     const isolatedAfter=i===line.points.length-1||plotNumber(line.points[i+1],line)===null||Date.parse(line.points[i+1].timestamp)-stamp>gapLimit;
     if(isolatedBefore&&isolatedAfter)plot.appendChild(s("circle",{cx:x(p.timestamp),cy:line.id==="soc"?socY(n):y(n),r:3,fill:line.color}));
    }
   }
   const cursor=x(chosenTime);
   layer.appendChild(s("line",{x1:cursor,y1:9,x2:cursor,y2:154,
    class:"rv7-chart-cursor"}));
   strip.appendChild(s("line",{x1:cursor,x2:cursor,y1:9,y2:84,class:"rv7-chart-cursor"}));
   for(const line of present){const p=exactPoint(line.points,chosenTime),n=plotNumber(p,line);if(n!==null)(line.id==="soc"?strip:layer).appendChild(s("circle",{cx:x(p.timestamp),cy:line.id==="soc"?socY(n):y(n),r:3.5,fill:line.color,class:"rv7-chart-selection"}));}
   function addHit(plot,height){
   const hit=s("rect",{x:0,y:0,width:480,height,class:"rv7-chart-hit"});
   hit.addEventListener("click",e=>{
    stopPlayback();
    const matrix=plot.getScreenCTM();
    if(!matrix)return;
    const point=plot.createSVGPoint();point.x=e.clientX;point.y=e.clientY;
    const local=point.matrixTransform(matrix.inverse());
    const target=first+Math.max(0,Math.min(1,(local.x-42)/398))*(last-first);
    let best=0;for(let i=1;i<timestamps.length;i++)if(Math.abs(Date.parse(timestamps[i])-target)<Math.abs(Date.parse(timestamps[best])-target))best=i;
    select(best);
   });
   plot.appendChild(hit);
   }
   {
    for(const old of chartbox.querySelectorAll("svg.rv7-chart")){chartSizeObserver?.unobserve(old);observedCharts.delete(old);}
    addHit(layer,180);chartbox.replaceChildren(fitChart(layer));
    if(present.some(line=>line.id==="soc")){addHit(strip,104);chartbox.append(h("strong","rv7-strip-label","Заряд АКБ, %"),fitChart(strip));}
   }
   }
   if(!slider){
    slider=h("input");slider.type="range";slider.min="0";
    slider.setAttribute("aria-label","Час архівного запису");
    slider.addEventListener("input",()=>{scope.highlightInterval(null);explicitSelection=true;stopPlayback();chosenTime=availableTimes[Number(slider.value)];config.onCursor?.(chosenTime);chart();});
   }
   slider.max=String(timestamps.length-1);slider.value=String(timestamps.indexOf(chosenTime));
   const row=h("label");
   put(row,h("span","","Час архіву"),
    h("span","",timestamps.length+" позицій"));
   const restore=h("button","rv7-latest","Останній запис");restore.type="button";restore.title="Повернутися до поточних даних";
   restore.addEventListener("click",()=>{stopPlayback();explicitSelection=false;config.onCursor?.(null);onRestore?.();if(hasRange&&endTime!==latest){endTime=latest;startTime=endTime-hours*3600000;config.setRange?.(startTime,endTime);day.value=kyivDay(latest);chosenTime=null;fetchSeries();}else{chosenTime=null;chart();}});
   if(!control.contains(slider)){
    const step=(name,glyph,index)=>{const b=h("button","rv7-range rv7-time-step",glyph);b.type="button";b.setAttribute("aria-label",name);b.title=name;b.onclick=()=>{stopPlayback();select(index());};return b;};
    const nav=put(h("div","rv7-time-navigation"),step("Перший запис","⏮",()=>0),step("Попередній запис","◀",()=>availableTimes.indexOf(chosenTime)-1),slider,step("Наступний запис","▶",()=>availableTimes.indexOf(chosenTime)+1),step("Остання координата","⏭",()=>availableTimes.length-1));
    control.replaceChildren(row,nav,put(h("div","rv7-playback-actions"),play,restore));
   }
   else control.querySelector("label").replaceChildren(...Array.from(row.childNodes));
  }
  async function fetchSeries(seekObserved=false,rolling=null){
   // Background rolling-window updates must not clear the currently
   // confirmed chart, controls, range or selected frame.
   const preserve=!!rolling;
   const readStart=rolling?.start??startTime,readEnd=rolling?.end??endTime;
   const current=++revision,ownerFrame=++frameRevision;
   scope.historyBusy=true;
   if(!preserve){activePaired=false;activePairReport=null;}
   prefetchedPair=null;
   if(explicitSelection)setFramePending(true);
   else setFramePending(false);
   // Run bounded point reads concurrently with the chart-range read. On a
   // typed minute the original cutoff must stay intact until pair validation.
   const requested=seekObserved?M.historyStamp(new Date(endTime).toISOString()):null;
   const pointStamp=requested||(explicitSelection?chosenTime:null);
   const owned=()=>scope.cancelled||current!==revision||(preserve&&(explicitSelection||frameRevision!==ownerFrame));
   const pairedMode=hasRange&&readEnd-readStart<=600000&&typeof config.pairedHistoryLoader==="function";
   const rawRead=pointStamp&&typeof config.frameLoader==="function"?loadExactFrame(pointStamp).catch(()=>null):Promise.resolve(null);
   const pairRead=pointStamp&&!pairedMode&&typeof config.pairedHistoryLoader==="function"?
    M.loadArchivePair(config.pairedHistoryLoader,pointStamp,owned).catch(()=>null):Promise.resolve(null);
   if(pointStamp&&!pairedMode){
    prefetchedPair={stamp:pointStamp,promise:pairRead};
    pairRead.then(pair=>{if(!pair&&prefetchedPair?.promise===pairRead)prefetchedPair=null;});
   }
   // Preload the definitive cutoff as soon as the packet lookup resolves.
   // The chart will join this same per-view promise rather than read twice.
   if(seekObserved&&!pairedMode)pairRead.then(pair=>{
    if(owned()||!pair||typeof config.frameLoader!=="function")return;
    const stamp=M.historyStamp(pair.lastAt);
    if(stamp&&M.historyMicros(stamp)<=M.historyMicros(requested))loadExactFrame(stamp).catch(()=>{});
   });
   if(!preserve){
    stopPlayback();disposeChart();
    chartbox.replaceChildren(h("div","rv7-chart-status","Завантаження архіву…"));
    failedHistoryRequests=0;historyError.textContent="";
    legend.replaceChildren();time.textContent="";control.replaceChildren();
   }
   if(typeof config.historyLoader!=="function"){
    chartbox.replaceChildren(h("div","rv7-chart-status",
     "Історія доступна після підключення до архіву MySQL"));
    scope.historyBusy=false;
    if(explicitSelection)onFrame?.(chosenTime||requested||new Date(endTime).toISOString(),[]);
    else onRestore?.();
    setFramePending(false);return;
   }
   const commonIds=new Set(["load","battery","grid"]);
   const planned=metadata.map(([id,label,key,slot,color])=>({
    id,label,key,color,common:commonIds.has(id),
    device:commonIds.has(id)?null:slot?snap.devices.find(x=>Number(x.slot_no)===slot):snap.sharedDevice
   }));
   // Raw branch measurements enter only the independent archive frame.
   for(const d of snap.devices)for(const [id,label,key,,color] of metadata.filter(item=>commonIds.has(item[0])))
     planned.push({id:id+"-raw-"+d.device_key,label,key,color,device:d,diagnostic:true,frameOnly:true});
   if(config.pvTopology)for(const d of snap.devices)for(const n of [1,2])for(const field of ["power","voltage","current"]){const key="pv"+n+"_"+field;planned.push({id:key+"-"+d.device_key,label:key,key,device:d,diagnostic:true,frameOnly:true});}
   for(const d of snap.devices)for(const [key] of GEN_FIELDS)planned.push({id:key+"-"+d.device_key,label:key,key,device:d,diagnostic:true,frameOnly:true});
   const master=snap.devices.find(d=>Number(d.slot_no)===1);
   if(master)for(const key of ["grid_l1_voltage","grid_l2_voltage","grid_l3_voltage","bms_soc","bms_voltage","bms_current","bms_temperature"])planned.push({id:key+"-"+master.device_key,label:key,key,device:master,diagnostic:true,frameOnly:true});
   const other=snap.devices.find(d=>d.device_key!==snap.sharedDevice?.device_key);
   if(other)planned.push({id:"soc-other",label:"SOC",key:"battery_soc",color:"var(--v7-soc)",device:other,diagnostic:true});
   if(hasRange&&!preserve){
    periodLabel.textContent=kyivDay(endTime-hours*3600000)+" — "+kyivDay(endTime);
    editor?.syncRange?.(startTime,endTime);
   }
   let paired=null,pairedFailed=false;
   if(pairedMode){try{paired=await M.loadPairedHistory(config.pairedHistoryLoader,readStart,readEnd,owned);}catch(_error){pairedFailed=true;}}
   if(owned()){if(!scope.cancelled&&current===revision)scope.historyBusy=false;return;}
   const usePaired=pairedMode;
   let historyGrid="utc5";
   const commonRequest=usePaired||!hasRange||!planned.some(item=>!item.frameOnly)?null:Promise.resolve().then(()=>{
    if(!hasRange||typeof config.commonHistoryLoader!=="function")throw Error("Common history unavailable");
    const progressText=(done,total)=>{const progress=chartbox.querySelector(".rv7-chart-status");if(!scope.cancelled&&current===revision&&progress)progress.textContent="Завантаження архіву… "+done+" / "+total;};
    const load=grid=>M.loadAlignedHistory(config.commonHistoryLoader,readStart,readEnd,owned,progressText,2,grid);
    // Windows up to 24 h use one-minute buckets; any failure falls back to the cached 5-minute grid.
    // The grid that was really shown is remembered so a silent fallback is never invisible.
    if(readEnd-readStart>86400000){historyGrid="utc5";return load("utc5");}
    return load("utc1").then(result=>{historyGrid="utc1";return result;},error=>{if(owned())throw error;historyGrid="utc5-fallback";return load("utc5");});
   });
   const got=await Promise.allSettled(planned.map(async item=>{
    if(usePaired){
     if(pairedFailed)throw Error("Paired history unavailable");
     if(item.frameOnly)return {points:[],truncated:false};
     return {points:paired.series[item.id]||[],truncated:false,resolution:"physical_batch_v1"};
    }
    if(hasRange&&!item.frameOnly)return {points:(await commonRequest)[item.id]||[],truncated:false,resolution:"common_bucket_mean"};
    if(item.id==="generator")return {points:[],truncated:false};
    if(item.frameOnly||!item.device?.device_key)return {points:[],truncated:false};
    if(typeof config.commonHistoryLoader==="function")throw Error("Shared history range unavailable");
    const r=hasRange?await config.historyRangeLoader(item.device.device_key,item.key,new Date(readStart).toISOString(),new Date(readEnd).toISOString().replace(/Z$/,"999Z")):await config.historyLoader(item.device.device_key,item.key,hours);
    const unit=M.read(item.device.values,item.key,item.device).unit||(item.id==="soc"?"%":"кВт");
    return {points:M.normalizeHistory((r?.points||[]).map(p=>({...p,unit:p.unit||unit}))),truncated:!!r?.truncated,resolution:r?.resolution,sampleCount:r?.sample_count};
   }));
   if(owned()){if(!scope.cancelled&&current===revision)scope.historyBusy=false;return;}
   scope.historyBusy=false;
   const failures=got.filter(item=>item.status==="rejected").length;
   if(preserve&&(failures||!got.some((r,i)=>!planned[i].diagnostic&&r.status==="fulfilled"&&r.value.points.some(p=>Number.isFinite(p.number))))){
    historyError.textContent="Не вдалося оновити графік. Збережено попередній підтверджений період.";
    return;
   }
   if(preserve){
    startTime=readStart;endTime=readEnd;chosenTime=null;
    config.rememberRange?.(startTime,endTime);
    day.value=kyivDay(endTime);
    periodLabel.textContent=kyivDay(startTime)+" — "+kyivDay(endTime);
    editor?.syncRange?.(startTime,endTime);
    legend.replaceChildren();
   }
   activePaired=usePaired;activePairReport=paired;
   historyNote.dataset.historyMode=usePaired?"physical_batch_v1":hasRange?"common_bucket_mean":"independent_archive";
   historyNote.textContent="Час за Києвом · SOC та генератор — Deye №1"+(hasRange&&!usePaired?" · крок "+(historyGrid==="utc1"?"1 хв":historyGrid==="utc5-fallback"?"5 хв (хвилинний архів недоступний)":"5 хв"):"");
   historyNote.dataset.historyGrid=historyGrid;
   historyGridWarn.hidden=historyGrid!=="utc5-fallback"||!hasRange||usePaired;
   historyGridWarn.textContent=historyGridWarn.hidden?"":"Хвилинний архів тимчасово недоступний — показано крок 5 хв.";
   failedHistoryRequests=failures;
   historyError.textContent=failedHistoryRequests ?
    "Не вдалося прочитати частину архіву ("+failedHistoryRequests+"). Повторіть запит.":"";
   if(usePaired&&paired?.excluded)historyError.textContent+=(historyError.textContent?" · ":"")+"Неповних пакетів: "+paired.excluded+". Значення не підставляються.";
   if(!usePaired&&got.some((item,i)=>planned[i].common&&item.status==="rejected"))historyError.textContent+=" · Спільна історія недоступна. Звіти одного Deye не підставляються.";
   if(got.some(item=>item.status==="fulfilled"&&item.value.truncated))historyError.textContent+=(historyError.textContent?" · ":"")+"Ліміт записів. Для повної деталізації виберіть коротший період.";
   if(got.some(item=>item.status==="fulfilled"&&item.value.resolution==="extrema"))historyError.textContent+=(historyError.textContent?" · ":"")+"Огляд піків за весь період. Для точних записів відкрийте архів.";
   series=planned.map((item,i)=>({...item,
    common:!usePaired&&hasRange&&!item.frameOnly,paired:usePaired&&!item.frameOnly,
    points:got[i].status==="fulfilled"?got[i].value.points:[],resolution:got[i].status==="fulfilled"?got[i].value.resolution:null}));
   if(hasRange&&!usePaired&&!failedHistoryRequests){
    const coverage=series.filter(line=>!line.diagnostic).map(line=>({label:line.label,report:M.intervalCoverage(line.points,startTime,endTime)})).filter(x=>x.report);
    if(coverage.length){
     const missing=coverage.filter(x=>x.report.missing_seconds>0).map(x=>x.label+": "+M.pretty(x.report.missing_seconds/60,2)+" хв");
     const tail=Math.max(...coverage.map(x=>x.report.unreturned_seconds));
     historyNote.textContent+=" · "+(missing.length?"Інтервали без придатних значень: "+missing.join("; "):"У повернутих інтервалах пропусків немає")+(tail>0?" · Не повернуто після межі архіву: "+M.pretty(tail/60,2)+" хв (не зараховано до пропусків).":".");
    }
   }
   baseTimes=Array.from(new Set(series.filter(line=>!line.diagnostic).flatMap(line=>line.points.map(p=>p.timestamp)))).sort();
   // A typed archive minute is a lookup of observed records, not of the
   // synthetic midpoints used to plot common power interval estimates.
   if(seekObserved){
    const observed=series.filter(line=>!line.diagnostic&&!line.common).flatMap(line=>line.points)
      .filter(p=>Number.isFinite(p.number)&&Date.parse(p.timestamp)<=endTime)
      .map(p=>p.timestamp).sort();
    chosenTime=observed.at(-1)||requested;
    if(typeof config.frameLoader==="function"){
     try{
      const frame=await rawRead;
      if(scope.cancelled||current!==revision)return;
      if(!frame)throw Error("Exact minute lookup unavailable");
      const stamps=(frame.devices||[]).flatMap(d=>Object.values(d.values||{}))
        .filter(v=>v.value_decimal!==null&&v.value_decimal!==undefined&&Number.isFinite(Number(v.value_decimal)))
        .map(v=>M.historyStamp(v.observed_at_utc)).filter(t=>t&&t<=requested).sort();
      chosenTime=stamps.at(-1)||requested;
     }catch(_error){if(scope.cancelled||current!==revision)return;}
    }
    // A minute selection represents the latest completed physical batch at
    // or before the requested cutoff, not the newest individual field time.
    // A wide batch may finish after both core inverter reads (BMS/extra
    // frames). Truncating the cursor to a core reading cuts that same batch
    // at the right boundary and removes every paired KPI on re-entry.
    if(typeof config.pairedHistoryLoader==="function"){
     try{
      const pair=usePaired?M.archivePairAt(paired,requested,"prior"):await pairRead;
      if(owned())return;
      const completed=M.historyStamp(pair?.lastAt);
      if(completed&&M.historyMicros(completed)<=M.historyMicros(requested)){
       chosenTime=completed;
       if(!usePaired)prefetchedPair={stamp:completed,promise:Promise.resolve(pair)};
      }
     }catch(_error){if(scope.cancelled||current!==revision)return;}
    }
    // Without a verified pair retain the observed/raw cursor only. No
    // estimated bucket midpoint or fabricated synchronized values.
    if(!baseTimes.includes(chosenTime))baseTimes=[...baseTimes,chosenTime].sort();
    // Persist the resolved archive instant, not a synthetic chart coordinate.
    config.onCursor?.(chosenTime);
   }
   for(const line of series.filter(item=>!item.diagnostic)){
    const button=h("button","rv7-series-button");button.type="button";button.dataset.series=line.id;button.style.setProperty("--series-color",line.color);
    button.setAttribute("aria-pressed",String(views.has(line.id)));
    const circle=h("span","rv7-series-dot");
    circle.style.setProperty("--series-color",line.color);
    put(button,circle,h("span","",line.label));
    button.addEventListener("click",()=>{
     if(views.has(line.id))views.delete(line.id);else views.add(line.id);savePreferences();
     button.setAttribute("aria-pressed",String(views.has(line.id)));
     chart();
    });
    legend.appendChild(button);
   }
   // Mockup legend: the two non-series line styles of the chart are named next to the series.
   for(const [kind,label] of [["gap","прогалина зв’язку"],["tail","попередній хвіст (поточна хвилина)"]]){
    const key=h("span","rv7-series-key");key.dataset.key=kind;
    put(key,h("i","rv7-series-key-mark"),h("span","",label));
    legend.appendChild(key);
   }
   chart();
  }
  scope.refreshHistory=next=>{
   snap=next;
   const at=Date.parse(next.updated_at_utc);
   if(!hasRange||!Number.isFinite(at)||at<latest)return;
   latest=at;day.max=kyivDay(latest);
   // Five-minute aligned history is not re-read on each 30-second live
   // snapshot. Refresh after 5 minutes of new data or a previous failure.
   if(latest-endTime>=300000||failedHistoryRequests||historyError.textContent.startsWith("Не вдалося оновити графік"))
    fetchSeries(false,{start:latest-hours*3600000,end:latest});
  };
  scope.seekMinute=at=>{if(!hasRange||!Number.isFinite(at)||at>latest+59999)return false;stopPlayback();endTime=Math.min(at,latest);startTime=endTime-hours*3600000;config.setRange?.(startTime,endTime);config.onCursor?.(null);day.value=kyivDay(endTime);chosenTime=null;explicitSelection=true;fetchSeries(true);return true;};
  function drawRanges(){
   ranges.replaceChildren();
   for(const [value,label] of [[1,"1 год"],[3,"3 год"],[6,"6 год"],[12,"12 год"],[24,"24 год"],[72,"3 дні"],[168,"7 днів"]]){
    const button=h("button","rv7-range",label);
    button.type="button";button.setAttribute("aria-pressed",String(hours===value));
    button.addEventListener("click",()=>{
     stopPlayback();hours=value;startTime=endTime-hours*3600000;if(hasRange)config.setRange?.(startTime,endTime);config.onCursor?.(null);savePreferences();chosenTime=null;explicitSelection=hasRange&&endTime!==latest;
     if(!explicitSelection&&typeof onRestore==="function")onRestore();
     drawRanges();fetchSeries();
    });
    ranges.appendChild(button);
   }
   ranges.appendChild(socMode);
   if(zoomReset)ranges.appendChild(zoomReset);
  }
  drawRanges();fetchSeries();
 }
 // Freshness of the header strip. The page learns about new polls only on its own refresh
 // (app.js, every PAGE_REFRESH_MS), so data that was fresh when fetched ages past the poll
 // interval before the next refresh. Stale only when it is older than the slower of the poll
 // interval and FRESH_DATA_MS, plus one page refresh. The newest known stamp wins: the
 // collector's last success or the overview frame, whichever is later.
 const FRESH_DATA_MS=30000,PAGE_REFRESH_MS=30000;
 function utcMs(value){
  if(value===null||value===undefined||value==="")return NaN;
  const text=String(value).replace(" ","T");
  return Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(text)?text:text+"Z");
 }
 function freshnessVerdict({collector,snapshot,nowMs}={}){
  const collectorMs=utcMs(collector?.last_success_utc);
  // The overview frame keeps its own stamp; an old frame is simply judged stale by its age.
  const liveMs=snapshot?utcMs(snapshot.updated_at_utc):NaN;
  const known=[collectorMs,liveMs].filter(Number.isFinite);
  const stampMs=known.length?Math.max(...known):NaN;
  const intervalMs=Number(collector?.interval_seconds)>0?Number(collector.interval_seconds)*1000:0;
  const limitMs=Math.max(FRESH_DATA_MS,intervalMs)+PAGE_REFRESH_MS;
  const now=Number.isFinite(nowMs)?nowMs:Date.now();
  const ageMs=Number.isFinite(stampMs)?Math.max(0,now-stampMs):NaN;
  return {stampMs,ageMs,limitMs,fresh:Number.isFinite(ageMs)&&ageMs<=limitMs};
 }
 function render(host,config={}){
  if(!M)throw Error("RakursV7Model not loaded");
  const last=handlers.get(host);
  if(last)disposeScope(last);
  const scope={cancelled:false,dialogClose:null,config,host};handlers.set(host,scope);
  activeScopes.add(scope);
  config={...config};scope.config=config;
  let snap=M.snapshot(config);
  const app=h("div","rv7"+(motionEnabled?"":" rv7-motion-paused"));
  app.setAttribute("aria-label","Енергосистема Rakurs V7");
  const top=h("header","rv7-top"),heading=h("div","rv7-heading");
  const copy=h("div");
  put(copy,h("h2","rv7-title","Огляд енергосистеми"),
   h("span","rv7-subtitle","Два паралельні інвертори"));
  put(heading,copy);
  const statuses=h("div","rv7-status");
  statuses.appendChild(h("span","rv7-pill is-"+snap.data_state,
   snap.data_state==="archive"?"◷ Архів":
    snap.data_state==="live"?(snap.system_verified?"● Онлайн":"● Онлайн · частково"):"○ Немає даних"));
  const evidence=M.telemetryState(snap);
  const linkState=h("span","rv7-pill rv7-collector-state",evidence.link);
  paintStatus(statuses.firstChild,snap);
  statuses.appendChild(linkState);
  const statusDate=h("span","rv7-pill rv7-status-date",snap.updated_at_utc?M.uiTime(snap.updated_at_utc):"");
  statuses.appendChild(statusDate);
  // Mockup item 6: one strip — freshness state, age and clock, polling state, poll error share.
  // The verdict comes from freshnessVerdict(): newest of the collector's last success and the
  // live frame, judged against the poll interval plus the page's own 30 s refresh cycle.
  const freshness=h("span","rv7-pill rv7-freshness");freshness.setAttribute("role","status");
  const freshState=h("span","rv7-freshness-state"),freshAge=h("span","rv7-freshness-age"),freshPoll=h("span","rv7-freshness-poll"),freshErrors=h("span","rv7-freshness-errors");
  put(freshness,freshState,freshAge,freshPoll,freshErrors);
  const freshClock=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
  const ageWords=ms=>{const sec=Math.max(0,Math.round(ms/1000));return sec<90?sec+" с тому":sec<5400?Math.round(sec/60)+" хв тому":Math.round(sec/3600)+" год тому";};
  const paintFreshness=()=>{
   const verdict=freshnessVerdict({collector:config.status?.collector,snapshot:snap,nowMs:Date.now()});
   const stamp=verdict.stampMs;
   const share=config.status?.collector?.poll_error_1h;
   const hasShare=!!share&&Number.isFinite(Number(share.share_pct));
   if(Number.isFinite(stamp)){
    const age=verdict.ageMs,fresh=verdict.fresh;
    freshness.dataset.fresh=String(fresh);freshness.dataset.limitSeconds=String(Math.round(verdict.limitMs/1000));
    freshState.textContent=fresh?"Дані свіжі":"Дані застаріли";
    freshAge.textContent="оновлено "+ageWords(age)+" · "+freshClock.format(new Date(stamp));freshAge.hidden=false;
   }else{
    delete freshness.dataset.fresh;freshState.textContent="Немає свіжих даних";freshAge.textContent="";freshAge.hidden=true;
   }
   freshPoll.textContent=config.status?.collector?.enabled===false?"Опитування вимкнено":"Опитування активне";
   freshErrors.textContent=hasShare?"Помилок за годину "+M.uiNumber(Number(share.share_pct),2)+" %":"";freshErrors.hidden=!hasShare;
   freshness.hidden=!Number.isFinite(stamp)&&!hasShare;
   const limitNote=Number.isFinite(stamp)?"Свіжі — останнє успішне опитування не старше "+Math.round(verdict.limitMs/1000)+" с (інтервал опитування плюс оновлення сторінки що 30 с).":"";
   freshness.title=[share?"Запитів за останню годину: "+share.requests+"; невдалих: "+share.failed+". Невдалий запит — таймаут або відмова шлюзу, дані з нього не отримано.":"",limitNote].filter(Boolean).join(" ");
  };
  paintFreshness();scope.ageTimer=root.setInterval(paintFreshness,5000);scope.paintFreshness=paintFreshness;
  statuses.appendChild(freshness);
  if(config.status?.collector?.enabled===false){linkState.classList.add("is-polling-off");linkState.textContent="Опитування вимкнено";}
  put(top,heading,statuses);app.appendChild(top);
  const layout=h("div","rv7-layout");app.appendChild(layout);
  {
   const shell=h("div","rv7-shell"),leftColumn=h("div","rv7-overview-left");
   const diagramCard=h("section","rv7-card rv7-diagram-card");
   const dh=h("div","rv7-card-head");
   const headActions=h("div","rv7-flow-head-actions");
   const full=h("button","rv7-range rv7-board-fullscreen","На весь екран");
   full.type="button";full.onclick=async()=>{try{if(document.fullscreenElement===diagramCard)await document.exitFullscreen();else await diagramCard.requestFullscreen();}catch(_error){full.title="Повноекранний режим недоступний";}};
   const fullscreenChange=()=>{const active=document.fullscreenElement===diagramCard;full.textContent=active?"Вийти з повного екрана":"На весь екран";full.setAttribute("aria-pressed",String(active));};
   diagramCard.addEventListener("fullscreenchange",fullscreenChange);
   fullscreenChange();
   const motion=h("button","rv7-motion-toggle",motionEnabled?"Пауза руху":"Увімкнути рух");
   motion.type="button";motion.setAttribute("aria-pressed",String(motionEnabled));
   motion.setAttribute("aria-label","Анімація енергопотоків");
   motion.addEventListener("click",()=>{motionEnabled=!motionEnabled;savePreferences();app.classList.toggle("rv7-motion-paused",!motionEnabled);motion.setAttribute("aria-pressed",String(motionEnabled));motion.textContent=motionEnabled?"Пауза руху":"Увімкнути рух";syncMotion();});
   const frameCaption=frame=> (frame.data_state==="live"?"Поточні дані":frame.data_state==="archive"?"Останній збережений кадр":"Немає кадру")+(frame.updated_at_utc?" · "+M.uiTime(frame.updated_at_utc):"");
    const frameMeta=h("span","rv7-card-meta",frameCaption(snap));
   const stylePicker=h("div","rv7-scene-picker");stylePicker.setAttribute("role","group");stylePicker.setAttribute("aria-label","Стиль енергосхеми");
   const styleButtons=[];
   for(const [value,label] of [["standard","Основний"],["holo","Голограма"],["deye","Екран Deye"]]){
    const btn=h("button","rv7-range",label);btn.type="button";btn.setAttribute("aria-pressed",String(sceneMode===value));
    btn.addEventListener("click",()=>{sceneMode=value;savePreferences();for(const [key,control] of styleButtons)control.setAttribute("aria-pressed",String(key===value));paint();});
    styleButtons.push([value,btn]);stylePicker.appendChild(btn);
   }
   put(headActions,frameMeta,stylePicker,motion,full);
   put(dh,h("strong","rv7-card-title","Енергопотоки · уся система"),headActions);
   diagramCard.appendChild(dh);
   const wrapped=h("div","rv7-schema-wrap");
   let displayed=snap;
   const solarTotal=h("span","rv7-solar-total");
   const autonomy=h("section","rv7-card rv7-autonomy");autonomy.setAttribute("aria-label","Автономність АКБ");
   const frameQuality=h("section","rv7-frame-balance");frameQuality.setAttribute("aria-label","Узгодженість поточного кадру");
   const kpis=h("div","rv7-monitor-kpis");
   // Preserve geometry and preferences; publish the five KPI, both SVGs,
   // status date and balance in one browser task after the frame resolves.
   // A clear loading state is not a fake zero or an incomplete measurement.
   scope.setFramePending=pending=>{
    diagramCard.dataset.frameState=pending?"loading":"ready";
    diagramCard.setAttribute("aria-busy",String(pending));
    for(const node of [kpis,solarTotal,wrapped,frameQuality,autonomy,statusDate])node.style.visibility=pending?"hidden":"";
    if(pending){frameMeta.textContent="Читання архівного кадру…";statuses.firstChild.textContent="Завантаження архіву…";statuses.firstChild.className="rv7-pill";statuses.firstChild.title="";}
   };
   scope.setFramePending(false);
   function applyKpis(){kpis.dataset.mobileKpis=String(mobileKpis);for(const key of kpiOrder){const node=Array.from(kpis.children).find(el=>el.dataset.kpi===key);if(node){node.hidden=hiddenKpis.has(key);kpis.appendChild(node);}}}
   const show=(id,trigger)=>modal(app,displayed,id,trigger,scope);
   diagramCard.appendChild(kpis);
   diagramCard.appendChild(solarTotal);
   let paintedSnapshot=null,paintedScene=null,notifyMotion=null;
   function paintAutonomy(){
    let saved={};try{saved=JSON.parse(root.localStorage.getItem("rakurs.battery.estimate")||"{}")||{};}catch(_error){}
    // Without a manual entry, use the configured battery passport so a new
    // browser shows an estimate too. One request per page load.
    if(!batteryPassport.request&&typeof config.batteryProfileLoader==="function"){
     batteryPassport.request=Promise.resolve().then(()=>config.batteryProfileLoader()).then(value=>{batteryPassport.value=value;},()=>{batteryPassport.value=null;});
    }
    if(batteryPassport.request&&batteryPassport.value===undefined)batteryPassport.request.then(()=>{if(!scope.cancelled)paintAutonomy();});
    const defaults=M.batteryEstimateDefaults(saved,batteryPassport.value);
    const values=displayed.sources.find(x=>x.slot===1)?.device?.values;
    const estimate=M.batteryEstimate(values,defaults.capacity,defaults.reserve,displayed,Date.now());
    const fresh=displayed.data_state==="live"&&estimate.batch!==null,usable=fresh&&estimate.energyKwh!==null;
    autonomy.dataset.estimateState=usable?"available":fresh?"unconfigured":"unavailable";
    const link=h("a","rv7-link","Налаштування оцінки АКБ");link.href="#/battery";
    const timeText=usable&&estimate.hours!==null?M.uiNumber(estimate.hours,2)+" год":usable&&estimate.state==="charge"?"Триває заряд":usable&&estimate.state==="idle"?"Нульовий розряд":"—";
    const energy=usable?M.uiMetric(estimate.energyKwh,"кВт·год"):"—";
    const heading=put(h("div","rv7-autonomy-heading"),h("strong","","Автономність АКБ"),link);
    autonomy.replaceChildren(heading,
      put(h("div","rv7-autonomy-metric"),h("small","","Доступна енергія DC до резерву"),h("strong","",energy)),
      put(h("div","rv7-autonomy-metric"),h("small","","За поточного розряду"),h("strong","",timeText)));
    const basis=defaults.source==="passport"?"За паспортом АКБ: "+M.uiMetric(defaults.capacity,"кВт·год")+", резерв "+M.uiNumber(defaults.reserve,0)+" % (рекомендована глибина розряду). Без втрат перетворення в AC; свої значення можна задати в налаштуваннях АКБ.":
      defaults.source==="mixed"?"За введеними значеннями й паспортом АКБ ("+M.uiMetric(defaults.capacity,"кВт·год")+", резерв "+M.uiNumber(defaults.reserve,0)+" %), без втрат перетворення в AC.":
      "За введеною ємністю та резервом, без втрат перетворення в AC.";
    autonomy.appendChild(h("p","rv7-frame-explanation",usable?basis:fresh?"У налаштуваннях задайте ємність АКБ та резерв SOC.":"Потрібен свіжий парний пакет. Архівний кадр не є оцінкою автономності."));
   }
   function paintBalance(){
    if(scope.balanceTimer!=null){root.clearTimeout(scope.balanceTimer);scope.balanceTimer=null;}
    if(scope.cancelled)return;
    const exactBalance=M.frameBalance(displayed);
    const provisional=M.provisionalBalance(displayed);
    const balance=displayed.archive_pair_requested?M.archiveTopologyBalance(displayed.archive_pair):displayed.paired_mode?M.topologyBalance({...displayed,now_utc_ms:Date.now()}):
      exactBalance.state==="available"?exactBalance:provisional.state==="available"?provisional:exactBalance;
    frameQuality.dataset.state=balance.state;
    if(displayed.live_pair)frameQuality.dataset.batchId=displayed.live_pair.batchId;
    else delete frameQuality.dataset.batchId;
    frameQuality.dataset.estimated=String(balance.estimated===true);
    frameQuality.dataset.review=String(balance.review===true);
    const losses=balance.state!=="available"?null:balance.archive?M.archivePairLosses(displayed.archive_pair):
      displayed.paired_mode?M.pairedLosses(displayed):null;
    if(typeof config.residualBaselineLoader==="function"&&(!residualBaseline.request||Date.now()-residualBaseline.at>3600000)){
     residualBaseline.at=Date.now();
     residualBaseline.request=Promise.resolve().then(()=>config.residualBaselineLoader()).then(value=>{residualBaseline.value=value;},()=>{residualBaseline.value=null;}).then(()=>{if(!scope.cancelled)paintBalance();});
    }
    const baseline=residualBaseline.value?.state==="available"?{kw:residualBaseline.value.baseline_kw}:null;
    const indication=M.uiBalanceReview(balance,balanceReviewSettings,losses,baseline);
    frameQuality.dataset.severity=indication.severity;
    scope.lastInstantPct=balance.state==="available"&&Number.isFinite(indication.pct)?indication.pct:null;
    root.dispatchEvent(new root.CustomEvent("rakurs:balance-method",{detail:{key:"instant",pct:scope.lastInstantPct}}));
    const summary=h("div","rv7-frame-summary"),label=h("strong","",balance.estimated?"Орієнтовний баланс":"Миттєвий баланс"),note=h("small","rv7-frame-note");
    const reasons={missing:"Недостатньо синхронних показників",unit_mismatch:"Несумісні одиниці",unaligned:"Різний час показників",conflict:"Розбіжність спільних звітів",invalid:"Некоректні значення"};
    const link=h("a","rv7-link","Аналітика інверторів");link.href="#/parallel";
    put(summary,label,note,link);
    frameQuality.replaceChildren(summary);
    if(balance.state==="available"&&balance.generator_source!=="master_only"){
      frameQuality.appendChild(h("p","rv7-frame-note","Баланс без генератора"));
    }
    if(balance.state==="available"){
      note.textContent=["warning","danger"].includes(indication.severity)?"Потрібна перевірка":indication.severity==="normal"?"У межах заданих порогів":"Статус невідомий";
      note.title=balance.estimated?((balance.archive?"Архівний парний пакет":balance.paired?"Узгоджена сума звітів":"Сума звітів")+" · Δt "+M.pretty(balance.span_seconds,1)+" с · не підтверджений підсумок"):M.uiTime(balance.at);
      const readings=h("div","rv7-frame-values");
      const fallback=balance===exactBalance?{pv_power:displayed.sources.reduce((sum,x)=>sum+x.reading.number,0),load_power:displayed.reports.load_power.reading.number,battery_power:displayed.reports.battery_power.reading.number,grid_power:displayed.reports.grid_power.reading.number}:null;
      const parts=M.uiBalanceParts(balance,fallback);
      for(const [name,v,key] of [["Надходження",balance.incoming,"incoming"],["Використання",balance.outgoing,"outgoing"]]){
        const group=h("div","rv7-frame-value rv7-frame-group");
        group.appendChild(h("small","rv7-frame-group-name",name));
        if(parts)for(const [tone,label,value] of parts[key]){
          const row=h("div","rv7-frame-part"),dot=h("i","");dot.dataset.balanceTone=tone;
          const caption=put(h("span","rv7-frame-part-name"),dot,h("span","",label==="Генератор · зворотний потік"?"Ген. · реверс":label));
          put(row,caption,h("span","",M.uiMetric(value,"кВт")));group.appendChild(row);
        }
        group.appendChild(put(h("div","rv7-frame-total"),h("small","","Разом"),metric(M.uiMetric(v,"кВт"))));
        readings.appendChild(group);
      }
      const signed=(v,d)=> (v>0?"+":"")+M.uiNumber(v,d);
      const residualNumber=metric(signed(balance.residual,3)+" кВт","rv7-residual-numbers");
      if(indication.pct!==null)residualNumber.appendChild(h("span","rv7-residual-percent"," · "+signed(indication.pct,2)+"%"));
      const residual=put(h("div","rv7-frame-value rv7-frame-residual"),h("small","","Нев’язка"),residualNumber);
      if(indication.lossKw!==null){
        const lossRow=put(h("div","rv7-frame-part"),h("span","rv7-frame-part-name","Втрати інверторів (звіт Deye)"),h("span","",M.uiMetric(indication.lossKw,"кВт")));
        lossRow.title="p3_0195 обох Deye з того самого "+(balance.archive?"архівного ":"")+"парного пакета: "+losses.parts.map(v=>M.uiMetric(v,"кВт")).join(" + ");
        residual.appendChild(lossRow);
      }
      if(indication.baselineKw!==null){
        const baseRow=put(h("div","rv7-frame-part rv7-frame-baseline"),h("span","rv7-frame-part-name","Звичайна нев’язка (ніч, 7 діб)"),h("span","",M.uiMetric(indication.baselineKw,"кВт")));
        baseRow.title="Медіана нев’язки за повні нічні години без PV за 7 попередніх діб: власне споживання двох інверторів.";
        const dev=metric(signed(indication.deviationKw,3)+" кВт","rv7-residual-numbers");
        if(indication.deviationPct!==null)dev.appendChild(h("span","rv7-residual-percent"," · "+signed(indication.deviationPct,2)+"%"));
        residual.appendChild(baseRow);
        residual.appendChild(put(h("div","rv7-frame-part rv7-frame-deviation"),h("small","","Відхилення від звичайної"),dev));
      }
      residual.title="Діагностичні пороги: "+M.uiNumber(indication.settings.warnPct,1)+"% / "+M.uiNumber(indication.settings.dangerPct,1)+"%; абсолютний поріг "+M.uiMetric(indication.settings.floorKw,"кВт")+(indication.baselineKw!==null?". Пороги застосовано до відхилення від звичайної нічної нев’язки.":". Пороги застосовано до повної нев’язки: історії для звичайного рівня ще недостатньо.")+(indication.lossKw!==null?" Звіт втрат p3_0195 рахується з тих самих регістрів (АКБ + PV − вихід інвертора), тому він пояснює нев’язку, але не перевіряє її.":" Нев’язка не є виміряними втратами.");
      const comparison=M.uiBalanceComparison(balance.incoming,balance.outgoing);
      if(comparison){
        const visualization=h("div","rv7-balance-comparison");
        visualization.setAttribute("role","img");
        visualization.setAttribute("aria-label","Надходження "+M.uiMetric(balance.incoming,"кВт")+"; використання "+M.uiMetric(balance.outgoing,"кВт")+". Спільний масштаб.");
        for(const [key,label,width] of [["incoming","Надходження",comparison.incomingWidth],["outgoing","Використання",comparison.outgoingWidth]]){
          const track=h("span","rv7-balance-track"),fill=h("span","rv7-balance-fill");
          fill.dataset.flowSide=key;fill.style.width=width+"%";track.appendChild(fill);
          visualization.appendChild(put(h("div","rv7-balance-bar-row"),h("small","",label),track));
        }
        residual.appendChild(visualization);
      }
      const explanation=balance.residual>0?"Надходження більше за використання.":balance.residual<0?"Використання більше за надходження.":"Надходження та використання збігаються.";
      residual.appendChild(h("p","rv7-frame-explanation",explanation+(indication.lossKw!==null?" Відсоток від надходження. Більшу частину нев’язки пояснюють втрати перетворення, які звітують самі інвертори. Статус оцінено за повною нев’язкою: звіт втрат рахується з тих самих потужностей, тож залишок після нього не є незалежною перевіркою.":" Відсоток від надходження; нев’язка не є виміряними втратами.")));
      readings.appendChild(residual);
      frameQuality.appendChild(readings);
      frameQuality.title=(balance.estimated?"Оцінка суми звітів двох Deye. PV "+M.pretty(balance.totals.pv_power,3)+" кВт; офіс "+M.pretty(balance.totals.load_power,3)+" кВт; АКБ "+M.pretty(balance.totals.battery_power,3)+" кВт; мережа "+M.pretty(balance.totals.grid_power,3)+" кВт. Нев’язка не є виміряними втратами. ":"Нев’язка збережених потужностей, не виміряні втрати. ")+"Поріг: "+M.pretty(balance.threshold,3)+" кВт."+(balance.generator_source==="master_only"?" Генератор: "+M.pretty(balance.totals.generator_power,3)+" кВт · напрямок та фізичний підсумок не підтверджені.":"");
    }else{
      note.textContent=balance.archive||balance.paired?"Недостатньо даних для балансу з генератором":reasons[balance.state]||"Недостатньо даних";
      frameQuality.title=balance.archive?"Немає підтвердженого пакета для вибраної координати або попереднього завершеного пакета в межах 15 с.":balance.paired?"Баланс не розраховано без свіжого повного парного набору.":"Баланс не розраховано без точного спільного кадру або повної вибірки свіжих фізичних звітів у межах 30 с.";
       // Keep unavailable balance feedback concise; there are no supported
       // totals or residual to show until a complete frame is available.
       frameQuality.appendChild(h("p","rv7-frame-explanation","Без узгоджених показів баланс і нев’язку визначити не можна."));
    }
    // Expire even when the next network refresh fails. No archive substitution.
    if(balance.paired&&!balance.archive&&balance.state==="available"){
      const remaining=Date.parse(balance.first_at)+120001-Date.now();
      scope.balanceTimer=root.setTimeout(()=>{scope.balanceTimer=null;if(displayed.live_pair){displayed=M.snapshot({...config,devices:displayed.latest_devices,now:Date.now()});paint();}else paintBalance();},Math.max(1,remaining));
    }
   }
   function paint(){
    if(paintedSnapshot===displayed&&paintedScene===sceneMode)return;
    paintedSnapshot=displayed;paintedScene=sceneMode;
    statuses.firstChild.className="rv7-pill is-"+(displayed.archive_pair_requested?"archive":displayed.data_state);
    paintStatus(statuses.firstChild,displayed);
    const mobile=diagram(displayed,show,true,sceneMode,config.pvTopology);
    const pv=displayed.sources.map(item=>item.reading);
    const sum=pv.length===2&&pv.every(item=>item.valid&&Number.isFinite(item.number)&&item.number>=0&&item.unit===pv[0].unit)&&(displayed.archive_pair||displayed.live_pair||displayed.show_aggregate_pv||pv.every(item=>item.observed_at_utc&&item.observed_at_utc===pv[0].observed_at_utc))?overviewFmt(displayed,{...pv[0],number:pv[0].number+pv[1].number}):"—";
    solarTotal.textContent="Сонце разом · "+sum;
    const batteryReading=M.overviewReading(displayed,"battery_power"),gridReading=M.overviewReading(displayed,"grid_power"),loadReading=M.overviewReading(displayed,"load_power");
    const batteryMagnitude=batteryReading.valid?overviewFmt(displayed,{...batteryReading,number:pairedEstimate(batteryReading)||batteryReading.report_only?batteryReading.number:Math.abs(batteryReading.number)}):"—";
    const rows=[
      ["pv","Сонце",sum,sum==="—"?"Немає даних":"Генерація"],
      ["load","Офіс",overviewFmt(displayed,loadReading),loadReading.valid?"Споживання":"Немає даних"],
      ["battery","АКБ",M.uiReading(displayed.reports.battery_soc.reading),operationalFlow(displayed,"battery_power")+(batteryReading.valid?" · "+batteryMagnitude:"")],
      ["grid","Мережа",overviewFmt(displayed,gridReading.valid&&exchangeState(displayed,"grid_power")!=="unknown"?{...gridReading,number:Math.abs(gridReading.number)}:gridReading),operationalFlow(displayed,"grid_power")],
      ["generator","Генератор",generatorSummary(displayed),generatorNodeReading(displayed).valid?(generatorNodeReading(displayed).number===0?"Потік відсутній":generatorNodeReading(displayed).number>0?"Надходження":"Зворотний потік"):"Немає даних"]
    ];
    kpis.replaceChildren(...rows.map(([tone,label,value,sub])=>{const node=put(h("div","rv7-monitor-kpi flow-"+tone),h("small","",label),metric(value),...(sub?[h("span","",sub)]:[]));node.dataset.kpi=tone;return node;}));applyKpis();
    paintBalance();paintAutonomy();
    wrapped.replaceChildren(diagram(displayed,show,false,sceneMode,config.pvTopology),mobile);
    notifyMotion?.();
   }
   paint();
   diagramCard.appendChild(wrapped);
   let lastFrame=0,lastPaint=0,visible=typeof root.IntersectionObserver!=="function";
   // Match the SVG visibility breakpoint without forced layout on each frame.
   const activeSvg=()=>mobileLayout?wrapped.children[mobileLayout.matches?1:0]:Array.from(wrapped.children).find(el=>el.getClientRects().length);
   const hasStreams=()=>!!activeSvg()?.rakursStreams?.length;
   const shouldAnimate=()=>!scope.cancelled&&motionEnabled&&!document.hidden&&!reducedMotion.matches&&visible&&hasStreams();
   const animate=t=>{
    scope.flowFrame=0;if(!shouldAnimate()){lastFrame=0;return;}
    const dt=lastFrame?Math.min(.1,(t-lastFrame)/1000):0;lastFrame=t;flowPhase+=dt;
    if(t-lastPaint>=(mobileLayout?.matches?50:33)){lastPaint=t;const svg=activeSvg();if(svg)drawFlow(svg,flowPhase);}
    scope.flowFrame=root.requestAnimationFrame(animate);
   };
   function syncMotion(){
    if(!shouldAnimate()){if(scope.flowFrame)root.cancelAnimationFrame(scope.flowFrame);scope.flowFrame=0;lastFrame=0;return;}
    if(!scope.flowFrame&&typeof root.requestAnimationFrame==="function")scope.flowFrame=root.requestAnimationFrame(animate);
   }
   const intersection=typeof root.IntersectionObserver==="function"?new root.IntersectionObserver(items=>{visible=items.some(item=>item.isIntersecting);syncMotion();}):null;
   intersection?.observe(wrapped);
   document.addEventListener("visibilitychange",syncMotion);reducedMotion.addEventListener?.("change",syncMotion);mobileLayout?.addEventListener?.("change",syncMotion);
   scope.disposeMotion=()=>{intersection?.takeRecords?.();intersection?.disconnect();document.removeEventListener("visibilitychange",syncMotion);reducedMotion.removeEventListener?.("change",syncMotion);mobileLayout?.removeEventListener?.("change",syncMotion);};
   notifyMotion=syncMotion;
   syncMotion();
   const foot=h("div","rv7-flow-foot");
   const sourceLabel=h("span","rv7-source-label","");
   foot.hidden=true;foot.style.display="none";
   sourceLabel.title="Напрямки за знаками фізичних звітів; спільні вузли — не підтверджені системні суми. Потужність менш як 50 Вт у звітах не анімується.";
   foot.appendChild(sourceLabel);diagramCard.title=sourceLabel.title;
   // The engineering tab and equipment inspectors already provide details.
   diagramCard.appendChild(foot);
   const diagLinks=h("nav","rv7-diagnostic-links");diagLinks.setAttribute("aria-label","Детальна діагностика обладнання");
   diagLinks.appendChild(h("span","rv7-diagnostic-label","Деталі:"));
   for(const [route,label] of [["grid","Доступність мережі"],["load","Пікове навантаження"],["parallel","Стан інверторів"]]){
    const link=h("a","rv7-link",label);link.href="#/"+route;diagLinks.appendChild(link);
   }
   // One balance card: the instant frame and the selected-period energy balance
   // share a switch, the three residual methods sit in one row, methodology is collapsed.
   const balanceCard=h("section","rv7-card rv7-balance-card");balanceCard.setAttribute("aria-label","Баланс енергосистеми");
   const balanceHead=h("div","rv7-balance-head"),balanceSwitch=h("div","rv7-balance-switch");
   balanceSwitch.setAttribute("role","group");balanceSwitch.setAttribute("aria-label","Період балансу");
   const nowButton=h("button","rv7-range","Зараз"),dayButton=h("button","rv7-range","За добу");
   nowButton.type=dayButton.type="button";balanceSwitch.append(nowButton,dayButton);
   put(balanceHead,h("h2","rv7-card-title","Баланс енергосистеми"),balanceSwitch);
   const nowPane=h("div","rv7-balance-pane"),dayPane=h("div","rv7-balance-pane rv7-balance-day");
   nowPane.appendChild(frameQuality);
   let dayDetail;
   function paintDay(){
    dayPane.replaceChildren();
    if(dayDetail===undefined){dayPane.appendChild(h("p","rv7-frame-explanation rv7-balance-day-note","Дані за вибраний період завантажуються разом із розділом «Енергія за вибраний період»."));return;}
    if(!dayDetail||!dayDetail.supply){dayPane.appendChild(h("p","rv7-frame-explanation rv7-balance-day-note","Немає придатного спільного покриття за вибраний період. Енергія не дорівнює нулю."));return;}
    const unit="кВт·год",sign=(v,d)=>(v>0?"+":"")+M.uiNumber(v,d);
    if(dayDetail.caption)dayPane.appendChild(h("p","rv7-balance-day-caption",dayDetail.caption));
    const readings=h("div","rv7-frame-values");
    for(const [name,rows,total] of [["Надходження",dayDetail.supply,dayDetail.incoming],["Використання",dayDetail.usage,dayDetail.outgoing]]){
     const group=h("div","rv7-frame-value rv7-frame-group");
     group.appendChild(h("small","rv7-frame-group-name",name));
     for(const [tone,label,value] of rows){
      const row=h("div","rv7-frame-part"),dot=h("i","");dot.dataset.balanceTone=tone;
      put(row,put(h("span","rv7-frame-part-name"),dot,h("span","",label==="Генератор · зворотний потік"?"Ген. · реверс":label)),h("span","",value==null?"—":M.uiMetric(value,unit)));
      group.appendChild(row);
     }
     group.appendChild(put(h("div","rv7-frame-total"),h("small","","Разом"),metric(total==null?"—":M.uiMetric(total,unit))));
     readings.appendChild(group);
    }
    const residualNumber=metric((dayDetail.residual==null?"—":sign(dayDetail.residual,3)+" "+unit),"rv7-residual-numbers");
    if(Number.isFinite(dayDetail.pct))residualNumber.appendChild(h("span","rv7-residual-percent"," · "+sign(dayDetail.pct,2)+"%"));
    const residual=put(h("div","rv7-frame-value rv7-frame-residual"),h("small","","Нев’язка"),residualNumber);
    residual.appendChild(h("p","rv7-frame-explanation","Надходження мінус використання; відсоток від надходження. Це розбіжність розрахунку, а не виміряні втрати."));
    readings.appendChild(residual);
    dayPane.appendChild(readings);
   }
   function selectBalance(view){
    nowPane.hidden=view!=="now";dayPane.hidden=view!=="day";
    nowButton.setAttribute("aria-pressed",String(view==="now"));dayButton.setAttribute("aria-pressed",String(view==="day"));
    if(view==="day"&&dayDetail===undefined)root.dispatchEvent(new root.CustomEvent("rakurs:energy-load-request"));
   }
   nowButton.onclick=()=>selectBalance("now");dayButton.onclick=()=>selectBalance("day");
   const methods={instant:scope.lastInstantPct??null,power:null,counters:null};
   const methodsHost=h("div","rv7-balance-methods");
   function paintMethods(){
    if(methods.instant==null&&methods.power==null&&methods.counters==null){methodsHost.replaceChildren();return;}
    const row=h("section","overview-methods-row");row.setAttribute("aria-label","Нев’язка за методами");
    row.appendChild(h("strong","overview-methods-title","Нев’язка за методами"));
    for(const [key,name,hint] of [["instant","Миттєвий","поточний кадр, потужності"],["power","За потужністю","за вибраний період, з генератором"],["counters","За лічильниками","накопичувальні лічильники, без генератора"]]){
     const v=methods[key],tile=h("div","overview-methods-tile");tile.dataset.method=key;
     put(tile,h("small","",name),h("strong","",Number.isFinite(v)?(v>0?"+":"")+M.uiNumber(v,2)+" %":"—"),h("span","overview-methods-hint",hint));
     row.appendChild(tile);
    }
    row.appendChild(h("p","overview-profile-description","Три способи порахувати той самий баланс. Близькі значення означають стійке розходження вимірів; це не виміряні втрати. Близько 11 % зазвичай становить власне споживання двох інверторів, тому статус миттєвого балансу оцінює відхилення від звичайної нічної нев’язки."));
    methodsHost.replaceChildren(row);
   }
   const onMethod=event=>{const d=event.detail||{};if(d.key in methods){methods[d.key]=Number.isFinite(d.pct)?d.pct:null;paintMethods();}};
   const onDay=event=>{dayDetail=event.detail===undefined?undefined:event.detail;paintDay();};
   root.addEventListener("rakurs:balance-method",onMethod);root.addEventListener("rakurs:balance-day",onDay);
   scope.balanceDispose=()=>{root.removeEventListener("rakurs:balance-method",onMethod);root.removeEventListener("rakurs:balance-day",onDay);};
   const methodology=h("details","overview-energy-method-note rv7-balance-method");
   put(methodology,h("summary","","Методика розрахунку"),h("p","subtle","Миттєвий: сума звітів двох Deye в останньому узгодженому кадрі. За потужністю: інтегрування потужності зі спільним покриттям за вибраний період, включно з генератором. За лічильниками: прирости накопичувальних лічильників за повні години, без генератора. У кожному способі нев’язка дорівнює надходженню мінус використання і не є виміряними втратами."));
   put(balanceCard,balanceHead,nowPane,dayPane,methodsHost,diagLinks,methodology);
   paintDay();paintMethods();selectBalance("now");
   const balanceRow=h("div","rv7-balance-row");put(balanceRow,balanceCard,autonomy);
   leftColumn.appendChild(diagramCard);leftColumn.appendChild(balanceRow);
   shell.appendChild(leftColumn);
   paintHistory(shell,snap,config,scope,(timestamp,series,pending=false,pairContext={})=>{
    // Only explicit operator selection enters historical mode. Bounded earlier
    // readings retain their own time; no synthetic synchronized frame.
    const deviceRows=(snap.devices||[]).map(d=>{
      const archive={};
      for(const row of series.filter(s=>s.device?.device_key===d.device_key)){
        const p=exactPoint(row.points,timestamp)||priorPoint(row.points,timestamp);
        if(p)archive[row.key]={value_decimal:p.number,
          unit:p.unit||M.read(d.values,row.key,d).unit,
          observed_at_utc:p.timestamp,quality:p.quality,sign_verified:false,register_verified:p.tracker_verified===true,...(p.tracker_verified===true?{ingest_source:"rakurs_verified_decoder"}:{}),report_only:["load_power","grid_power","battery_power"].includes(row.key)};
      }
      // A rejected physical batch must not borrow power/SOC from another cycle.
      const pairedValues=M.archivePairValues(pairContext.pair,d.slot_no);
      if(pairContext.requested||pairContext.strict||pairedValues)for(const key of ["pv_power","load_power","grid_power","battery_power","battery_soc"])delete archive[key];
      if(pairedValues)Object.assign(archive,pairedValues);
      const {paired_snapshot: _liveBatch,...archivedDevice}=d;
      return {...archivedDevice,values:archive};
    });
    if(!pending)config.onArchiveDay?.(kyivDay(timestamp),timestamp,!!pairContext.pair||series.some(row=>Number.isFinite((exactPoint(row.points,timestamp)||priorPoint(row.points,timestamp))?.number)));
    statusDate.textContent=M.uiTime(timestamp);statusDate.title="Вибрана координата UTC: "+timestamp;
    statuses.firstChild.className="rv7-pill is-archive";
    displayed=M.snapshot({...config,devices:deviceRows,
      fallbackValues:{},status:{},now:Date.parse(timestamp),archivePair:pairContext.pair,archivePairRequested:pairContext.requested});
    paintStatus(statuses.firstChild,displayed);
    paint();
    diagramCard.querySelector(".rv7-card-meta").textContent=
      "Архів · "+M.uiTime(timestamp);
    return displayed;
   },()=>{
    displayed=snap;if(snap.updated_at_utc)config.onArchiveDay?.(kyivDay(snap.updated_at_utc),snap.updated_at_utc,true,true);statusDate.textContent=snap.updated_at_utc?M.uiTime(snap.updated_at_utc):"";statusDate.title=snap.updated_at_utc||"";
    statuses.firstChild.className="rv7-pill is-"+snap.data_state;
    paintStatus(statuses.firstChild,snap);paint();
    diagramCard.querySelector(".rv7-card-meta").textContent=
      frameCaption(snap);
   });
   const arrange=h("button","rv7-range rv7-arrange",chartFirst?"Спочатку схема":"Спочатку графіки");arrange.type="button";arrange.setAttribute("aria-label","Порядок блоків огляду");
   function applyOrder(){const chart=shell.querySelector(".rv7-chart-card");if(!chart)return;if(chartFirst)shell.prepend(chart);else shell.appendChild(chart);arrange.textContent=chartFirst?"Спочатку схема":"Спочатку графіки";arrange.setAttribute("aria-pressed",String(chartFirst));}
   arrange.onclick=()=>{chartFirst=!chartFirst;savePreferences();applyOrder();};statuses.appendChild(arrange);applyOrder();
   const chartCard=shell.querySelector(".rv7-chart-card");
   function engRow(details,title,hint,note,tone){
    const summary=h("summary"),state=h("span","rv7-eng-state");
    if(note)state.dataset.note=note;if(tone)state.dataset.tone=tone;
    put(summary,h("b","rv7-eng-title",title),h("span","rv7-eng-hint",hint||""),state);
    details.classList.add("rv7-eng-row");details.appendChild(summary);return summary.children[1];
   }
   const options=h("details","rv7-layout-settings");
   engRow(options,"Налаштування огляду","Висота графіків, швидкість відтворення, картки на телефоні, порядок і видимість рядків");
   const panel=h("div","rv7-layout-options");
   const sizeLabel=h("label","","Висота графіків"),size=h("select","rv7-layout-select");
   for(const [key,label] of [["compact","Компактна"],["normal","Стандартна"],["large","Збільшена"]]){const o=h("option","",label);o.value=key;size.appendChild(o);}size.value=chartDensity;sizeLabel.appendChild(size);
   const speedLabel=h("label","","Швидкість відтворення"),speed=h("select","rv7-layout-select");
   for(const [ms,label] of [[2400,"0,5×"],[1200,"1×"],[600,"2×"]]){const o=h("option","",label);o.value=String(ms);speed.appendChild(o);}speed.value=String(playbackSpeed);speedLabel.appendChild(speed);
   function applyDensity(){chartCard.dataset.density=chartDensity;}
   size.onchange=()=>{chartDensity=size.value;savePreferences();applyDensity();};
   speed.onchange=()=>{scope.pausePlayback?.();playbackSpeed=Number(speed.value);savePreferences();};
   const phoneLabel=h("label","rv7-mobile-kpi-setting","Картки показників на телефоні"),phoneKpis=h("input");phoneKpis.type="checkbox";phoneKpis.checked=mobileKpis;phoneLabel.appendChild(phoneKpis);
   phoneKpis.onchange=()=>{mobileKpis=phoneKpis.checked;savePreferences();applyKpis();};
   put(panel,sizeLabel,speedLabel,phoneLabel,h("p","rv7-layout-help","На телефоні картки вимкнено за замовчуванням, щоб не дублювати схему. Схема обладнання завжди доступна."));
   const settingsRows=h("div","rv7-layout-kpis"),names={pv:"Сонячна генерація",load:"Споживання",battery:"Заряд АКБ",grid:"Мережа",generator:"Генератор"};
   function drawSettings(focusKey,focusDirection){
    settingsRows.replaceChildren();
    kpiOrder.forEach((key,i)=>{
     const row=h("div","rv7-layout-kpi-row"),label=h("label"),check=h("input");check.type="checkbox";check.checked=!hiddenKpis.has(key);check.setAttribute("aria-label","Показувати картку "+names[key]);
     check.onchange=()=>{if(check.checked)hiddenKpis.delete(key);else hiddenKpis.add(key);savePreferences();applyKpis();};
     put(label,check,h("span","",names[key]));row.appendChild(label);
     for(const [delta,glyph,word] of [[-1,"↑","вище"],[1,"↓","нижче"]]){
      const button=h("button","rv7-range",glyph);button.type="button";button.setAttribute("aria-label","Перемістити "+names[key]+" "+word);button.disabled=i+delta<0||i+delta>=kpiOrder.length;
      button.onclick=()=>{[kpiOrder[i],kpiOrder[i+delta]]=[kpiOrder[i+delta],kpiOrder[i]];savePreferences();applyKpis();drawSettings(key,delta);};
      row.appendChild(button);if(key===focusKey&&delta===focusDirection&&!button.disabled)queueMicrotask(()=>button.focus());
     }
     settingsRows.appendChild(row);
    });
   }
   const reset=h("button","rv7-range","Відновити розташування");reset.type="button";
   reset.onclick=()=>{kpiOrder=[...defaultKpis];hiddenKpis.clear();chartDensity="normal";playbackSpeed=1200;chartFirst=false;mobileKpis=false;phoneKpis.checked=false;scope.pausePlayback?.();size.value="normal";speed.value="1200";savePreferences();applyKpis();applyDensity();applyOrder();drawSettings();};
   const thresholdRow=h("details","rv7-threshold-row");
   const thresholdHint=engRow(thresholdRow,"Пороги нев’язки","");
   const paintThresholdHint=()=>{const v=balanceReviewSettings;thresholdHint.textContent="Попередження "+M.uiNumber(v.warnPct,1)+" % · значна "+M.uiNumber(v.dangerPct,1)+" % · мінімальна "+M.uiNumber(v.floorKw,3)+" кВт";};
   paintThresholdHint();
   const thresholdBox=h("fieldset","rv7-balance-settings");
   thresholdBox.appendChild(h("legend","","Індикація нев’язки"));
   const thresholdFields={};
   for(const [key,name,max,step] of [["warnPct","Попередження, %",100,.1],["dangerPct","Значна нев’язка, %",100,.1],["floorKw","Мінімальна нев’язка, кВт",240,.001]]){
    const label=h("label","",name),field=h("input","rv7-layout-select");field.type="number";field.min="0";field.max=String(max);field.step=String(step);field.required=true;field.value=String(balanceReviewSettings[key]);thresholdFields[key]=field;label.appendChild(field);thresholdBox.appendChild(label);
   }
   const applyThresholds=h("button","rv7-range","Застосувати пороги");applyThresholds.type="button";
   const thresholdStatus=h("small","rv7-layout-help");thresholdStatus.setAttribute("role","status");
   applyThresholds.onclick=()=>{
    const values=Object.fromEntries(Object.entries(thresholdFields).map(([key,field])=>[key,field.valueAsNumber]));
    if(Object.values(thresholdFields).some(field=>!field.checkValidity())||values.dangerPct<=values.warnPct){thresholdStatus.textContent="Перевірте пороги: значна нев’язка повинна перевищувати попередження.";return;}
    balanceReviewSettings=M.uiBalanceSettings(values);saveBalanceSettings();paintBalance();paintThresholdHint();thresholdStatus.textContent="Пороги збережено.";
   };
   const resetThresholds=h("button","rv7-range","Відновити пороги");resetThresholds.type="button";
   resetThresholds.onclick=()=>{balanceReviewSettings=M.uiBalanceSettings(null);for(const [key,field] of Object.entries(thresholdFields))field.value=String(balanceReviewSettings[key]);saveBalanceSettings();paintBalance();paintThresholdHint();thresholdStatus.textContent="Стандартні пороги відновлено.";};
   put(thresholdBox,applyThresholds,resetThresholds,thresholdStatus);
   put(panel,settingsRows,reset);options.appendChild(panel);thresholdRow.appendChild(thresholdBox);applyDensity();drawSettings();
   layout.appendChild(shell);
   const engineeringNode=engineering(snap);
   scope.engineeringNode=engineeringNode;
   engineeringNode.querySelector(".rv7-engineer").prepend(options,thresholdRow);
   scope.openEngineering=()=>{engineeringNode.open=true;engineeringNode.scrollIntoView?.({block:"start"});};
   const gear=h("button","rv7-range rv7-chart-gear","⚙");gear.type="button";gear.title="Налаштування графіків";gear.setAttribute("aria-label","Налаштування графіків і порогів — Інженерний режим");
   gear.onclick=()=>scope.openEngineering();
   chartCard.querySelector(".rv7-card-head")?.appendChild(gear);
   if(typeof config.mountEngineering==="function")config.mountEngineering(engineeringNode);else app.appendChild(engineeringNode);
   // Shared report discrepancies are engineering details, not overview notifications.
   function refreshWarnings(){
   foot.querySelector(".rv7-warnings")?.remove();
   const operationalWarnings=snap.warnings.filter(reason=>!reason.startsWith("Покази вузла «"));
   if(operationalWarnings.length){
    const notices=h("section","rv7-warnings");
    const item=h("div","rv7-message");
    const count=operationalWarnings.length;
    const summary=h("span","","Доступність даних: "+count);
    const open=h("button","rv7-link","Діагностика");
    open.type="button";
    open.addEventListener("click",()=>scope.openEngineering?.());
    put(item,h("span","rv7-notice-icon","ⓘ"),summary,open);
    notices.appendChild(item);
     const details=h("details","rv7-warning-details");
     details.appendChild(h("summary","","Стан джерел даних"));
     const reasons=h("ul");
     for(const reason of operationalWarnings)reasons.appendChild(h("li","",reason));
     details.appendChild(reasons);notices.appendChild(details);
     foot.appendChild(notices);
   }
   }
   refreshWarnings();
   scope.updateLive=(devices,status)=>{
    const nextConfig={...config,devices,status:status===undefined?config.status:status};
    const next=M.snapshot(nextConfig);
    const identity=frame=>frame.devices.map(d=>Number(d.slot_no)+":"+d.device_key).join("|");
    // Device inventory changes require a new chart workspace. Routine
    // telemetry changes never replace the existing chart or its controls.
    if(identity(next)!==identity(snap)||!snap.updated_at_utc&&next.updated_at_utc){
     chosenTime=null;render(host,{...nextConfig,range:null,sharedCursor:null,energyInterval:scope.energyInterval});return true;
    }
    Object.assign(config,nextConfig);snap=next;displayed=next;
    const link=M.telemetryState(next);
    linkState.classList.toggle("is-polling-off",config.status?.collector?.enabled===false);
    linkState.textContent=config.status?.collector?.enabled===false?"Опитування вимкнено":link.link;
    statusDate.textContent=next.updated_at_utc?M.uiTime(next.updated_at_utc):"";
    statusDate.title=next.updated_at_utc||"";
    snap=next;paintFreshness();
    frameMeta.textContent=frameCaption(next);
    paint();refreshWarnings();
    if(next.updated_at_utc)config.onArchiveDay?.(kyivDay(next.updated_at_utc),next.updated_at_utc,true,true);
    scope.refreshHistory?.(next);
    return true;
   };
  }
  host.replaceChildren(app);
  return Object.freeze({snapshot:snap,root:app,dispose:()=>disposeScope(scope)});
 }
 // The chart keeps its compact height. Scale labels around their own axis anchors.
 const observedCharts=new Set();
 function releaseDetachedCharts(){for(const svg of observedCharts)if(!svg.isConnected){chartSizeObserver?.unobserve(svg);observedCharts.delete(svg);}}
 const chartSizeObserver=typeof ResizeObserver==="function"?new ResizeObserver(entries=>{
  for(const {target,contentRect:{width,height}} of entries){
   const box=target.viewBox.baseVal;
   if(width&&height)target.style.setProperty("--chart-glyph-scale",height*box.width/(width*box.height));
  }
 }):null;
 function fitChart(svg){
  if(chartSizeObserver){
   svg.setAttribute("preserveAspectRatio","none");
   observedCharts.add(svg);chartSizeObserver.observe(svg);
  }
  return svg;
 }
 function enabled(){
  return true;
 }
 root.RakursV7=Object.freeze({centralStatus,render,enabled,geometry,diagram,fitChart,freshnessVerdict,
   seekMinute:at=>Array.from(activeScopes).some(s=>s.seekMinute?.(at)),
   highlightEnergyInterval:(host,range)=>handlers.get(host)?.highlightInterval?.(range)===true,
   canAutoRefresh:()=>mode==="overview"&&Array.from(activeScopes).some(s=>s.canAutoRefresh?.()),
   updateDevices:(host,devices,status)=>{const scope=handlers.get(host);if(!scope?.canAutoRefresh?.()||mode!=="overview")return false;return scope.updateLive?.(devices,status)===true;},
   disposeAll:()=>{for(const scope of Array.from(activeScopes))disposeScope(scope);for(const svg of observedCharts)chartSizeObserver?.unobserve(svg);observedCharts.clear();},
   releaseDetachedCharts,
   diagnostics:()=>({scopes:activeScopes.size,flowFrames:[...activeScopes].filter(s=>!!s.flowFrame).length,observedCharts:observedCharts.size}),
  reset:()=>{mode="overview";hours=24;chosenTime=null;motionEnabled=true;sceneMode="standard";flowPhase=0;}});
})(window);
