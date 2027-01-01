"use strict";
/* Route-local UI; uses the existing authenticated API and injected helpers. */
(function(root){
  function create({main,state,api,current,section,panel,element,add,clear,pretty,time,createEmpty,fetchParallelDevices,deviceLabel,settingsField,openArchivePoint,svgChart,displayDeviceKey,normalizedTwinDevices,fetchRegisteredProfile}){
async function renderStateTimeline(host,cycle){
  const head=element("div","grid-day-head"),period=element("select",""),lanes=element("div","state-lanes"),detail=element("section","state-detail"),editor=element("details","state-editor");
  period.setAttribute("aria-label","Період історії станів");
  for(const [h,label] of [[24,"24 години"],[72,"3 доби"],[168,"7 діб"]]){const o=element("option","",label);o.value=String(h);period.appendChild(o);}
  period.title="До 7 діб, не більше 100 000 сирих записів на ряд; без інтерполяції."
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
  legend.after(element("p","subtle state-provenance","Шкала станів за збереженими записами MySQL. Проміжки без вимірювань позначено окремо. Умови тут застосовуються ретроспективно; вони не є журналом оперативних спрацювань монітора."));
  let revision=0;
  async function refresh(){
    const token=++revision,start=end-Number(period.value)*3600000;
    lanes.replaceChildren();detail.replaceChildren();
    lanes.dataset.historyStatus="loading";lanes.dataset.historyHours=period.value;
    const cache=new Map();
    async function records(s){
      const query="/history/range?"+new URLSearchParams({purpose:"state-timeline-v1",device:s.device,key:s.key,start:new Date(start).toISOString(),end:new Date(end).toISOString().replace(/Z$/,"999Z")});
      let points=[],before="";
      for(let n=0;n<20;n++){
        if(!current(cycle)||token!==revision)return [];
        const page=await api(query+(before?"&before="+encodeURIComponent(before):""));
        if(!current(cycle)||token!==revision)return [];
        if(page.data_source!=="mysql"||!Array.isArray(page.points)||page.state==="unavailable")throw Error("Архів недоступний");
        points=page.points.concat(points);
        if(points.length>100000)throw Error("Архів перевищує ліміт. Оберіть коротший період.");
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
    const activeSpecs=specs.filter(s=>s.rule||!specs.some(other=>other.rule&&other.key===s.key&&other.device===s.device));
    async function drawSpec(s){
      const row=element("div","state-row"),track=element("div","state-track");
      const subtitle=s.rule?" · "+(s.rule.direction==="above"?"≥ ":"≤ ")+pretty(s.rule.threshold,3)+" "+s.unit:"";
      add(row,element("strong","",s.label+subtitle),track);lanes.appendChild(row);
      try{
        const cacheKey=s.device+"/"+s.key;
        if(!cache.has(cacheKey))cache.set(cacheKey,records(s));
        const points=await cache.get(cacheKey);if(!current(cycle)||token!==revision)return;
        row.dataset.historySamples=String(points.length);row.dataset.historyDevice=s.device;row.dataset.historySignal=s.key;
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
      }catch(error){row.dataset.historyError="true";track.replaceChildren(element("small","",error.message||"Архів недоступний"));}
    }
    // Bound concurrent raw archive reads and stop obsolete selections.
    if(Number(period.value)<=72)await Promise.all(activeSpecs.map(drawSpec));
    else for(let i=0;i<activeSpecs.length;i+=2){if(!current(cycle)||token!==revision)return;await Promise.all(activeSpecs.slice(i,i+2).map(drawSpec));}
    if(current(cycle)&&token===revision){
      lanes.dataset.historyStatus=lanes.querySelector("[data-history-error]")?"partial":"ready";
      defaults.sort((a,b)=>Number(b.phase==="active")-Number(a.phase==="active")||Number(a.phase==="unknown")-Number(b.phase==="unknown")||b.t-a.t)[0]?.b.click();
    }
  }
  apply.onclick=()=>{
    const m=metrics.find(x=>x.signal_key===metric.value),values=[threshold,hyst,delay,gap].map(i=>i.value.trim()===""?NaN:Number(i.value));
    if(!m||!values.every(Number.isFinite)||values[1]<0||values[2]<0||values[3]<=0){validation.textContent="Перевірте поріг, гістерезис та інтервали.";return;}
    put(m.signal_key,Number(slot.value),m.unit,{direction:dir.value,threshold:values[0],hysteresis:values[1],delaySeconds:values[2]*60,maxGapSeconds:values[3]*60});
    validation.textContent="";editor.open=false;refresh();
  };
  period.onchange=refresh;await refresh();
}

function renderChannelHistory(box,cycle){
  const journal=element("details","channel-journal"), controls=element("div","product-analytics-controls");
  const day=element("input",""), slot=element("select",""), status=element("select","");
  const results=element("div","channel-results"), detail=element("div","channel-detail");
  const button=text=>{const b=element("button","more-button",text);b.type="button";return b;};
  const read=button("Завантажити"), download=button("Експорт CSV");
  function choices(select,label,items){
    select.setAttribute("aria-label",label);
    for(const [value,text] of items){const o=element("option","",text);o.value=value;select.appendChild(o);}
  }
  day.type="date";day.required=true;day.setAttribute("aria-label","Доба опитувань за Києвом");
  day.max=new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Kyiv"}).format(new Date());
  day.value=day.max;
  choices(slot,"Канал опитування",[["","Обидва інвертори"],["1","Deye №1"],["2","Deye №2"]]);
  choices(status,"Стан серії збоїв",[["","Усі серії"],["success_observed","Є наступна відповідь"],["unconfirmed","Відновлення не підтверджено"]]);
  download.disabled=true;
  add(controls,day,read,slot,status,download);
  add(journal,element("summary","","Зв’язок з інверторами за добу"),
    element("p","subtle","Парні запити потужності 584–708 за київську добу. Послідовні збої з інтервалом до 45 с об’єднано. Успіх означає підтверджену відповідь в архіві. Стан обладнання оцінюється окремо. Час наведено за Києвом, у CSV — за UTC."),
    controls,detail,results);
  box.appendChild(journal);
  let revision=0,report=null,filtered=[];
  function describe(code){
    const labels={TCP_RECEIVE_TIMEOUT:"Час очікування відповіді вичерпано",TCP_CONNECT_TIMEOUT:"Час підключення вичерпано",
      TCP_SEND_TIMEOUT:"Час передавання вичерпано",modbus_exception:"Виняток Modbus",frame_error:"Помилка кадру",
      fingerprint_missing:"Немає відбитка опитування",frame_missing:"Немає кадру",timeout:"Перевищено час очікування",
      poll_incomplete:"Неповне опитування",invalid_frame:"Невідповідний кадр",invalid_source:"Невідповідне джерело"};
    return labels[code]||(/ECONNRESET$/.test(code)?"З’єднання скинуто":code);
  }
  async function inspect(item,host,b){
    const at=Date.parse(item.start),token=revision;
    const args=new URLSearchParams({start:new Date(at-30000).toISOString(),end:new Date(at+30000).toISOString()});
    b.disabled=true;host.textContent="Читання первинного архіву…";
    try{
      const data=await api("/archive/gaps?"+args);
      if(!current(cycle)||token!==revision||!host.isConnected)return;
      const batch=data.batches?.find(row=>row.batch_id===item.first_uid.slice(0,-3));
      const failure=batch?.failures?.find(f=>f.poll_id===item.first_poll_id&&f.slot===item.slot&&f.frame_id===item.first_frame_id);
      if(data.data_source!=="mysql"||!failure)throw Error();
      host.textContent="Опитування №"+failure.poll_id+" · "+(failure.frame_id?"кадр №"+failure.frame_id:"кадр відсутній")+
        " · регістр "+failure.address+" · "+failure.reason+" · "+item.first_uid;
      host.dataset.poll=String(failure.poll_id);
    }catch(_){if(current(cycle)&&token===revision)host.textContent="Збіг за опитуванням і кадром не підтверджено.";}
    finally{b.disabled=false;}
  }
  function draw(){
    clear(results);filtered=[];download.disabled=true;
    if(!report)return;
    const bySlot=row=>!slot.value||String(row.slot)===slot.value;
    for(const s of report.slots.filter(bySlot)){
      const rate=s.observed?(100*s.accepted/s.observed).toFixed(2).replace(".",",")+" %":"";
      const text=s.observed?s.accepted+" із "+s.observed+" успішних ("+rate+") · відхилено "+s.rejected+
        " · серій "+s.runs+" · пауз понад 45 с між відповідями "+s.gaps_gt_45s+
        (s.longest_gap_s?" · найдовша "+s.longest_gap_s.toFixed(2)+" с":""):"Немає записів за обрану добу";
      const row=element("p","channel-total","Deye №"+s.slot+" · "+text);row.dataset.slot=String(s.slot);results.appendChild(row);
    }
    const p=report.pair;
    if(!slot.value&&p.common)results.appendChild(element("p","subtle","Спільних пар "+p.common+" · понад "+p.limit_s+
      " с — "+p.late+" · зворотний порядок — "+p.reversed+" · без пари у №1 — "+p.only_1+" · у №2 — "+p.only_2));
    filtered=report.incidents.filter(item=>bySlot(item)&&(!status.value||item.state===status.value));
    download.disabled=!filtered.length;
    if(!filtered.length){
      results.appendChild(element("p","subtle","За вибраними фільтрами серій збоїв немає."));return;
    }
    results.appendChild(element("p","subtle","Серій у вибірці та CSV — "+filtered.length));
    let offset=0;
    const more=button("Показати ще");
    function append(){
      more.remove();
      for(const item of filtered.slice(offset,offset+12)){
        const row=element("article","event-row event-warning channel-incident"),info=element("div","event-description");
        const inspectButton=button("Перший запит"), proof=element("small","subtle");
        row.dataset.poll=String(item.first_poll_id);
        inspectButton.onclick=()=>inspect(item,proof,inspectButton);
        const reasons=Object.entries(item.reasons).map(([k,n])=>describe(k)+" × "+n).join(" · ");
        const span=time(item.start)+(item.last!==item.start?" — "+time(item.last):"");
        add(info,element("strong","","Deye №"+item.slot+" · "+reasons),element("small","",span),
          element("small","",item.next_success?"Наступна успішна відповідь "+time(item.next_success):"У межах серії та вибірки відновлення не підтверджено"),proof);
        add(row,element("span","event-mark","●"),info,inspectButton);
        results.appendChild(row);
      }
      offset+=12;if(offset<filtered.length)results.appendChild(more);
    }
    more.onclick=append;append();
  }
  day.onchange=()=>{revision++;report=null;draw();read.disabled=false;detail.textContent="Завантажте обрану добу.";};
  slot.onchange=status.onchange=draw;
  read.onclick=async()=>{
    if(!day.value||!day.checkValidity()){day.reportValidity();return;}
    const token=++revision,chosen=day.value;
    report=null;draw();read.disabled=true;detail.textContent="Читання журналу…";
    try{
      const r=await api("/alerts/channels?day="+encodeURIComponent(chosen));
      if(!current(cycle)||revision!==token)return;
      if(r.data_source!=="mysql"||r.day!==chosen||r.scope!=="wide_power_poll_metadata_v1"||!["available","empty"].includes(r.state))throw Error();
      report=r;detail.textContent=r.complete_day?"Архів за "+chosen:"Дані до "+time(r.end);
      draw();
    }catch(_){if(current(cycle)&&revision===token){report=null;draw();detail.textContent="Не вдалося завантажити журнал опитувань.";}}
    finally{if(revision===token)read.disabled=false;}
  };
  // Deep link from the overview: #/events?day=YYYY-MM-DD&channels=1 opens this journal on that Kyiv day.
  const link=new URLSearchParams((location.hash.split("?")[1]||"")),linked=link.get("day");
  if(link.get("channels")==="1"&&/^\d{4}-\d{2}-\d{2}$/.test(linked||"")&&linked<=day.max&&linked>="2000-01-01"){
    day.value=linked;journal.open=true;
    queueMicrotask(()=>{if(current(cycle)){journal.scrollIntoView?.({block:"start"});read.click();}});
  }
  download.onclick=()=>{
    if(!report||!filtered.length)return;
    const rows=[["slot","start_utc","last_failure_utc","next_success_utc","state","attempts","reasons","first_uid","poll_id","frame_id"]];
    for(const item of filtered)rows.push([item.slot,item.start,item.last,item.next_success||"",item.state,item.attempts,
      Object.entries(item.reasons).map(([k,n])=>k+"="+n).join("|"),item.first_uid,item.first_poll_id,item.first_frame_id??""]);
    const csv=rows.map(r=>r.map(v=>'"'+String(v).replaceAll('"','""')+'"').join(",")).join("\r\n")+"\r\n";
    const url=URL.createObjectURL(new Blob(["\ufeff",csv],{type:"text/csv;charset=utf-8"})),a=document.createElement("a");
    a.href=url;a.download="rakurs-channels-"+report.day+".csv";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
}

// Separate durable operational transitions from MySQL archive analysis.
function renderOperationalHistory(box,cycle){
  const journal=element("details","operational-incident-journal"),controls=element("div","product-analytics-controls");
  const search=element("input",""),kind=element("select",""),body=element("div",""),status=element("p","subtle");
  search.type="search";search.maxLength=120;search.placeholder="Правило або назва";search.setAttribute("aria-label","Пошук оперативних інцидентів");
  kind.setAttribute("aria-label","Тип переходу");
  const labels={active:"Виникнення",recovered:"Відновлення",unknown:"Перервано — стан невідомий"};
  for(const [k,v] of [["","Усі переходи"],...Object.entries(labels)]){const o=element("option","",v);o.value=k;kind.appendChild(o);}
  const button=t=>{const b=element("button","more-button",t);b.type="button";return b;};
  const find=button("Знайти"),previous=button("Назад"),next=button("Далі");
  previous.disabled=next.disabled=true;
  add(controls,search,kind,find,previous,next);
  add(journal,element("summary","","Архів оперативних інцидентів"),element("p","subtle","Локальний журнал переходів монітора; не ретроспективний аналіз MySQL, не підтверджені аварії обладнання. Зберігається порядок запису, UTC-час події наведено окремо."),controls,status,body);
  box.appendChild(journal);
  let revision=0,snapshot=null,cursors=[null],index=0,nextBefore=null,term="",selectedKind="";
  async function load(){
    if(!journal.open)return;
    const token=++revision,query=new URLSearchParams({limit:"50"});
    if(snapshot!==null)query.set("snapshot",snapshot);
    if(cursors[index]!==null)query.set("before",cursors[index]);
    if(term)query.set("q",term);
    if(selectedKind)query.set("kind",selectedKind);
    previous.disabled=next.disabled=true;status.textContent="Читання журналу…";
    try{
      const data=await api("/alerts/incidents?"+query);
      if(!current(cycle)||token!==revision)return;
      clear(body);nextBefore=null;
      if(data.state==="not_installed"){status.textContent="Довгостроковий журнал ще не встановлено.";return;}
      if(data.state!=="available"||data.source!=="local_operational_incidents"||data.retrospective!==false||data.physical_alarm_verified!==false||typeof data.snapshot!=="string"||(snapshot!==null&&data.snapshot!==snapshot)||!Array.isArray(data.events))throw Error();
      snapshot=data.snapshot;nextBefore=data.has_more?data.next_before:null;
      previous.disabled=index===0;next.disabled=!nextBefore;
      status.textContent="Сторінка "+(index+1)+" · "+data.events.length+" переходів"+(data.has_more?" · є попередні записи":"");
      for(const item of data.events){
        const row=element("article","event-row"),info=element("div","event-description");row.dataset.incidentId=item.id;
        add(info,element("strong","",item.label+" · "+(labels[item.kind]||item.kind)),element("small","",item.key+" · "+time(item.at)+(item.start?" · початок "+time(item.start):"")+(item.reason?" · "+item.reason:"")));
        add(row,element("span","event-mark","●"),info);body.appendChild(row);
      }
      if(!data.events.length)body.appendChild(element("p","subtle","За вибраними умовами переходів немає."));
    }catch(_){if(current(cycle)&&token===revision){clear(body);status.textContent="Журнал оперативних інцидентів недоступний.";previous.disabled=index===0;}}
  }
  function reset(){snapshot=null;cursors=[null];index=0;nextBefore=null;term=search.value.trim();selectedKind=kind.value;load();}
  journal.addEventListener("toggle",()=>{if(journal.open)reset();else revision++;});
  find.onclick=reset;kind.onchange=reset;search.addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();reset();}});
  previous.onclick=()=>{if(index>0){index--;load();}};
  next.onclick=()=>{if(nextBefore){cursors=cursors.slice(0,index+1);cursors.push(nextBefore);index++;load();}};
}

function renderTelemetryGroups(body,report){
  if(report?.state!=="available"||!Array.isArray(report.series))return;
  const details=element("details","operational-telemetry-groups");
  details.appendChild(element("summary","","Групові правила телеметрії · деталізація"));
  details.appendChild(element("p","subtle","Оперативна оцінка свіжості й періодичності за 15 хв; не архівні пороги. Відсутні прив’язки та вимкнені ряди не вважаються нормою."));
  const names={core:"Основні вимірювання",gen:"Генератор",counters:"Лічильники"};
  for(const slot of [1,2])for(const [group,label] of Object.entries(names)){
    const rows=report.series.filter(s=>s.slot===slot&&s.group===group);if(!rows.length)continue;
    const panel=element("details","telemetry-group");panel.dataset.slot=String(slot);panel.dataset.group=group;
    const known=rows.filter(s=>["fresh","stale","missing"].includes(s.state));
    const freshness=known.some(s=>s.state!=="fresh")?"active":known.length===rows.length?"normal":"unknown";
    const cadence=known.some(s=>s.window_max_unobserved_seconds>s.limit_seconds)?"active":known.length===rows.length?"normal":"unknown";
    panel.dataset.freshness=freshness;panel.dataset.cadence=cadence;
    const status={active:"Порушено",normal:"У межах",unknown:"Невідомо"};
    panel.appendChild(element("summary","","Deye №"+slot+" · "+label+(slot===2&&group==="gen"?" · діагностика":"")+" · "+known.length+"/"+rows.length));
    panel.appendChild(element("p","subtle","Свіжість: "+status[freshness]+" · періодичність: "+status[cadence]));
    const table=element("table","data-table"),head=element("tr",""),thead=element("thead",""),tbody=element("tbody","");
    for(const x of ["Показник","Стан","Записів","Вік, с","Макс. прогалина, с","Межа, с"])head.appendChild(element("th","",x));
    thead.appendChild(head);table.appendChild(thead);
    const states={fresh:"Свіжий",stale:"Застарілий",missing:"Немає записів",disabled:"Вимкнено",unavailable:"Недоступно"};
    for(const s of rows){
      const row=element("tr","");row.dataset.telemetryKey=s.key;
      const fmt=v=>v==null?"—":pretty(Number(v),3);
      for(const x of [s.label==="Будинок"?"Офіс":s.label,states[s.state]||"Невідомо",fmt(s.samples),fmt(s.latest_age_seconds),fmt(s.window_max_unobserved_seconds),fmt(s.limit_seconds)])row.appendChild(element("td","",x));
      tbody.appendChild(row);
    }
    table.appendChild(tbody);const wrap=element("div","table-wrap");wrap.appendChild(table);panel.appendChild(wrap);details.appendChild(panel);
  }
  body.appendChild(details);
}

function renderAlertCenter(cycle){
  const box=element("section","product-analytics product-alert-center");box.appendChild(element("h2","","Оперативна діагностика"));
  const body=element("div","");box.appendChild(body);main.appendChild(box);
  const refresh=element("button","more-button","Оновити стан");refresh.type="button";box.appendChild(refresh);
  renderChannelHistory(box,cycle);
  renderOperationalHistory(box,cycle);
  let revision=0;
  async function load(){
    const token=++revision;refresh.disabled=true;
    try{
      const data=await api("/alerts");if(!current(cycle)||token!==revision)return;clear(body);
      const recent=data.state==="running",labels={running:"Монітор працює",stale:"Монітор не оновлюється",not_installed:"Фоновий монітор не встановлено",unavailable:"Стан монітора недоступний"};
      add(body,element("strong","",labels[data.state]||"Стан невідомий"),element("p","subtle",data.checked_at_utc?"Перевірено: "+time(data.checked_at_utc):"Немає завершеного циклу"));
      if(recent&&data.pipeline?.window_seconds===300){
        const channel={fresh:"є свіжа відповідь",failed:"останнє опитування невдале",stale_or_absent:"немає свіжої відповіді",unverified:"немає підтвердження",overflow:"перевищено ліміт"};
        const decoder={on_time:"вчасно",delayed:"затримка",evidence_missing:"немає підтвердження",probe_failed:"перевірка недоступна"};
        for(const s of data.pipeline.slots||[]){
          const count=s.polls?" · за 5 хв невдалих "+s.failed_polls+" із "+s.polls+" · серій "+s.failure_runs:"";
          body.appendChild(element("p","subtle channel-current","Deye №"+s.slot+" · "+(channel[s.state]||"стан невідомий")+count+
            " · обробка PV — "+(decoder[s.decoder?.state]||"стан невідомий")));
        }
      }
      const phase={normal:"Норма",pending:"Очікування затримки",active:"Активний епізод",unknown:"Немає даних"};
      for(const r of data.rules||[]){const row=element("div","product-energy-row");add(row,element("span","",r.label),element("strong","",recent?(phase[r.phase]||"Невідомо"):"Стан застарів"));if(r.start)row.appendChild(element("small","subtle","Початок: "+time(r.start)));const why=telemetryReason(r,data.telemetry_quality);if(recent&&why)row.appendChild(element("small","subtle",why));body.appendChild(row);}
      if(recent)renderTelemetryGroups(body,data.telemetry_quality);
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
    element("span", "", "Записи журналу пристроїв"));
  add(batchCard, element("strong", "", "…"),
    element("span", "", "Операції завантаження"));
  add(summary, deviceCard, batchCard);
  main.appendChild(summary);

  const eventPanel = panel("Події обладнання та зв’язку",
    "Збої обміну Modbus позначено окремо від повідомлень обладнання.");
  const deviceBody = element("div", "events-list");
  main.appendChild(eventPanel);

  const batchPanel = panel("Історія завантажень",
    "Системні записи про завантаження даних. Це не аварії Deye.");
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
  const search=element("input","");search.type="search";search.maxLength=120;search.placeholder="Код або текст події";search.setAttribute("aria-label","Пошук подій");
  const find=element("button","more-button","Знайти");find.type="button";
  add(filters,severity,device,period,search,find,previous,next);add(eventPanel,filters,deviceBody);
  let revision=0,anchor=Date.now(),snapshot=null,cursors=[null],pageIndex=0,nextCursor=null,term="";
  async function loadEvents(){
  const token=++revision,cursor=cursors[pageIndex],query=new URLSearchParams({method:"keyset-v1",limit:"50",offset:"0",end:new Date(anchor).toISOString()});
  previous.disabled=next.disabled=true;
  if(snapshot!==null)query.set("snapshot",snapshot);
  if(cursor){query.set("before_at",cursor.before_at);query.set("before_id",cursor.before_id);}
  if(term)query.set("q",term);
  if(severity.value)query.set("severity",severity.value);if(device.value)query.set("device",device.value);if(period.value)query.set("start",new Date(anchor-Number(period.value)*3600000).toISOString());
  const events=await api("/events?"+query.toString()).then(value=>({status:"fulfilled",value}),()=>({status:"rejected"}));
  if(!current(cycle)||token!==revision)return;clear(deviceBody);previous.disabled=pageIndex===0;nextCursor=null;
  if(events.status==="fulfilled"){
    const r=events.value;
    if(r.method!=="keyset-v1"||typeof r.snapshot!=="string"||!/^\d+$/.test(r.snapshot)||(snapshot!==null&&snapshot!==r.snapshot)||!Array.isArray(r.events)||r.events.some(e=>typeof e.id!=="string"||!/^\d+$/.test(e.id))||(r.has_more&&(!r.next_cursor||typeof r.next_cursor.before_id!=="string"||!r.next_cursor.before_at)))events.status="rejected";
    else{snapshot=r.snapshot;nextCursor=r.has_more?r.next_cursor:null;}
  }
  next.disabled=!nextCursor;
  if (events.status !== "fulfilled") {
    deviceCard.childNodes[0].textContent = "—";
    deviceBody.appendChild(createEmpty("Журнал недоступний",
      "Не вдалося прочитати журнал подій обладнання."));
  } else {
    const items = events.value.events || [];
    deviceCard.childNodes[0].textContent = String(pageIndex*50+items.length)+(events.value.has_more?"+":"");
    if (!items.length) {
      deviceBody.appendChild(createEmpty("Подій обладнання поки немає",
        "За вибраними фільтрами немає записів. Це не доводить відсутності аварій."));
    }
    let run=null;
    const flushRun=()=>{
      if(!run)return;
      if(run.rows.length<3){for(const r of run.rows)deviceBody.appendChild(r);}
      else{
        const devices=[...run.devices].map(displayDeviceKey).join(", ");
        const box=element("details","event-group"),head=element("summary","","Обмін Modbus · "+run.label+" · "+devices+" · × "+run.rows.length+" поспіль");
        box.appendChild(head);for(const r of run.rows)box.appendChild(r);deviceBody.appendChild(box);
      }
      run=null;
    };
    for (const record of items) {
      const row = element("article", "event-row");row.dataset.eventId=record.id;
      const level = String(record.severity || "info").toLowerCase();
      row.className += " event-" + (/^(error|critical|alarm)$/.test(level) ?
        "critical" : /^(warning|warn)$/.test(level) ? "warning" : "info");
      const marker = element("span", "event-mark", "●");
      const info = element("div", "event-description");
      const transport=/^MODBUS_(TIMEOUT|ERROR|EXCEPTION)$/.test(record.event_code);
      const caption=transport?"Обмін Modbus · ":"";
      const decoded=record.event_code==="REGISTER_STATE_CHANGED"?relayChange(record.message):null;
      const headline=element("strong", "", caption+(decoded||record.message || record.event_code || "Подія"));
      if(decoded)headline.title=record.message;
      add(info, headline,
        element("small", "", (record.event_code || "Без коду") +
          " · " + displayDeviceKey(record.device_key)+(decoded?" · "+String(record.message).split(";")[0]:"")));
      const stamp = element("div", "event-stamp");
      const levelWord=/^(error|critical|alarm)$/.test(level)?"аварія":/^(warning|warn)$/.test(level)?"попередження":level==="info"?"інформація":level;
      add(stamp, element("span", "event-severity", levelWord),
        element("time", "", time(record.observed_at_utc)));
      add(row, marker, info, stamp);
      if(transport){
        const label=record.message||record.event_code;
        // Both Deye time out on the same frame within a second: one group
        // for the same code and frame, whichever inverter reported it.
        if(run&&(run.code!==record.event_code||run.label!==label))flushRun();
        if(!run)run={code:record.event_code,devices:new Set(),label,rows:[]};
        run.devices.add(record.device_key);run.rows.push(row);
      }else{flushRun();deviceBody.appendChild(row);}
    }
    flushRun();
  }
  }
  function reset(){pageIndex=0;cursors=[null];nextCursor=null;snapshot=null;anchor=Date.now();term=search.value.trim();loadEvents();}
  for(const filter of [severity,device,period])filter.addEventListener("change",reset);
  find.onclick=reset;search.addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();reset();}});search.addEventListener("search",reset);
  previous.addEventListener("click",()=>{if(pageIndex>0){pageIndex--;loadEvents();}});
  next.addEventListener("click",()=>{if(nextCursor){cursors=cursors.slice(0,pageIndex+1);cursors.push(nextCursor);pageIndex++;loadEvents();}});
  // File imports (CSV/JSONL/XLSX) live in their own log; read it too so this
  // page and «Система» agree. Admin-only: other roles get 403 and see batches.
  const responses=await Promise.allSettled([loadEvents(),api("/batches"),fetchRegisteredProfile(),api("/jsonl-intake/imports")]);
  if(!current(cycle))return;
  const batches=responses[1];if(responses[2].status==="fulfilled")for(const [i,d] of normalizedTwinDevices(responses[2].value.devices).entries())opt(device,d.device_key,deviceLabel(d,i));
  if (batches.status !== "fulfilled") {
    batchCard.childNodes[0].textContent = "—";
    batchBody.appendChild(createEmpty("Журнал завантажень недоступний",
      "Не вдалося прочитати журнал завантажень."));
  } else {
    const items = batches.value.batches || [];
    const files = responses[3].status==="fulfilled" ? (responses[3].value.batches || []) : [];
    batchCard.childNodes[0].textContent = String(items.length + files.length);
    for (const file of files) {
      const row = element("article", "event-row event-batch");
      const info = element("div", "event-description");
      add(info, element("strong", "", "Імпорт файлу · " + file.filename),
        element("small", "", "Вимірювань: " + file.count));
      const stamp = element("div", "event-stamp");
      add(stamp, element("span", "event-severity", "Файл"), element("time", "", time(file.at)));
      add(row, element("span", "event-mark", "↓"), info, stamp);
      batchBody.appendChild(row);
    }
    if (!items.length && !files.length) {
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
    // An open telemetry episode is real while any 15-minute window still has
    // a gap over its limit (periodic Modbus timeouts keep it open). Show the
    // worst gap so "active" with fresh data is not read as a stuck monitor.
    function telemetryReason(rule,quality){
      const m=/^telemetry_(\d)_(core|gen|counters)_(freshness|cadence)$/.exec(String(rule?.key||""));
      if(!m||rule.phase!=="active"||!Array.isArray(quality?.series))return null;
      const items=quality.series.filter(s=>String(s.slot)===m[1]&&s.group===m[2]&&Number.isFinite(Number(s.limit_seconds)));
      if(m[3]==="freshness"){
        const bad=items.filter(s=>s.state==="stale"||s.state==="missing");
        return bad.length?"Без свіжого запису: "+bad.map(s=>s.label).slice(0,3).join(", "):null;
      }
      const worst=items.filter(s=>Number(s.window_max_unobserved_seconds)>Number(s.limit_seconds))
        .sort((a,b)=>b.window_max_unobserved_seconds-a.window_max_unobserved_seconds)[0];
      return worst?"Найбільша прогалина за 15 хв: "+Math.round(worst.window_max_unobserved_seconds)+" с ("+worst.label+") при межі "+worst.limit_seconds+" с. Епізод закриється, коли у вікні не буде прогалин понад межу.":null;
    }
    // Register 552 (Device Relay, reference/deye_p3.yaml): bit 2 is the grid
    // relay, bit 3 the generator relay. Other registers keep the raw text.
    function relayChange(message){
      const m=/^Регістр 552: 0x([0-9A-F]{4}) → 0x([0-9A-F]{4})/.exec(String(message||""));
      if(!m)return null;
      const before=parseInt(m[1],16),after=parseInt(m[2],16),parts=[];
      for(const [bit,name] of [[2,"Мережу"],[3,"Генератор"]]){
        const was=Boolean(before&(1<<bit)),now=Boolean(after&(1<<bit));
        if(was!==now)parts.push(name+(now?" підключено":" відключено")+" (реле Deye)");
      }
      return parts.length?parts.join(" · "):null;
    }
    return Object.freeze({renderEvents});
  }
  root.RakursEventRoutes=Object.freeze({create});
})(window);
