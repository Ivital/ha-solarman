"use strict";
/* Route-local UI; uses the existing authenticated API and injected helpers. */
(function(root){
  function create({main,state,api,current,section,panel,element,add,clear,pretty,time,createEmpty,fetchParallelDevices,deviceLabel,settingsField,openArchivePoint,svgChart,displayDeviceKey,normalizedTwinDevices,fetchRegisteredProfile}){
async function renderStateTimeline(host,cycle){
  const head=element("div","grid-day-head"),period=element("select",""),lanes=element("div","state-lanes"),detail=element("section","state-detail"),editor=element("details","state-editor");
  period.setAttribute("aria-label","Період історії станів");
  for(const h of [24,72]){const o=element("option","",h===24?"24 години":"3 доби");o.value=String(h);period.appendChild(o);}
  add(head,element("h2","","Історія станів"),period);add(host,head,lanes,detail,editor);
  lanes.textContent="Читання архіву…";
  const [devices,config]=await Promise.all([fetchParallelDevices(cycle),api("/alerts/timeline-rules")]);
  if(!current(cycle))return;
  if(!devices?.length){lanes.textContent="Немає зареєстрованих інверторів.";return;}
  const shared=k=>/^(load_|battery_|grid_)/.test(k);
  const names=new Map((state.verified||[]).map(s=>[s.signal_key,s.label_uk]));
  const specs=[],known=new Set(),latest=devices.flatMap(d=>Object.values(d.values||{})).map(v=>Date.parse(v.observed_at_utc)).filter(Number.isFinite);
  if(!latest.length){lanes.textContent="Немає часу останнього архівного запису.";return;}
  const end=Math.max(...latest);
  function put(key,slot,unit,rule){
    const device=shared(key)?devices[0]:devices.find(d=>Number(d.slot_no)===Number(slot));
    if(!device)return;
    const id=JSON.stringify([key,device.device_key,unit,rule?.direction,rule?.threshold,rule?.hysteresis,rule?.delaySeconds,rule?.maxGapSeconds]);
    if(known.has(id))return;
    known.add(id);
    const label=(shared(key)?"Система":deviceLabel(device))+" · "+(names.get(key)||key);
    specs.push({key,unit,device:device.device_key,label,rule});
  }
  for(const r of config.rules||[])put(r.signal,r.slot,r.unit,{direction:r.direction,threshold:Number(r.threshold),hysteresis:Number(r.hysteresis),delaySeconds:r.delay,maxGapSeconds:r.gap});
  const suggested=devices.map(d=>["inverter_temperature",d.slot_no,"°C"]).concat([["battery_soc",devices[0].slot_no,"%"]]);
  for(const [key,slot,unit] of suggested)if(!specs.some(s=>s.key===key&&s.device===devices.find(d=>d.slot_no===slot)?.device_key))put(key,slot,unit,null);
  editor.appendChild(element("summary","","Додати умову для аналізу архіву"));
  const form=element("div","settings-fields");
  const metrics=(state.verified||[]).filter(x=>["battery_soc","inverter_temperature","battery_temperature","pv_power","load_power","battery_power","grid_frequency","grid_l1_voltage","grid_l2_voltage","grid_l3_voltage"].includes(x.signal_key));
  const metric=settingsField(form,"Показник",metrics.find(x=>x.signal_key==="inverter_temperature")?.signal_key||metrics[0]?.signal_key,"select",metrics.map(x=>[x.signal_key,x.label_uk]));
  const slot=settingsField(form,"Інвертор",devices[0].slot_no,"select",devices.map(d=>[d.slot_no,deviceLabel(d)]));
  const dir=settingsField(form,"Умова","above","select",[["above","Не менше"],["below","Не більше"]]),threshold=settingsField(form,"Поріг","","number");
  const hyst=settingsField(form,"Гістерезис","0","number"),delay=settingsField(form,"Затримка, хв","5","number"),gap=settingsField(form,"Макс. інтервал, хв","30","number");
  const apply=element("button","rv7-range","Показати на шкалі"),validation=element("span","subtle");
  apply.type="button";add(editor,form,apply,validation);
  metric.onchange=()=>{slot.disabled=shared(metric.value);threshold.value="";};metric.onchange();
  const phases={observed:"Є архівні записи",normal:"У межах умови",pending:"Очікування за умовою",active:"Епізод за умовою",unknown:"Немає даних"};
  const legend=element("div","state-key");
  for(const [k,label] of Object.entries(phases))legend.appendChild(element("span","state-key-"+k,label));
  head.after(legend);
  legend.after(element("p","subtle state-provenance","Шкала станів за збереженими записами MySQL. Проміжки без вимірювань позначено окремо."));
  let revision=0;
  async function refresh(){
    const token=++revision,start=end-Number(period.value)*3600000;
    lanes.replaceChildren();detail.replaceChildren();
    const cache=new Map();
    async function records(s){
      const query="/history/range?"+new URLSearchParams({device:s.device,key:s.key,start:new Date(start).toISOString(),end:new Date(end).toISOString().replace(/Z$/,"999Z")});
      let points=[],before="";
      for(let n=0;n<20;n++){
        const page=await api(query+(before?"&before="+encodeURIComponent(before):""));
        if(!current(cycle)||token!==revision)return [];
        points=(page.points||[]).concat(points);
        if(!page.truncated)return points;
        if(!page.next_before||page.next_before===before)break;
        before=page.next_before;
      }
      throw Error("Архів перевищує ліміт. Оберіть коротший період.");
    }
    function inspect(s,points,part,ep){
      const unit=s.unit,r=s.rule;
      detail.replaceChildren(element("h3","",s.label));
      if(part.phase==="unknown"){
        detail.appendChild(element("p","subtle","Немає придатних архівних записів · "+time(new Date(part.a).toISOString())+" — "+time(new Date(part.b).toISOString())));return;
      }
      const a=ep?Date.parse(ep.start):part.a,b=ep?Date.parse(ep.end||ep.last):part.last;
      const valid=points.filter(p=>p.value_decimal!=null&&p.unit===unit);
      const inPart=valid.filter(p=>Date.parse(p.observed_at_utc)>=a&&Date.parse(p.observed_at_utc)<=(ep?Date.parse(ep.last):b));
      if(!inPart.length)return;
      const extreme=inPart.reduce((x,y)=>(r?.direction==="below"?Number(y.value_decimal)<Number(x.value_decimal):Number(y.value_decimal)>Number(x.value_decimal))?y:x);
      const context=Math.max(1800000,(b-a)/3),left=Math.max(start,a-context),right=Math.min(end,b+context);
      const guides=r?[Number(r.threshold)]:[];
      if(r&&r.hysteresis>0)guides.push(r.threshold+(r.direction==="above"?-1:1)*r.hysteresis);
      const info=element("p","subtle",ep?("Початок "+time(ep.start)+" · "+(ep.state==="recovered"?"Відновлення "+time(ep.end):"Останнє підтвердження "+time(ep.last))+" · "+pretty(ep.durationSeconds/60,1)+" хв за архівними записами"):phases[part.phase]);
      const selected=element("strong",""),archive=element("button","rv7-range","Відкрити в архіві");archive.type="button";
      const values=new Map(valid.map(p=>[p.observed_at_utc,p]));
      function choose(t,stamp){const record=values.get(stamp);selected.textContent=time(stamp)+" · "+pretty(Number(record.value_decimal),3)+" "+unit+(["generated","simulated","demo","synthetic"].includes(record.quality)?" · Запис не з обладнання":" · Архівний запис");archive.onclick=()=>openArchivePoint(s.key,stamp,s.device);}
      const chart=svgChart(points.filter(p=>{const t=Date.parse(p.observed_at_utc);return t>=left&&t<=right;}).map(p=>p.unit===unit?p:{...p,value_decimal:null}),unit,{start:left,end:right,guides,highlight:[a,b],maxGap:r?r.maxGapSeconds*1000:undefined,onSelect:choose,key:s.key});
      add(detail,info,chart);
      if(guides.length)detail.appendChild(element("small","subtle","Поріг "+pretty(guides[0],3)+" "+unit+(guides.length>1?" · Межа відновлення "+pretty(guides[1],3)+" "+unit:"")));
      add(detail,selected,archive);chart.showStamp?.(Date.parse(extreme.observed_at_utc),s.key,extreme.observed_at_utc);choose(null,extreme.observed_at_utc);
    }
    const axis=element("div","state-axis");
    for(const t of [start,(start+end)/2,end])axis.appendChild(element("small","",time(new Date(t).toISOString()).slice(0,-3)));
    lanes.appendChild(axis);
    const defaults=[];
    await Promise.all(specs.filter(s=>s.rule||!specs.some(other=>other.rule&&other.key===s.key&&other.device===s.device)).map(async s=>{
      const row=element("div","state-row"),track=element("div","state-track");
      const subtitle=s.rule?" · "+(s.rule.direction==="above"?"≥ ":"≤ ")+pretty(s.rule.threshold,3)+" "+s.unit:"";
      add(row,element("strong","",s.label+subtitle),track);lanes.appendChild(row);
      try{
        const cacheKey=s.device+"/"+s.key;
        if(!cache.has(cacheKey))cache.set(cacheKey,records(s));
        const points=await cache.get(cacheKey);if(!current(cycle)||token!==revision)return;
        const trace=[];
        const input=points.map(p=>p.unit===s.unit?p:{...p,value_decimal:null});
        const durations=input.slice(1).map((p,i)=>Date.parse(p.observed_at_utc)-Date.parse(input[i].observed_at_utc)).filter(n=>n>0).sort((a,b)=>a-b);
        const maxGap=s.rule?s.rule.maxGapSeconds*1000:Math.max(60000,3*(durations[Math.floor((durations.length-1)/2)]||0));
        const episodes=s.rule?window.RakursV7Model.evaluateEpisodes(input,s.rule,(stamp,phase)=>trace.push({t:Date.parse(stamp),phase})): [];
        if(!s.rule)input.forEach(p=>trace.push({t:Date.parse(p.observed_at_utc),phase:p.value_decimal==null?"unknown":"observed"}));
        const parts=[];
        function append(phase,a,b,last){
          if(b<a)return;
          const prev=parts.at(-1);
          if(prev&&prev.phase===phase&&prev.b===a){prev.b=b;prev.last=last;}else parts.push({phase,a,b,last});
        }
        append("unknown",start,trace.length?trace[0].t:end,start);
        trace.forEach(({t,phase},i)=>{
          const next=trace[i+1]?.t??end,separated=!trace[i+1]||next-t>maxGap||trace[i+1].phase==="unknown";
          append(phase,t,separated?t:next,t);
          if(separated&&next>t)append("unknown",t,next,t);
        });
        for(const p of parts.filter(p=>p.b>p.a||p.phase!=="unknown")){
          const b=element("button","state-segment state-"+p.phase);b.type="button";b.style.left=((p.a-start)*100/(end-start))+"%";b.style.width=((p.b-p.a)*100/(end-start))+"%";
          if(p.b===p.a)b.classList.add("state-point");
          b.title=phases[p.phase]+" · "+time(new Date(p.a).toISOString());b.setAttribute("aria-label",s.label+" · "+b.title);
          const ep=p.phase==="active"?episodes.find(e=>Date.parse(e.start)<=p.a&&Date.parse(e.last)>=p.a):null;
          b.onclick=()=>{for(const el of lanes.querySelectorAll('[aria-pressed="true"]'))el.removeAttribute("aria-pressed");b.setAttribute("aria-pressed","true");inspect(s,points,p,ep);};
          track.appendChild(b);defaults.push({b,phase:p.phase,t:p.a});
        }
      }catch(error){track.replaceChildren(element("small","",error.message||"Архів недоступний"));}
    }));
    if(current(cycle)&&token===revision)defaults.sort((a,b)=>Number(b.phase==="active")-Number(a.phase==="active")||Number(a.phase==="unknown")-Number(b.phase==="unknown")||b.t-a.t)[0]?.b.click();
  }
  apply.onclick=()=>{
    const m=metrics.find(x=>x.signal_key===metric.value),values=[threshold,hyst,delay,gap].map(i=>i.value.trim()===""?NaN:Number(i.value));
    if(!m||!values.every(Number.isFinite)||values[1]<0||values[2]<0||values[3]<=0){validation.textContent="Перевірте поріг, гістерезис та інтервали.";return;}
    put(m.signal_key,Number(slot.value),m.unit,{direction:dir.value,threshold:values[0],hysteresis:values[1],delaySeconds:values[2]*60,maxGapSeconds:values[3]*60});
    validation.textContent="";editor.open=false;refresh();
  };
  period.onchange=refresh;await refresh();
}

function renderAlertCenter(cycle){
  const box=element("section","product-analytics product-alert-center");box.appendChild(element("h2","","Оперативна діагностика"));
  const body=element("div","");box.appendChild(body);main.appendChild(box);
  const refresh=element("button","more-button","Оновити стан");refresh.type="button";box.appendChild(refresh);
  let revision=0;
  async function load(){
    const token=++revision;refresh.disabled=true;
    try{
      const data=await api("/alerts");if(!current(cycle)||token!==revision)return;clear(body);
      const recent=data.state==="running",labels={running:"Монітор працює",stale:"Монітор не оновлюється",not_installed:"Фоновий монітор не встановлено",unavailable:"Стан монітора недоступний"};
      add(body,element("strong","",labels[data.state]||"Стан невідомий"),element("p","subtle",data.checked_at_utc?"Перевірено: "+time(data.checked_at_utc):"Немає завершеного циклу"));
      const phase={normal:"Норма",pending:"Очікування затримки",active:"Активний епізод",unknown:"Немає даних"};
      for(const r of data.rules||[]){const row=element("div","product-energy-row");add(row,element("span","",r.label),element("strong","",recent?(phase[r.phase]||"Невідомо"):"Стан застарів"));if(r.start)row.appendChild(element("small","subtle","Початок: "+time(r.start)));body.appendChild(row);}
      const events=element("details","");events.appendChild(element("summary","","Останні переходи стану"));
      const status={active:"Виникнення",recovered:"Відновлення",unknown:"Перервано — стан невідомий"};
      for(const item of (data.events||[]).slice().reverse()){const row=element("div","product-energy-row");add(row,element("span","",item.label),element("strong","",status[item.kind]||item.kind),element("small","subtle",time(item.at)+(item.start?" · початок: "+time(item.start):"")));events.appendChild(row);}
      if(!(data.events||[]).length)events.appendChild(element("p","subtle","Переходів ще немає."));
      body.appendChild(events);
    }catch(_error){if(current(cycle)&&token===revision)body.replaceChildren(createEmpty("Монітор недоступний","Оновіть стан."));}
    finally{refresh.disabled=false;}
  }
  refresh.addEventListener("click",load);load();
}
async function renderEvents(cycle) {
  section("Журнал подій", "Події обладнання та підтверджені операції імпорту MySQL");
  const timeline=element("section","product-analytics state-timeline");main.appendChild(timeline);
  renderStateTimeline(timeline,cycle).catch(()=>{if(current(cycle))timeline.replaceChildren(createEmpty("Історія станів недоступна","Оновіть сторінку, щоб повторити читання."));});
  renderAlertCenter(cycle);
  const summary = element("div", "event-summary");
  const deviceCard = element("div", "event-count-card");
  const batchCard = element("div", "event-count-card");
  add(deviceCard, element("strong", "", "…"),
    element("span", "", "Записи вибірки обладнання"));
  add(batchCard, element("strong", "", "…"),
    element("span", "", "Операції завантаження"));
  add(summary, deviceCard, batchCard);
  main.appendChild(summary);

  const eventPanel = panel("Події обладнання",
    "Фактичні записи журналу пристрою. Звичайні вимірювання не вважаються аваріями.");
  const deviceBody = element("div", "events-list");
  eventPanel.appendChild(deviceBody);
  main.appendChild(eventPanel);

  const batchPanel = panel("Історія завантажень",
    "Системні записи з rakurs_ingest_batches. Це не аварії Deye.");
  const batchBody = element("div", "events-list");
  batchPanel.appendChild(batchBody);
  main.appendChild(batchPanel);

  const filters=element("div","product-analytics-controls event-filter");
  const severity=element("select","");severity.setAttribute("aria-label","Важливість подій");
  const device=element("select","");device.setAttribute("aria-label","Пристрій подій");
  const period=element("select","");period.setAttribute("aria-label","Період подій");
  function opt(select,value,label){const o=element("option","",label);o.value=value;select.appendChild(o);}
  for(const [v,l] of [["","Усі рівні"],["critical","Аварії"],["warning","Попередження"],["info","Інформація"]])opt(severity,v,l);
  opt(device,"","Усі пристрої");for(const [v,l] of [["","Увесь час"],["24","24 години"],["168","7 діб"],["720","30 діб"]])opt(period,v,l);
  const previous=element("button","more-button","Назад"),next=element("button","more-button","Далі");previous.type=next.type="button";previous.disabled=true;next.disabled=true;
  add(filters,severity,device,period,previous,next);eventPanel.appendChild(filters);
  let offset=0,revision=0,anchor=Date.now();
  async function loadEvents(){const token=++revision;const query=new URLSearchParams({limit:"50",offset:String(offset),end:new Date(anchor).toISOString()});previous.disabled=next.disabled=true;if(severity.value)query.set("severity",severity.value);if(device.value)query.set("device",device.value);if(period.value)query.set("start",new Date(anchor-Number(period.value)*3600000).toISOString());
  const events=await api("/events?"+query.toString()).then(value=>({status:"fulfilled",value}),()=>({status:"rejected"}));
  if(!current(cycle)||token!==revision)return;clear(deviceBody);previous.disabled=offset===0;next.disabled=events.status!=="fulfilled"||!events.value.has_more;
  if (events.status !== "fulfilled") {
    deviceCard.childNodes[0].textContent = "—";
    deviceBody.appendChild(createEmpty("Журнал недоступний",
      "Не вдалося прочитати rakurs_device_events."));
  } else {
    const items = events.value.events || [];
    deviceCard.childNodes[0].textContent = String(offset+items.length)+(events.value.has_more?"+":"");
    if (!items.length) {
      deviceBody.appendChild(createEmpty("Подій обладнання поки немає",
        "Для цього пристрою у MySQL немає зафіксованих повідомлень чи аварій."));
    }
    for (const record of items) {
      const row = element("article", "event-row");
      const level = String(record.severity || "info").toLowerCase();
      row.className += " event-" + (/^(error|critical|alarm)$/.test(level) ?
        "critical" : /^(warning|warn)$/.test(level) ? "warning" : "info");
      const marker = element("span", "event-mark", "●");
      const info = element("div", "event-description");
      add(info, element("strong", "", record.message || record.event_code || "Подія"),
        element("small", "", (record.event_code || "Без коду") +
          " · " + displayDeviceKey(record.device_key)));
      const stamp = element("div", "event-stamp");
      add(stamp, element("span", "event-severity", level),
        element("time", "", time(record.observed_at_utc)));
      add(row, marker, info, stamp);
      deviceBody.appendChild(row);
    }
  }
  }
  for(const filter of [severity,device,period])filter.addEventListener("change",()=>{offset=0;anchor=Date.now();loadEvents();});previous.addEventListener("click",()=>{offset=Math.max(0,offset-50);loadEvents();});next.addEventListener("click",()=>{offset+=50;loadEvents();});
  const responses=await Promise.allSettled([loadEvents(),api("/batches"),fetchRegisteredProfile()]);
  if(!current(cycle))return;
  const batches=responses[1];if(responses[2].status==="fulfilled")for(const [i,d] of normalizedTwinDevices(responses[2].value.devices).entries())opt(device,d.device_key,deviceLabel(d,i));
  if (batches.status !== "fulfilled") {
    batchCard.childNodes[0].textContent = "—";
    batchBody.appendChild(createEmpty("Журнал завантажень недоступний",
      "Не вдалося прочитати rakurs_ingest_batches."));
  } else {
    const items = batches.value.batches || [];
    batchCard.childNodes[0].textContent = String(items.length);
    if (!items.length) {
      batchBody.appendChild(createEmpty("Завантаження не зафіксовані",
        "У журналі імпорту поки немає записів."));
    }
    for (const batch of items) {
      const row = element("article", "event-row event-batch");
      const code = String(batch.error_code || "");
      const imported = batch.status === "generated";
      const title = code === "DEYE_HISTORY_72H_V1" ?
        "Додано історію вимірювань за 72 години" :
        imported ? "Завантажено записи MySQL" :
        "Операція завантаження: " + (batch.status || "невідомо");
      const accepted = batch.accepted_count ?? 0;
      const received = batch.received_count ?? 0;
      const rejected = batch.rejected_count ?? 0;
      const marker = element("span", "event-mark", "↓");
      const info = element("div", "event-description");
      add(info, element("strong", "", title),
        element("small", "", "Прийнято: " + accepted +
          " · Отримано: " + received + " · Відхилено: " + rejected));
      const stamp = element("div", "event-stamp");
      add(stamp, element("span", "event-severity", "MySQL"),
        element("time", "", time(batch.finished_at_utc || batch.started_at_utc)));
      add(row, marker, info, stamp);
      batchBody.appendChild(row);
    }
  }
  const note = element("p", "events-note",
    "Відсутність записів у журналі подій не доводить, що аварій не було: " +
    "потрібне підключене джерело подій та його опитування.");
  main.appendChild(note);

}
    return Object.freeze({renderEvents});
  }
  root.RakursEventRoutes=Object.freeze({create});
})(window);
