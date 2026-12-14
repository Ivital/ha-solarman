"use strict";
/* Route-local analytics, with shared range and API ownership in the core. */
(function(root){
  function create({main,state,api,current,addStatusMessage,section,element,add,clear,time,number,pretty,createEmpty,settingsField,localValue,parseKyiv,setRange,rangeQuery,rangeEditor,openArchivePoint,renderTrendDeck,renderEnergyProfile,multiDeviceChart,deviceLabel,fetchParallelDevices,render,ranges,readSiteHistory,readTrendAligned}){
let hourlyCompare=false;
function renderHourlyBalance(host,cycle,range){
  const metrics=[["pv","Генерація PV","#e5ad26"],["grid_import_total","Імпорт","#4382d2"],["battery_discharge_total","Розряд АКБ","#198b80"],["load_energy_total","Навантаження","#67778f"],["battery_charge_total","Заряд АКБ","#44b7ac"],["grid_export_total","Експорт","#9c78bc"]];
  const labels=Object.fromEntries(metrics.map(([k,label])=>[k,label]));
  const head=element("div","grid-day-head"),controls=element("div","grid-day-controls"),body=element("div","balance-body");
  const date=settingsField(controls,"Доба за Києвом",localValue(new Date(range.end)).slice(0,10),"date");
  const toggle=settingsField(controls,"Порівняти з попередньою добою",hourlyCompare,"checkbox");
  add(head,element("h2","","Погодинний енергобаланс"),controls);add(host,head,body);
  const fmt=v=>v==null?"—":pretty(Number(v),3);
  const fmtTime=t=>localValue(new Date(t)).slice(-5);
  function counterReading(raw){
    const n=raw?.value;
    const valid=raw?.complete_hours===1&&raw.expected_hours===1&&["exact","estimated"].includes(raw.state)&&["number","string"].includes(typeof n)&&String(n).trim()!==""&&Number.isFinite(Number(n))&&Number(n)>=0;
    return {...raw,value:valid?Number(n):null,status:valid?raw.state:raw?.state==="exact"||raw?.state==="estimated"?"invalid":raw?.state||"missing"};
  }
  function reading(h,key){return counterReading(h.channels?.[key]);}
  function balance(h){
    const v=h.balance?.residual_kwh;
    if(h.common?.matched_hours!==1||v==null||!Number.isFinite(Number(v)))return null;
    return {v:Number(v),from:h.start,to:h.end};
  }
  const statuses={missing:"Недостатньо показів",reset:"Лічильник зменшився",invalid:"Некоректний показ або одиниця",partial:"Неповний інтервал",exact:"Повна година",estimated:"Повна година · розрахункові межі",future:"Майбутня година"};
  let rev=0;
  async function refresh(){
    const token=++rev;
    body.textContent="Читання лічильників…";
    const compare=toggle.checked;
    let data;
    try{data=await api("/energy/hourly?day="+encodeURIComponent(date.value)+"&compare="+(compare?"1":"0")+"&method=branch-calendar-v1");}
    catch(error){if(current(cycle)&&token===rev)body.textContent="Не вдалося завантажити погодинні покази.";return;}
    if(!current(cycle)||token!==rev)return;
    const hours=data.counter_scope==="branch_gross_sum"&&data.physical_scope_verified===false?data.hours||[]:[];
    if(!hours.length){body.textContent="За вибрану добу немає показів.";return;}
    body.replaceChildren();
    const keys=element("div","balance-key");
    for(const [,name,color] of metrics){const swatch=element("i","");swatch.style.backgroundColor=color;const label=element("span","");add(label,swatch,document.createTextNode(name));keys.appendChild(label);}
    const axis=element("div","balance-y"),chart=element("div","balance-bars"),frame=element("div","balance-frame");
    const total=(h,offset)=>metrics.slice(offset,offset+3).reduce((s,[k])=>s+Number(reading(h,k).value||0),0);
    const peak=Math.max(.01,...hours.flatMap(h=>[total(h,0),total(h,3)]));
    for(const v of [peak,0,peak])axis.appendChild(element("small","",pretty(v,2)));
    const buttons=[],info=element("div","balance-info"),compareBox=element("div","balance-compare");
    const makeButton=(label,fn)=>{const b=element("button","rv7-range",label);b.type="button";b.onclick=fn;return b;};
    const cell=(tr,tag,txt)=>tr.appendChild(element(tag,"",txt));
    const hourName=h=>h.label+"–"+fmtTime(h.end)+(hours.filter(x=>x.label===h.label).length>1?" UTC"+h.offset:"");
    function compareRows(active){
      compareBox.replaceChildren();if(!compare)return;
      const list=active==null?hours:[hours[active]];
      const heading=element("div","grid-day-head");
      heading.appendChild(element("h3","","Порівняння · "+(active==null?"за добу":hourName(hours[active]))));
      if(active!=null)heading.appendChild(makeButton("Порівняти всю добу",()=>select(null)));
      const table=element("table","data-table"),hr=element("tr","");
      for(const label of ["кВт·год",date.value,data.prior_day,"Різниця","Спільний час"])cell(hr,"th",label);
      table.appendChild(hr);
      for(const [key,title] of metrics){
        const matches=list.map(h=>h.comparison[key]).filter(Boolean),tr=element("tr","");
        const sum=k=>matches.reduce((n,r)=>n+Number(r[k]),0);
        cell(tr,"th",title);
        for(const v of [sum("current"),sum("previous"),sum("current")-sum("previous")])cell(tr,"td",fmt(matches.length?v:null));
        cell(tr,"td",matches.length?pretty(sum("seconds")/60,1)+" хв":"—");
        if(matches.length===1){const r=matches[0];tr.title=time(r.first_at)+" — "+time(r.last_at)+" / "+time(r.prior_first)+" — "+time(r.prior_last);}
        table.appendChild(tr);
      }
      const wrap=element("div","balance-scroll");wrap.appendChild(table);
      add(compareBox,heading,wrap,element("small","subtle","Підсумки охоплюють лише відрізки з парними показами за однаковий час обох діб."));
    }
    function select(i){
      buttons.forEach((b,j)=>b.setAttribute("aria-pressed",String(j===i)));info.replaceChildren();
      if(i==null){
        const covered=hours.map(balance).filter(Boolean);
        info.appendChild(element("strong","","Різниця надходження й використання · "+(covered.length?fmt(covered.reduce((n,r)=>n+r.v,0))+" кВт·год":"—")));
        const mins=covered.reduce((n,r)=>n+(Date.parse(r.to)-Date.parse(r.from))/60000,0);
        info.appendChild(element("small","subtle","Спільне покриття: "+pretty(mins,1)+" хв · Виберіть годину для перегляду лічильників."));
      }else{
        const h=hours[i],cap=element("div","grid-day-head");add(cap,element("h3","",hourName(h)),makeButton("За добу",()=>select(null)));info.appendChild(cap);
        const grid=element("div","balance-values");
        for(const [k,label,color] of metrics){
          const r=reading(h,k),item=element("div","");item.style.borderColor=color;
          add(item,element("small","",label),element("strong","",fmt(r.value)+(r.value==null?"":" кВт·год")),element("small","subtle",statuses[r.status]));
          grid.appendChild(item);
        }
        info.appendChild(grid);
        const residual=balance(h);
        info.appendChild(element("p","subtle",residual?"Різниця: "+fmt(residual.v)+" кВт·год · "+time(residual.from)+" — "+time(residual.to):"Різниця недоступна: потрібні спільні межові покази всіх лічильників."));
        const details=element("details",""),wrap=element("div","balance-scroll"),table=element("table","data-table"),hr=element("tr","");
        details.appendChild(element("summary","","Прирости лічильників гілок"));
        for(const col of ["Лічильник","Deye №1 · кВт·год","Deye №2 · кВт·год","Разом","Покриття"])cell(hr,"th",col);table.appendChild(hr);
        for(const [k,label] of metrics){
          const r=reading(h,k),tr=element("tr","");
          const a=counterReading(k==="pv"?h.channels?.pv1:h.primary_branch?.[k]),b=counterReading(k==="pv"?h.channels?.pv2:h.secondary_shared?.[k]);
          cell(tr,"th",label);cell(tr,"td",fmt(a.value));cell(tr,"td",fmt(b.value));cell(tr,"td",fmt(r.value));cell(tr,"td",statuses[r.status]);table.appendChild(tr);
        }
        wrap.appendChild(table);details.appendChild(wrap);info.appendChild(details);
      }
      compareRows(i);
    }
    for(const [i,h] of hours.entries()){
      const b=element("button","balance-hour");b.type="button";b.title=hourName(h);b.setAttribute("aria-label","Енергобаланс "+hourName(h));
      for(const offset of [0,3]){
        const half=element("span",offset?"balance-out":"balance-in");
        for(const [k,,color] of metrics.slice(offset,offset+3)){
          const r=reading(h,k);if(r.value==null)continue;
          const bar=element("i","");bar.style.height=(100*Number(r.value)/peak)+"%";bar.style.backgroundColor=color;half.appendChild(bar);
        }
        if(metrics.slice(offset,offset+3).some(([k])=>!["exact","estimated"].includes(reading(h,k).status)))half.classList.add("balance-partial");
        b.appendChild(half);
      }
      b.onclick=()=>select(i);chart.appendChild(b);buttons.push(b);
    }
    const ticks=element("div","balance-ticks");
    for(const i of [0,Math.floor(hours.length/4),Math.floor(hours.length/2),Math.floor(hours.length*3/4),hours.length-1])ticks.appendChild(element("small","",hours[i].label));
    add(frame,axis,chart);
    const scroll=element("div","balance-chart-scroll"),track=element("div","balance-chart-track");track.style.setProperty("--balance-hour-count",String(hours.length));scroll.setAttribute("aria-label","Погодинний енергобаланс, горизонтальне прокручування");add(track,frame,ticks);scroll.appendChild(track);
    add(body,element("p","subtle","Енергія за лічильниками обох Deye · звіт гілок V1 без генератором. Для спільного балансу з генератором виберіть джерело V2 у графіках."),keys,element("small","subtle","Надходження · кВт·год"),scroll,element("small","subtle","Використання · кВт·год · Штрихування — неповний облік"),info,compareBox);select(null);
  }
  toggle.onchange=()=>{hourlyCompare=toggle.checked;refresh();};
  date.onchange=()=>{
    if(!date.value)return;
    const a=parseKyiv(date.value+"T00:00",false),b=parseKyiv(date.value+"T23:59",true);
    if(setRange(a.getTime(),b.getTime()))render();
  };
  refresh();
}

// V2 consumes the same validated range snapshot for the graph, hourly
// ledger and range total; it never calls the old shared-counter reducer.
const siteScope=()=>["native_branch_sum","master_external_ct"].includes(state.trendHistoryScope)?state.trendHistoryScope:null;
const scopeText=s=>s==="native_branch_sum"?"сума нативних гілок мережі":"зовнішній CT MASTER";
function siteSummaryCard(host,summary,scope,range){
  const M=root.RakursV7Model,fmt=v=>v==null?"—":pretty(Number(v),3)+" кВт·год";
  host.dataset.gridScope=scope;
  if(summary.exact){
    host.dataset.startUtc=new Date(range.start).toISOString();
    host.dataset.endUtc=new Date(range.end).toISOString();
    host.dataset.coverageState=summary.state;
  }
  add(host,element("p","subtle","V2 · "+scopeText(scope)+" · Генератор · "+time(new Date(range.start).toISOString())+" — "+time(new Date(range.end).toISOString())),
    element("p","subtle","Покриття: "+(summary.coverage==null?"—":pretty(summary.coverage,2)+"%")+" · "+pretty(summary.covered/3600,3)+" із "+pretty(summary.elapsed/3600,3)+" год. Енергія лише за покритими відрізками."));
  for(const [i,[,,name]] of M.SITE_ENERGY_KEYS.entries()){const row=element("div","product-phase-row");add(row,element("span","",name),element("strong","",fmt(summary.values[i])));host.appendChild(row);}
  for(const [name,v] of [["Надходження",summary.incoming],["Використання",summary.outgoing],["Нев'язка",summary.residual]]){const row=element("div","product-phase-row");add(row,element("span","",name),element("strong","",fmt(v)));host.appendChild(row);}
  host.appendChild(element("p","subtle","Фізична межа і напрямки не підтверджені. Нев'язка не є виміряними втратами. Часткове покриття не масштабується."));
}
function gridComparison(host,site){
  const M=root.RakursV7Model;
  let view;
  try{view=M.siteGridComparison(site);}
  catch(_){host.appendChild(element("p","subtle","Порівняння мережі недоступне. Перевірте обидва джерела й межі архіву."));return;}
  const details=element("details","site-grid-comparison");
  const fmt=v=>v===null?"—":pretty(Number(v),6)+" кВт·год";
  const title=element("summary","","Мережа · сума гілок і CT MASTER · різниця "+fmt(view.totals[4]));
  add(details,title,element("p","subtle","Повне покриття обох джерел у "+view.matched+" із "+view.rows.length+
    " інтервалів. Враховано "+pretty(Number(view.seconds),6)+" с. Виключено "+pretty(Number(view.excluded),6)+" с цілих інтервалів із неповним покриттям."));
  const labels=["Сума гілок · імпорт мінус експорт","CT MASTER · імпорт мінус експорт",
    "Нев’язка · сума гілок","Нев’язка · CT MASTER","Різниця обміну з мережею","Різниця нев’язок"];
  for(const [i,value] of view.totals.entries()){
    const row=element("div","product-phase-row");row.dataset.gridValue=String(i);
    add(row,element("span","",labels[i]),element("strong","",fmt(value)));details.appendChild(row);
  }
  const status=!view.matched?"Немає спільних повних інтервалів.":view.drift?
    "Є розбіжності інших потоків або балансу в "+view.drift+" інтервалах.":"Інші потоки збігаються в межах 10⁻⁹ кВт·год на інтервал.";
  add(details,element("p","subtle","Різниця = сума гілок мінус CT MASTER. "+status+" Фізична межа обліку не підтверджена."));
  const save=element("button","rv7-range","CSV порівняння мережі");save.type="button";
  save.onclick=()=>saveEnergyCsv(M.siteGridCsv(view),"rakurs-grid-comparison.csv");
  details.appendChild(save);host.appendChild(details);
}
function saveEnergyCsv(csv,file){
  const url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
  const a=element("a","");a.href=url;a.download=file;
  document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function renderSiteHourly(host,cycle,range,scope){
  const body=element("div","balance-body");
  add(host,element("h2","","Погодинний енергобаланс"),element("p","subtle","V2 · вибраний проміжок графіків, години Києва, включно з неповними крайніми годинами. "+scopeText(scope)),body);
  body.appendChild(element("p","subtle","Очікування спільного набору графіків V2…"));
  readSiteHistory(range,scope,cycle).then(site=>{
    if(!current(cycle)||!host.isConnected)return;
    const M=root.RakursV7Model,hours=M.siteHourly(site),total=M.siteEnergySummary(site.scenario.buckets);
    const actual={start:Date.parse(hours[0].start),end:Date.parse(hours.at(-1).end)};
    const download=element("button","rv7-range","CSV погодинного балансу V2");
    download.type="button";download.dataset.gridScope=scope;
    download.onclick=()=>saveEnergyCsv(M.siteHourlyCsv(site),"rakurs-hourly-"+scope+".csv");
    const colors=["#e5ad26","#4382d2","#198b80","#a777d5","#67778f","#9c78bc","#44b7ac","#b78945"];
    const names=M.SITE_ENERGY_KEYS.map(x=>x[2]),keys=element("div","balance-key");
    names.forEach((name,i)=>{const swatch=element("i","");swatch.style.backgroundColor=colors[i];const item=element("span","");add(item,swatch,document.createTextNode(name));keys.appendChild(item);});
    const peak=Math.max(.01,...hours.flatMap(h=>[h.incoming??0,h.outgoing??0]));
    const axis=element("div","balance-y"),chart=element("div","balance-bars"),frame=element("div","balance-frame"),ticks=element("div","balance-ticks"),info=element("div","balance-info"),buttons=[];
    for(const v of [peak,0,peak])axis.appendChild(element("small","",pretty(v,2)));
    function pick(i){
      buttons.forEach((b,j)=>b.setAttribute("aria-pressed",String(i===j)));
      info.replaceChildren();
      if(i===null){siteSummaryCard(info,total,scope,actual);return;}
      const h=hours[i];siteSummaryCard(info,h,scope,{start:Date.parse(h.start),end:Date.parse(h.end)});
      info.prepend(element("strong","",M.kyivHour(h.start)+" — "+M.kyivHour(h.end)));
      const reset=element("button","rv7-range","За вибраний період");reset.type="button";reset.onclick=()=>pick(null);info.appendChild(reset);
    }
    hours.forEach((h,i)=>{
      const btn=element("button","balance-hour");btn.type="button";btn.dataset.state=h.state;btn.title=localValue(new Date(h.start)).slice(0,10)+" · "+M.kyivHour(h.start)+" — "+M.kyivHour(h.end)+" · "+(h.state==="missing"?"немає даних":pretty(h.coverage,2)+"%");btn.setAttribute("aria-label",btn.title);
      for(const offset of [0,4]){
        const half=element("span",offset?"balance-out":"balance-in");
        h.values.slice(offset,offset+4).forEach((value,j)=>{if(value===null)return;const bar=element("i","");bar.style.height=(100*value/peak)+"%";bar.style.backgroundColor=colors[offset+j];half.appendChild(bar);});
        if(h.covered<h.elapsed)half.classList.add("balance-partial");
        btn.appendChild(half);
      }
      btn.onclick=()=>pick(i);chart.appendChild(btn);buttons.push(btn);
    });
    for(const i of [...new Set([0,Math.floor(hours.length/4),Math.floor(hours.length/2),Math.floor(hours.length*3/4),hours.length-1])])ticks.appendChild(element("small","",localValue(new Date(hours[i].start)).slice(-5)));
    const scroll=element("div","balance-chart-scroll"),track=element("div","balance-chart-track");track.style.setProperty("--balance-hour-count",String(hours.length));add(frame,axis,chart);add(track,frame,ticks);scroll.appendChild(track);
    body.replaceChildren();add(body,download,keys,element("small","subtle","Надходження · кВт·год"),scroll,element("small","subtle","Використання · кВт·год · Штрихування — неповне покриття"),info);pick(null);
  }).catch(error=>{if(current(cycle)&&host.isConnected)body.replaceChildren(createEmpty("Погодинний баланс V2 недоступний",String(error.message||"Повторіть запит.")));});
}
async function renderTrends(cycle) {
  addStatusMessage();
  // Only an unanchored first visit needs the latest device timestamps.
  // On a range switch the deck can read the archive immediately. Current
  // readings remain independent and are still required by the comparison.
  const snapshot=fetchParallelDevices(cycle);
  if(!ranges.analysis&&ranges.overview)setRange(ranges.overview.start,ranges.overview.end);
  if(!ranges.analysis){
    const initial=await snapshot;
    if(!current(cycle))return;
    const stamps=initial.flatMap(d=>Object.values(d.values||{}).map(r=>Date.parse(r.observed_at_utc))).filter(Number.isFinite);
    const latest=stamps.length?Math.max(...stamps):Date.now();
    setRange(latest-24*3600000,latest);
  }
  main.appendChild(rangeEditor(ranges.analysis,render));
  // Shared aggregates and paired samples never open a single device record.
  const trends=renderTrendDeck(cycle,72,false);
  await Promise.all([trends,renderTrendDetails(cycle,snapshot,trends)]);
}
async function renderTrendDetails(cycle,snapshot,trends){
  const devices=await snapshot.catch(()=>[]);
  if(!current(cycle))return;
  const energy=element("section","product-analytics product-counter-report");
  const comparison=renderComparativeAnalytics(cycle,devices,energy,trends);
  const balance=element("section","product-analytics hourly-balance");main.appendChild(balance);
  const scope=siteScope();
  if(scope)renderSiteHourly(balance,cycle,ranges.analysis,scope);else renderHourlyBalance(balance,cycle,ranges.analysis);
  // Mount independent sections synchronously; keep profile network loading
  // intersection-driven. A slow counter report cannot hide other controls.
  const energyProfile=element("section","product-analytics rakurs-energy-section");
  main.appendChild(energyProfile);renderEnergyProfile(energyProfile,cycle,ranges.analysis.end,true);
  main.appendChild(energy);
  await Promise.allSettled([comparison]);
}

// Independent report comparison and observed energy counters, on existing Graphs route.
async function renderComparativeAnalytics(cycle,devices,energy,trends){
  const panelRoot=element("section","product-analytics product-device-comparison");
  const head=element("div","product-analytics-head");
  add(head,element("h2","","Порівняння Deye №1 і №2"),element("p","subtle","Спільний часовий інтервал і масштаб; окремі звіти обох Deye, не системні підсумки."));
  const controls=element("div","product-analytics-controls");
  const selector=element("select","");selector.setAttribute("aria-label","Показник порівняння");
  const keys=[["pv_power","Генерація PV","кВт"],["load_power","Навантаження","кВт"],["battery_power","Потужність АКБ","кВт"],["battery_soc","SOC","%"],["grid_power","Мережа","кВт"],["output_power","Вихід інвертора","кВт"],["inverter_temperature","Температура","°C"],["pv1_power","MPPT 1","кВт"],["pv2_power","MPPT 2","кВт"],["grid_l1_voltage","Напруга L1","В"],["grid_l2_voltage","Напруга L2","В"],["grid_l3_voltage","Напруга L3","В"],["output_l1_voltage","Вихідна напруга L1","В"],["output_l2_voltage","Вихідна напруга L2","В"],["output_l3_voltage","Вихідна напруга L3","В"],["output_frequency","Вихідна частота","Гц"],["output_l1_current","Струм L1","А"],["output_l2_current","Струм L2","А"],["output_l3_current","Струм L3","А"]];
  // Only local numeric channels; never compare MASTER-only CT/BMS/GEN
  // as though they were independent physical sources on both inverters.
  const localMetric=k=>/^(?:pv[12]_(?:power|voltage|current)|grid_l[123]_(?:voltage|power|current)|ct[123]_(?:power|current)|load_(?:consumption_)?l[123]_(?:power|voltage|current)|output_l[123]_(?:voltage|power|current)|grid_frequency|output_frequency|inverter_temperature|inverter_power|battery_voltage|battery_current|battery_temperature)$/.test(k);
  for(const signal of state.verified||[])if(localMetric(signal.signal_key)&&signal.unit&&!keys.some(x=>x[0]===signal.signal_key))keys.push([signal.signal_key,signal.label_uk||signal.signal_key,signal.unit]);
  for(const [key,label] of keys){const opt=element("option","",label);opt.value=key;selector.appendChild(opt);}
  selector.value="pv_power";
  add(controls,selector);const body=element("div","product-comparison-grid");
  add(panelRoot,head,controls,body);main.appendChild(panelRoot);
  add(energy,element("h2","","Звіт накопичувальних лічильників"),element("p","subtle","Зведення системи та деталізація інверторів. Не повний баланс без підтвердженого покриття."));
  const period=element("select","");period.setAttribute("aria-label","Період енергетичного звіту");
  for(const [value,label] of [["range","Вибраний період"],["day","Доба"],["month","Місяць"],["year","Рік"],["all","Весь час"]]){const opt=element("option","",label);opt.value=value;period.appendChild(opt);}period.value="range";
  const totals=element("div","product-comparison-grid");add(energy,period,totals);
  if(!current(cycle))return;
  if(!devices?.length){body.appendChild(createEmpty("Немає інверторів","Порівняння недоступне."));totals.appendChild(createEmpty("Немає інверторів","Звіт недоступний."));period.disabled=true;return;}
  let requestNo=0,energyNo=0,passportRead;
  async function compare(){
    const token=++requestNo,metric=keys.find(x=>x[0]===selector.value)||keys[0];
    body.replaceChildren(element("p","subtle","Читання архіву…"));
    const dates=devices.flatMap(d=>Object.values(d.values||{}).map(r=>Date.parse(r.observed_at_utc))).filter(Number.isFinite);
    if(!dates.length){body.replaceChildren(createEmpty("Немає часу запису","Неможливо визначити спільний період."));return;}
    const {start,end}=ranges.analysis;
    const core=["pv_power","load_power","grid_power","battery_power","battery_soc"].includes(metric[0]);
    const paired=core&&end-start<=600000,aligned=core&&!paired;
    const mode=paired?"physical_batch_v1":aligned?"common_bucket_mean":"independent_archive";
    const cancelled=()=>!current(cycle)||token!==requestNo;
    const M=root.RakursV7Model;
    const tracker=/^pv([12])_(?:power|voltage|current)$/.exec(metric[0]);
    let selectedDevices=devices;
    if(tracker){
      // Only an explicit MPPT selection needs the passport. Keep other charts independent.
      passportRead??=api("/weather/pv-profile").then(p=>M.installedMppt(p?.topology)).catch(()=>null);
      const installed=await passportRead;
      if(cancelled())return;
      if(!installed){
        passportRead=null;
        body.textContent="Паспорт підключень MPPT недоступний.";
        return;
      }
      selectedDevices=devices.filter(d=>installed.has(d.slot_no+"-"+tracker[1]));
      if(!selectedDevices.length){body.textContent="Підключених трекерів для цього входу немає.";return;}
    }
    async function common(){
      if(paired){
        const report=await M.loadPairedHistory((a,b)=>api("/history/range?net=1&method=paired-v1&key=load_power&start="+encodeURIComponent(a)+"&end="+encodeURIComponent(b)),start,end,cancelled);
        return selectedDevices.map(d=>({resolution:mode,points:report.series.pv.map(p=>{
          const pair=M.archivePairAt(report,p.timestamp);
          const field=M.archivePairValues(pair,Number(d.slot_no))?.[metric[0]];
          return {observed_at_utc:p.timestamp,value_decimal:field?.value_decimal??null,unit:metric[2],quality:field?"estimated":"missing",source_kind:"physical_batch_coordinate",batch_id:p.batchId,sample_times_utc:field?[field.observed_at_utc]:[],breakBefore:p.breakBefore};
        })}));
      }
      const report=await readTrendAligned({start,end},cycle,!["pv_power","battery_soc"].includes(metric[0]));
      if(cancelled())throw Error("Cancelled history");
      return selectedDevices.map(d=>{
        const slot=Number(d.slot_no);
        if(![1,2].includes(slot))throw Error("Invalid comparison slot");
        const ch=metric[0]==="battery_soc"?"soc":metric[0].slice(0,-6);
        const source=ch==="soc"?(slot===1?"soc":"soc-other"):ch+slot;
        return M.commonHistoryRows({[ch]:report[source]},metric[0]);
      });
    }
    const history=paired||aligned?common().then(rows=>rows.map(value=>({status:"fulfilled",value})),reason=>selectedDevices.map(()=>({status:"rejected",reason}))):Promise.allSettled(selectedDevices.map(d=>api("/history/range?device="+encodeURIComponent(d.device_key)+"&key="+metric[0]+"&"+rangeQuery({start,end})+"&resolution=auto")));
    const forecastRequest=metric[0]==="pv_power" && end>=Date.now()-3600000 && start<Date.now()+72*3600000
      ?api("/solar-forecast").catch(()=>null):Promise.resolve(null);
    const [results,data]=await Promise.all([history,forecastRequest]);
    let forecast=[];
    if(data?.state==="available")forecast=(data.arrays||[]).map(a=>({label:"Прогноз PV "+a.slot,key:"pv_power",slot:Number(a.slot),forecast:true,points:(a.hours||[]).filter(h=>Date.parse(h.start_utc)>=start && Date.parse(h.start_utc)<=end).map(h=>({observed_at_utc:h.start_utc,value_decimal:h.kw}))})).filter(l=>l.points.length);
    if(!current(cycle)||token!==requestNo)return;
    clear(body);
    const card=element("article","product-comparison-card product-comparison-full");
    card.dataset.historyMode=mode;
    if(tracker)card.dataset.mppt=tracker[1];
    if(!paired&&!aligned&&selectedDevices.length>1)card.appendChild(element("p","subtle","Локальні звіти обох Deye; час вимірювань може відрізнятися."));
    // Attribute only measured inverter series. Forecasts and site totals have separate scopes.
    const lines=selectedDevices.map((d,i)=>({label:deviceLabel(d,i),key:metric[0],slot:Number(d.slot_no),device_key:d.device_key,points:results[i].status==="fulfilled"?(results[i].value.points||[]):[],failed:results[i].status!=="fulfilled"}));
    const units=[...new Set(lines.flatMap(l=>l.points.map(p=>p.unit).filter(Boolean)))];
    if(units.length>1)card.appendChild(createEmpty("Різні одиниці вимірювання","Порівняння потребує однакових одиниць."));
    else {
      const shared=["load_power","grid_power","battery_power","battery_soc"].includes(metric[0]);
      const primary=lines[0];
      const shown=lines;
      card.appendChild(multiDeviceChart(shown.map((line,i)=>({...line,...(!paired&&!aligned?{archive:{key:metric[0],device:selectedDevices[i].device_key}}:{})})).concat(forecast),units[0]||metric[2],start,end));
      if(shared && lines[1]){
        const valid=p=>p.value_decimal!=null&&p.value_decimal!==""&&Number.isFinite(Number(p.value_decimal));
        const other=new Map(lines[1].points.filter(valid).map(p=>[p.observed_at_utc,Number(p.value_decimal)]));
        let maximum=0,paired=0;
        for(const p of primary.points)if(valid(p)&&other.has(p.observed_at_utc)){
          maximum=Math.max(maximum,Math.abs(Number(p.value_decimal)-other.get(p.observed_at_utc)));paired++;
        }
        if(paired)card.appendChild(element("p","subtle","Розбіжність · "+paired+" пар · максимум "+pretty(maximum,3)+" "+(units[0]||metric[2])+" за показаними даними."));
      }
    }
    if(lines.some(l=>l.failed))card.appendChild(element("p","subtle","Частина архіву недоступна."));
    if(results.some(r=>r.status==="fulfilled"&&r.value.resolution==="extrema"))card.appendChild(element("p","subtle","Показано піки й мінімуми всього періоду."));
    body.appendChild(card);
  }
  const energyLabels={pv_energy_total:"Генерація PV",load_energy_total:"Споживання",grid_import_total:"Імпорт",grid_export_total:"Експорт",battery_charge_total:"Заряд АКБ",battery_discharge_total:"Розряд АКБ"};
  async function report(){
    const token=++energyNo,selectedPeriod=period.value,range={...ranges.analysis};
    const calendar=["day","month","year"].includes(selectedPeriod);
    const day=localValue(new Date(range.end)).slice(0,10);
    const query=selectedPeriod==="range"?"&"+rangeQuery(range)+"&daily_details=1":calendar?"&date="+day:"";
    const wait=element("p","subtle","Розрахунок за лічильниками…");
    totals.replaceChildren(wait);
    // A slow device counter must not block the independent V2 report.
    const system=systemReport(token,selectedPeriod,range,day);
    const results=await Promise.allSettled(devices.map(d=>api("/energy?device="+encodeURIComponent(d.device_key)+"&period="+selectedPeriod+query)));
    if(!current(cycle)||token!==energyNo)return;
    wait.remove();
    if(selectedPeriod==="range"){
      const chart=element("article","product-comparison-card product-comparison-full");
      chart.appendChild(element("h3","","Сонячна генерація за днями · кВт·год"));
      const readings=results.flatMap((r,i)=>r.status==="fulfilled"?(r.value.daily_details||r.value.daily||[]).map(day=>({...day,label:deviceLabel(devices[i],i)})):[]);
      const valid=row=>row.value!=null&&row.value!==""&&typeof row.value!=="boolean"&&Number.isFinite(Number(row.value))&&Number(row.value)>=0&&row.state!=="future";
      const peak=Math.max(1,...readings.filter(valid).map(r=>Number(r.value)));
      const bars=element("div","period-bars");chart.appendChild(bars);
      for(const row of readings.sort((a,b)=>a.day.localeCompare(b.day))){
        const line=element("div","period-column"),bar=element("div","period-bar");
        const available=valid(row),stateLabel=({future:"Майбутня доба",ongoing:"Поточна доба",partial:"Частина доби",elapsed:"Завершена календарна доба",missing:"Немає запису"})[row.state]||"Покриття не визначено";
        bar.style.height=available?(Number(row.value)/peak*100)+"px":"0px";
        const label=row.day+" · "+row.label;
        line.dataset.state=row.state||"unknown";bar.setAttribute("aria-label",label+" · "+stateLabel+(available?" · "+number(row.value)+" кВт·год":" · немає значення"));
        add(line,element("strong","",available?number(row.value):"—"),bar,element("small","",label),element("small","subtle",stateLabel));if(row.observed_at_utc)line.title="Останній добовий звіт: "+time(row.observed_at_utc);bars.appendChild(line);
      }
      chart.appendChild(element("p","subtle",readings.length?"Останній фактичний добовий звіт у межах вибірки, не підтверджений приріст енергії. Майбутні та відсутні значення не підмінюються нулями.":"Немає добових показів за цей період."));
      totals.appendChild(chart);
    }
    devices.forEach((d,i)=>{
      const card=element("article","product-comparison-card");card.appendChild(element("h3","",deviceLabel(d,i)));
      const r=results[i];
      if(r.status!=="fulfilled"||r.value?.period!==selectedPeriod||(calendar&&r.value.date!==day)){card.appendChild(createEmpty("Розрахунок недоступний","Повторіть вибір періоду."));totals.appendChild(card);return;}
      const data=r.value,records=data.counters||[];
      if(calendar)card.appendChild(element("p","subtle","Період за датою "+day+" · Київ · прирости між фактичними показами"));
      if(data.anchor)card.appendChild(element("p","subtle",time(data.start)+" — "+time(data.anchor)));
      for(const [key,label] of Object.entries(energyLabels)){
        const row=records.find(x=>x.key===key),line=element("div","product-energy-row");
        const value=row?.value!=null?number(row.value)+" "+row.unit:"—";
        add(line,element("span","",label),element("strong","",value),element("small","subtle",Number(row?.decreases)>0?"Зменшення лічильника":row?.samples>=2?time(row.first_at)+" — "+time(row.last_at):"Недостатньо записів"));
        card.appendChild(line);
      }
      totals.appendChild(card);
    });
    await system;
  }
  async function systemReport(token,selectedPeriod,range,day){
    // The system summary is always derived from the server V2 integration.
    // The independent counter reports above remain diagnostic, never a
    // replacement for the system balance. Legacy graph mode is not a
    // physical boundary selection: identify the native branch hypothesis.
    const scope=siteScope()||"native_branch_sum";
    const summary=element("article","product-comparison-card product-comparison-full product-balance");
    summary.dataset.energyMethod="site_v2";summary.dataset.gridScope=scope;
    summary.appendChild(element("h3","","Зведення енергосистеми"));totals.prepend(summary);
    summary.appendChild(element("p","subtle","Очікування звіту V2…"));
    try{
      const M=root.RakursV7Model;
      if(selectedPeriod==="range"){
        if(!Number.isFinite(range.start)||!Number.isFinite(range.end)||range.end<=range.start||range.end-range.start>25*3600000){
          summary.replaceChildren(element("h3","","Зведення енергосистеми"),element("p","subtle","Зведення V2: довільний інтервал до 25 годин. Для довших періодів виберіть добу, місяць або рік. Лічильники гілок не підставляються."));
          return;
        }
        const site=await readSiteHistory(range,scope,cycle);
        if(!current(cycle)||token!==energyNo)return;
        summary.replaceChildren(element("h3","","Зведення енергосистеми"));
        const buckets=site.scenario.buckets;
        siteSummaryCard(summary,M.siteEnergySummary(buckets),scope,{start:Date.parse(buckets[0].start),end:Date.parse(buckets.at(-1).end)});
        gridComparison(summary,site);
      }else if(["day","month","year"].includes(selectedPeriod)){
        const data=await api("/parallel/site-rollup?"+new URLSearchParams({date:day,period:selectedPeriod}));
        if(!current(cycle)||token!==energyNo)return;
        if(data?.period!==selectedPeriod||data?.date!==day)throw Error("Невідповідний період V2");
        const view=M.siteRollupView(data,scope);
        summary.replaceChildren(element("h3","","Зведення енергосистеми"));
        siteSummaryCard(summary,{coverage:view.coverage,covered:view.covered,elapsed:view.elapsed,values:view.rows.slice(0,8).map(r=>r.raw),incoming:view.rows[8].raw,outgoing:view.rows[9].raw,residual:view.rows[10].raw},scope,{start:Date.parse(data.first),end:Date.parse(data.last)});
      }else{
        summary.replaceChildren(element("h3","","Зведення енергосистеми"),element("p","subtle","V2 не підсумовує весь архів без підтвердженого покриття. Виберіть календарний період."));
      }
    }catch(error){if(current(cycle)&&token===energyNo)summary.replaceChildren(element("h3","","Зведення енергосистеми"),createEmpty("Зведення V2 недоступне",String(error.message||"Повторіть запит.")));}
  }
  selector.addEventListener("change",compare);period.addEventListener("change",report);
  // Counter reports must not compete with the first paint of the time series.
  // Explicit user selection can still start a report immediately.
  totals.appendChild(element("p","subtle","Очікування завантаження основних графіків…"));
  await Promise.allSettled([compare(),Promise.resolve(trends).then(()=>{if(current(cycle)&&energyNo===0)return report();})]);
}
    return Object.freeze({renderTrends});
  }
  root.RakursTrendRoutes=Object.freeze({create});
})(window);
