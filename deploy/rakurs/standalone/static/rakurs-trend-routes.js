"use strict";
/* Route-local analytics, with shared range and API ownership in the core. */
(function(root){
  function create({main,state,api,current,addStatusMessage,section,element,add,clear,time,number,pretty,createEmpty,settingsField,localValue,parseKyiv,setRange,rangeQuery,rangeEditor,openArchivePoint,renderTrendDeck,renderEnergyProfile,multiDeviceChart,deviceLabel,fetchParallelDevices,render,ranges}){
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
    if(!raw)return {value:null,status:"missing"};
    if(raw.value==null)return {...raw,value:null};
    const v=raw.value,a=Date.parse(raw.first_at),b=Date.parse(raw.last_at);
    if(!["full","partial"].includes(raw.status)||!["number","string"].includes(typeof v)||String(v).trim()===""||
       !Number.isFinite(Number(v))||Number(v)<0||!Number.isFinite(a)||!Number.isFinite(b)||a>=b)return {...raw,value:null,status:"invalid"};
    return {...raw,value:Number(v)};
  }
  function pv(h){
    const a=counterReading(h.channels?.pv1),b=counterReading(h.channels?.pv2);
    if(a.value===null||b.value===null){
      const status=[a.status,b.status].includes("invalid")?"invalid":[a.status,b.status].includes("reset")?"reset":"missing";
      return {value:null,status};
    }
    if(a.first_at!==b.first_at||a.last_at!==b.last_at)return {value:null,status:"missing"};
    return {...a,status:a.status==="full"&&b.status==="full"?"full":"partial",value:a.value+b.value};
  }
  function reading(h,key){return key==="pv"?pv(h):counterReading(h.channels?.[key]);}
  function balance(h){
    const rows=metrics.map(([k])=>reading(h,k));
    if(rows.some(r=>r.value===null||r.first_at!==rows[0].first_at||r.last_at!==rows[0].last_at))return null;
    return {v:rows.reduce((sum,r,i)=>sum+(i<3?1:-1)*r.value,0),from:rows[0].first_at,to:rows[0].last_at};
  }
  const statuses={missing:"Недостатньо показів",reset:"Лічильник зменшився",invalid:"Некоректний показ або одиниця",partial:"Неповний інтервал",full:"Повна година"};
  let rev=0;
  async function refresh(){
    const token=++rev;
    body.textContent="Читання лічильників…";
    const compare=toggle.checked;
    let data;
    try{data=await api("/energy/hourly?day="+encodeURIComponent(date.value)+"&compare="+(compare?"1":"0"));}
    catch(error){if(current(cycle)&&token===rev)body.textContent="Не вдалося завантажити погодинні покази.";return;}
    if(!current(cycle)||token!==rev)return;
    const hours=data.hours||[];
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
        details.appendChild(element("summary","","Покази лічильників"));
        for(const col of ["Лічильник","Початок · кВт·год","Кінець · кВт·год","Приріст","Покриття"])cell(hr,"th",col);table.appendChild(hr);
        for(const [k,r] of Object.entries(h.channels)){
          const tr=element("tr","");cell(tr,"th",k==="pv1"?"PV · Deye №1":k==="pv2"?"PV · Deye №2":labels[k]);
          for(const [t,v] of [[r.first_at,r.opening],[r.last_at,r.closing]]){
            const td=element("td",""),source=data.sources[k];
            if(t&&source&&v!=null)td.appendChild(makeButton(time(t)+" · "+v,()=>openArchivePoint(source.key,t,source.device)));else td.textContent="—";tr.appendChild(td);
          }
          cell(tr,"td",fmt(r.value));cell(tr,"td",statuses[r.status]);table.appendChild(tr);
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
        if(metrics.slice(offset,offset+3).some(([k])=>reading(h,k).status!=="full"))half.classList.add("balance-partial");
        b.appendChild(half);
      }
      b.onclick=()=>select(i);chart.appendChild(b);buttons.push(b);
    }
    const ticks=element("div","balance-ticks");
    for(const i of [0,Math.floor(hours.length/4),Math.floor(hours.length/2),Math.floor(hours.length*3/4),hours.length-1])ticks.appendChild(element("small","",hours[i].label));
    add(frame,axis,chart);
    add(body,keys,element("small","subtle","Надходження · кВт·год"),frame,ticks,element("small","subtle","Використання · кВт·год · Штрихування — неповний облік"),info,compareBox);select(null);
  }
  toggle.onchange=()=>{hourlyCompare=toggle.checked;refresh();};
  date.onchange=()=>{
    if(!date.value)return;
    const a=parseKyiv(date.value+"T00:00",false),b=parseKyiv(date.value+"T23:59",true);
    if(setRange(a.getTime(),b.getTime()))render();
  };
  refresh();
}

async function renderTrends(cycle) {
  addStatusMessage();
  const devices=await fetchParallelDevices(cycle);
  if(!current(cycle))return;
  const stamps=devices.flatMap(d=>Object.values(d.values||{}).map(r=>Date.parse(r.observed_at_utc))).filter(Number.isFinite);
  const latest=stamps.length?Math.max(...stamps):Date.now();
  const gridEnd=Math.floor(latest/300000)*300000;
  if(!ranges.analysis)setRange(ranges.overview?.start??(gridEnd-24*3600000),ranges.overview?.end??gridEnd);
  main.appendChild(rangeEditor(ranges.analysis,render));
  // The Graphs route leads with time series, then comparison and energy
  // accounting. Keep independent reads concurrent and the detailed report
  // below the energy profile; do not make DOM order depend on API latency.
  const trends=renderTrendDeck(cycle,72,false,devices[0]?.device_key);
  const energy=element("section","product-analytics product-counter-report");
  const comparison=renderComparativeAnalytics(cycle,devices,energy);
  const balance=element("section","product-analytics hourly-balance");main.appendChild(balance);
  renderHourlyBalance(balance,cycle,ranges.analysis);
  // Mount independent sections synchronously; keep profile network loading
  // intersection-driven. A slow counter report cannot hide other controls.
  const energyProfile=element("section","product-analytics rakurs-energy-section");
  main.appendChild(energyProfile);renderEnergyProfile(energyProfile,cycle,ranges.analysis.end,true);
  main.appendChild(energy);
  await Promise.allSettled([comparison,trends]);
}

// Independent report comparison and observed energy counters, on existing Graphs route.
async function renderComparativeAnalytics(cycle,devices,energy){
  const panelRoot=element("section","product-analytics product-device-comparison");
  const head=element("div","product-analytics-head");
  add(head,element("h2","","Порівняння Deye №1 і №2"),element("p","subtle","Спільний часовий інтервал і масштаб; окремі звіти обох Deye, не системні підсумки."));
  const controls=element("div","product-analytics-controls");
  const selector=element("select","");selector.setAttribute("aria-label","Показник порівняння");
  const keys=[["pv_power","Генерація PV","кВт"],["load_power","Навантаження","кВт"],["battery_power","Потужність АКБ","кВт"],["battery_soc","SOC","%"],["grid_power","Мережа","кВт"],["output_power","Вихід інвертора","кВт"],["inverter_temperature","Температура","°C"],["pv1_power","MPPT 1","кВт"],["pv2_power","MPPT 2","кВт"],["grid_l1_voltage","Напруга L1","В"],["grid_l2_voltage","Напруга L2","В"],["grid_l3_voltage","Напруга L3","В"],["output_l1_current","Струм L1","А"],["output_l2_current","Струм L2","А"],["output_l3_current","Струм L3","А"]];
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
  let requestNo=0,energyNo=0;
  async function compare(){
    const token=++requestNo,metric=keys.find(x=>x[0]===selector.value)||keys[0];
    body.replaceChildren(element("p","subtle","Читання архіву…"));
    const dates=devices.flatMap(d=>Object.values(d.values||{}).map(r=>Date.parse(r.observed_at_utc))).filter(Number.isFinite);
    if(!dates.length){body.replaceChildren(createEmpty("Немає часу запису","Неможливо визначити спільний період."));return;}
    const {start,end}=ranges.analysis;
    const history=Promise.allSettled(devices.map(d=>api("/history/range?device="+encodeURIComponent(d.device_key)+"&key="+metric[0]+"&start="+encodeURIComponent(new Date(start).toISOString())+"&end="+encodeURIComponent(new Date(end).toISOString().replace(/Z$/,"999Z"))+"&resolution=auto")));
    const forecastRequest=metric[0]==="pv_power" && end>=Date.now()-3600000 && start<Date.now()+72*3600000
      ?api("/solar-forecast").catch(()=>null):Promise.resolve(null);
    const [results,data]=await Promise.all([history,forecastRequest]);
    let forecast=[];
    if(data?.state==="available")forecast=(data.arrays||[]).map(a=>({label:"Прогноз PV "+a.slot,key:"pv_power",slot:Number(a.slot),forecast:true,points:(a.hours||[]).filter(h=>Date.parse(h.start_utc)>=start && Date.parse(h.start_utc)<=end).map(h=>({observed_at_utc:h.start_utc,value_decimal:h.kw}))})).filter(l=>l.points.length);
    if(!current(cycle)||token!==requestNo)return;
    clear(body);
    const card=element("article","product-comparison-card product-comparison-full");
    const lines=devices.map((d,i)=>({label:deviceLabel(d,i),key:metric[0],slot:Number(d.slot_no),points:results[i].status==="fulfilled"?(results[i].value.points||[]):[],failed:results[i].status!=="fulfilled"}));
    const units=[...new Set(lines.flatMap(l=>l.points.map(p=>p.unit).filter(Boolean)))];
    if(units.length>1)card.appendChild(createEmpty("Різні одиниці вимірювання","Порівняння потребує однакових одиниць."));
    else {
      const shared=["load_power","grid_power","battery_power","battery_soc"].includes(metric[0]);
      const primary=lines[0];
      const shown=lines;
      card.appendChild(multiDeviceChart(shown.map((line,i)=>({...line,archive:{key:metric[0],device:devices[i].device_key}})).concat(forecast),units[0]||metric[2],start,end));
      if(shared && lines[1]){
        const valid=p=>p.value_decimal!=null&&p.value_decimal!==""&&Number.isFinite(Number(p.value_decimal));
        const other=new Map(lines[1].points.filter(valid).map(p=>[p.observed_at_utc,Number(p.value_decimal)]));
        let maximum=0,paired=0;
        for(const p of primary.points)if(valid(p)&&other.has(p.observed_at_utc)){
          maximum=Math.max(maximum,Math.abs(Number(p.value_decimal)-other.get(p.observed_at_utc)));paired++;
        }
        if(paired)card.appendChild(element("p","subtle","Розбіжність у завантаженій вибірці · "+paired+" синхронних пар · максимум "+pretty(maximum,3)+" "+(units[0]||metric[2])+". Це не максимум усього сирого архіву."));
      }
    }
    if(lines.some(l=>l.failed))card.appendChild(element("p","subtle","Частина архіву недоступна."));
    if(results.some(r=>r.status==="fulfilled"&&r.value.resolution==="extrema"))card.appendChild(element("p","subtle","Показано піки й мінімуми всього періоду."));
    body.appendChild(card);
  }
  const energyLabels={pv_energy_total:"Генерація PV",load_energy_total:"Споживання",grid_import_total:"Імпорт",grid_export_total:"Експорт",battery_charge_total:"Заряд АКБ",battery_discharge_total:"Розряд АКБ"};
  async function report(){
    const token=++energyNo;
    totals.replaceChildren(element("p","subtle","Розрахунок за лічильниками…"));
    const results=await Promise.allSettled(devices.map(d=>api("/energy?device="+encodeURIComponent(d.device_key)+"&period="+encodeURIComponent(period.value)+(period.value==="range"?"&"+rangeQuery(ranges.analysis):""))));
    if(!current(cycle)||token!==energyNo)return;
    clear(totals);
    if(period.value==="range"){
      const chart=element("article","product-comparison-card product-comparison-full");
      chart.appendChild(element("h3","","Сонячна генерація за днями · кВт·год"));
      const readings=results.flatMap((r,i)=>r.status==="fulfilled"?(r.value.daily||[]).map(day=>({...day,label:deviceLabel(devices[i],i)})):[]);
      const peak=Math.max(1,...readings.map(r=>Number(r.value)));
      const bars=element("div","period-bars");chart.appendChild(bars);
      for(const row of readings.sort((a,b)=>a.day.localeCompare(b.day))){
        const line=element("div","period-column"),bar=element("div","period-bar");
        bar.style.height=(Math.max(0,Number(row.value))/peak*100)+"px";
        const label=row.day+" · "+row.label;
        bar.setAttribute("aria-label",label);
        add(line,element("strong","",number(row.value)),bar,element("small","",label));bars.appendChild(line);
      }
      chart.appendChild(element("p","subtle",readings.length?"Останній показ добового лічильника в кожному дні вибірки.":"Немає добових показів за цей період."));
      totals.appendChild(chart);
    }
    devices.forEach((d,i)=>{
      const card=element("article","product-comparison-card");card.appendChild(element("h3","",deviceLabel(d,i)));
      const r=results[i];
      if(r.status!=="fulfilled"){card.appendChild(createEmpty("Розрахунок недоступний","Повторіть вибір періоду."));totals.appendChild(card);return;}
      const data=r.value,records=data.counters||[];
      if(data.anchor)card.appendChild(element("p","subtle",time(data.start)+" — "+time(data.anchor)));
      for(const [key,label] of Object.entries(energyLabels)){
        const row=records.find(x=>x.key===key),line=element("div","product-energy-row");
        const value=row?.value!=null?number(row.value)+" "+row.unit:"—";
        add(line,element("span","",label),element("strong","",value),element("small","subtle",Number(row?.decreases)>0?"Зменшення лічильника":row?.samples>=2?time(row.first_at)+" — "+time(row.last_at):"Недостатньо записів"));
        card.appendChild(line);
      }
      totals.appendChild(card);
    });
    if(window.RakursV7Model?.pairEnergy){
      const r=window.RakursV7Model.pairEnergy(results.map(x=>x.status==="fulfilled"?x.value:null));
      const summary=element("article","product-comparison-card product-comparison-full product-balance");
      summary.appendChild(element("h3","","Зведення енергосистеми"));
      summary.appendChild(element("p","subtle","Підсумок записів: два PV, спільні вузли враховано один раз."));
      for(const [key,label] of Object.entries(energyLabels)){const item=r.values[key],row=element("div","product-phase-row");add(row,element("span","",label),element("strong","",item?number(item.number)+" кВт·год":"—"));if(item)row.title=time(item.first_at)+" — "+time(item.last_at);summary.appendChild(row);}
      if(r.complete){add(summary,element("p","subtle",time(r.window[0])+" — "+time(r.window[1])),element("strong","","Нерозподілена різниця: "+number(r.residual)+" кВт·год"),element("p","subtle","Різниця не є підтвердженими втратами перетворення."));
        const load=r.values.load_energy_total.number,imp=r.values.grid_import_total.number;
        if(load>0)add(summary,element("p","subtle","Імпорт / споживання: "+number(100*imp/load)+"%. Це співвідношення лічильників, а не автономність: імпорт може заряджати АКБ."));
      }
      else summary.appendChild(element("p","subtle",r.reason));
      totals.prepend(summary);
    }
  }
  selector.addEventListener("change",compare);period.addEventListener("change",report);
  await Promise.allSettled([compare(),report()]);
}
    return Object.freeze({renderTrends});
  }
  root.RakursTrendRoutes=Object.freeze({create});
})(window);
