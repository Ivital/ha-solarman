"use strict";
/* History and archive UI; shared range and cursor ownership stays in the router. */
(function(root){
  function create({main,state,api,current,addStatusMessage,section,panel,element,add,clear,pretty,time,createEmpty,fetchParallelDevices,deviceLabel,settingsField,localValue,parseKyiv,setRange,rangeQuery,rangeEditor,sharedCursor,productCharts,makeProductChart,interactiveChart,ranges}){
// Decimal records must be finite numbers; blank text, booleans and
// malformed values are not zero. Preserve raw precision for valid records.
function numericValue(value){
  if(typeof value!=="number"&&typeof value!=="string")return null;
  if(typeof value==="string"&&!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(value.trim()))return null;
  const n=Number(value);
  return Number.isFinite(n)?n:null;
}
function qualityLabel(point){
  if(!point)return "Немає точного запису";
  if(point.value_decimal==null||point.value_decimal==="")return "Значення відсутнє";
  if(numericValue(point.value_decimal)===null)return "Некоректне числове значення";
  const q=String(point.quality||"");
  const labels={generated:"Запис не з обладнання",simulated:"Запис не з обладнання",valid:"Валідний запис",good:"Вимірювання",unknown:"Якість невідома"};
  return labels[q]|| (q?"Якість: "+q:"Якість не вказана");
}
function pointCountLabel(result){
  const n=(result.points||[]).length;
  return n+(result.resolution==="extrema"?" відібраних точок графіка":" отриманих записів")+
    (result.truncated?" · вибірка обмежена":"");
}
async function renderHistory(cycle, archived) {
  addStatusMessage();
  section((archived ? "Архів вимірювань" : "Історія показників") +
    " · Deye №" + state.selectedSlotNo,
    "Графік і журнал обраного інвертора · час Київ");
  const available = state.verified;
  if (!available.length) {
    main.appendChild(createEmpty("Немає збережених сигналів",
      "База не повернула перелік доступних параметрів."));
    return;
  }
  const panelRoot = element("section", "history-workspace");
  const controls = element("div", "history-controls");
  const signalField = element("label", "field-label");
  signalField.appendChild(element("span", "", "Показник"));
  const picker = element("select", "");
  picker.setAttribute("aria-label", "Показник для історії");
  for (const sig of available) {
    const option = element("option", "", sig.label_uk + " · " + sig.signal_key);
    option.value = sig.signal_key;
    if (sig.signal_key === "pv_power") option.selected = true;
    picker.appendChild(option);
  }
  signalField.appendChild(picker);
  const timeField = element("label", "field-label");
  timeField.appendChild(element("span", "", "Період"));
  const range = element("select", "");
  range.setAttribute("aria-label", "Період історії");
  for (const [hours, label] of [[1, "Остання година"], [6, "6 годин"],
    [12, "12 годин"], [24, "24 години"], [72, "3 доби"], [168, "7 діб"]]) {
    const option = element("option", "", label);
    option.value = String(hours);
    if (hours === 72) option.selected = true;
    range.appendChild(option);
  }
  const custom=element("option","","Вибраний проміжок");custom.value="custom";range.appendChild(custom);
  timeField.appendChild(range);
  controls.appendChild(signalField);
  controls.appendChild(timeField);
  panelRoot.appendChild(controls);
  const plot = element("div", "history-chart");
  panelRoot.appendChild(plot);
  const tableArea = element("div", "history-records");
  panelRoot.appendChild(tableArea);
  main.appendChild(panelRoot);
  let requestId = 0;
  if(!ranges.analysis&&ranges.overview)setRange(ranges.overview.start,ranges.overview.end);
  let editor=null;
  function syncHistoryRange(){
    const active=ranges.analysis;
    if(!active)return;
    const hours=(active.end-active.start)/3600000;
    const preset=[1,6,12,24,72,168].find(h=>Math.abs(h-hours)<1/3600);
    range.value=preset==null?"custom":String(preset);
    if(!editor){editor=rangeEditor(active,refresh);panelRoot.insertBefore(editor,plot);}
    else editor.syncRange?.(active.start,active.end);
  }
  async function refresh() {
    syncHistoryRange();
    const id = ++requestId;
    plot.replaceChildren(element("p", "subtle", "Завантаження історії…"));
    clear(tableArea);
    try {
      const result = await api(ranges.analysis?"/history/range?key="+encodeURIComponent(picker.value)+"&"+rangeQuery(ranges.analysis)+"&resolution=auto":"/history?key="+encodeURIComponent(picker.value)+"&hours="+range.value+"&anchor=latest&resolution=auto");
      if (!current(cycle) || id !== requestId) return;
      // Use the API query bounds, not the first/last available sample.
      // A direct visit to History must establish the same shared period as Trends.
      if(!ranges.analysis){
        const start=Date.parse(result.start),end=Date.parse(result.end);
        if(setRange(start,end))syncHistoryRange();
      }
      clear(plot);
      const points = result.points || [];
      if (!points.length) {
        plot.appendChild(createEmpty("За цей період записів немає",
          "Вибери інший сигнал або довший проміжок часу."));
        return;
      }
      const unit = result.signal && result.signal.unit || points[0]?.unit || "";
      const stats = element("div", "history-summary");
      const numericPoints = points.filter(point => numericValue(point.value_decimal)!==null);
      const latestNumeric = numericPoints.length ? numericPoints[numericPoints.length - 1] : null;
      add(stats, element("strong", "",
        latestNumeric ? pretty(Number(latestNumeric.value_decimal), 3) + " " + unit : "—"),
        element("span", "", pointCountLabel(result) + " · " +
          time(points[0].observed_at_utc) + " — " +
          time(points[points.length - 1].observed_at_utc)));
      plot.appendChild(stats);
      plot.appendChild(interactiveChart(points.map(p=>numericValue(p.value_decimal)===null?{...p,value_decimal:null}:p), unit,{key:picker.value,...(ranges.analysis||{})}));

      const head = element("div", "history-table-head");
      head.appendChild(element("h3", "", result.resolution==="extrema"?"Вибрані точки графіка":"Останні вимірювання"));
      head.appendChild(element("span", "subtle", "До 30 останніх отриманих точок · час Київ · MySQL"));
      tableArea.appendChild(head);
      const wrapper = element("div", "table-wrap");
      const table = element("table", "data-table");
      const thead = element("thead", "");
      const hr = element("tr", "");
      ["Дата й час", "Значення", "Якість", "Джерело"].forEach(t =>
        hr.appendChild(element("th", "", t)));
      thead.appendChild(hr);
      const tbody = element("tbody", "");
      for (const entry of points.slice(-30).reverse()) {
        const tr = element("tr", "");
        [time(entry.observed_at_utc),
         numericValue(entry.value_decimal)===null ? "—" : pretty(Number(entry.value_decimal), 3) + " " + unit,
         qualityLabel(entry), "MySQL"
        ].forEach(value => tr.appendChild(element("td", "", value)));
        tbody.appendChild(tr);
      }
      add(table, thead, tbody);
      wrapper.appendChild(table);
      tableArea.appendChild(wrapper);
    } catch (_error) {
      if (current(cycle) && id === requestId) {
        clear(plot);
        plot.appendChild(createEmpty("Не вдалося отримати історію",
          "Перевірте з'єднання з MySQL і спробуйте знову."));
      }
    }
  }
  picker.addEventListener("change", refresh);
  range.addEventListener("change",()=>{if(range.value==="custom")return;const end=(ranges.analysis||ranges.overview)?.end; if(Number.isFinite(end))setRange(end-Number(range.value)*3600000,end);sharedCursor(null);refresh();});
  await refresh();
}

async function renderArchive(cycle) {
  section("Архів","Вимірювання за вибраний період · час Києва");
  const root=panel("Пошук в архіві","");root.className+=" history-workspace archive-workbench";main.appendChild(root);
  const devices=await fetchParallelDevices(cycle);
  if(!current(cycle))return;
  const signals=state.verified||[];
  if(!devices?.length||!signals.length){root.appendChild(createEmpty("Архів недоступний","Немає зареєстрованого джерела або показників."));return;}
  const shared=k=>/^bms_/.test(k);
  const sharedTitle=()=>"Спільна BMS";
  const reference=devices.find(d=>Number(d.slot_no)===1);
  const primary=devices.find(d=>d.device_key===state.selectedDeviceKey)||devices[0];
  const focus=ranges.takeFocus();
  const params=new URLSearchParams(location.hash.split("?")[1]||"");
  const fields=element("div","settings-fields"),actions=element("div","archive-actions"),chips=element("div","archive-chips"),coverage=element("div","archive-series-summary"),plot=element("div","archive-plots"),inspect=element("div","archive-inspect"),status=element("p","subtle");
  const search=settingsField(fields,"Пошук показника","","search"),picker=settingsField(fields,"Показник","","select",[]);
  const device=settingsField(fields,"Джерело",focus?.device||primary.device_key,"select",devices.map(d=>[d.device_key,deviceLabel(d)]));
  picker.setAttribute("aria-label","Показник");device.setAttribute("aria-label","Джерело");
  const latest=devices.flatMap(d=>Object.values(d.values||{})).map(p=>Date.parse(p.observed_at_utc)).filter(Number.isFinite);
  const anchor=focus?Date.parse(focus.stamp):latest.length?Math.max(...latest):Date.now();
  let initial=focus?{start:anchor-3600000,end:Math.floor(anchor/60000)*60000+59999}:ranges.analysis||ranges.overview||{start:anchor-72*3600000+60000,end:anchor};
  const validRange=(a,b)=>Number.isFinite(a)&&Number.isFinite(b)&&a<b&&b-a<=31*86400000;
  const sa=Date.parse(params.get("a")),sb=Date.parse(params.get("b"));
  if(validRange(sa,sb))initial={start:sa,end:sb};
  let range={...initial},whole={...range},selected=focus?.stamp||params.get("t")||productCharts()?.getCursor()||null,series=[],revision=0,detailRevision=0;
  const stampKey=s=>{
    if(typeof s!=="string"||!s.trim())return null;
    const t=Date.parse(s);if(!Number.isFinite(t))return null;
    const frac=(String(s).match(/\.(\d+)(?:Z|[+-]\d\d:\d\d)$/)||[])[1]||"";
    return new Date(t).toISOString().slice(0,19)+"."+frac.padEnd(6,"0").slice(0,6)+"Z";
  };
  selected=stampKey(selected);
  const fullTime=s=>time(s)+(s.slice(20,26)!=="000000"?"."+s.slice(20,26):"");
  const begin=settingsField(fields,"Від (час Києва)",localValue(new Date(range.start)),"datetime-local");
  const end=settingsField(fields,"До (час Києва)",localValue(new Date(range.end)),"datetime-local");
  const action=(label,fn)=>{const b=element("button","rv7-range",label);b.type="button";b.onclick=fn;return b;};
  const MAX_SERIES=8, READ_CONCURRENCY=2, EXPORT_LIMIT=250000;
  let preferredDevice=device.value,exportJob=null;
  const csvCell=(v,numeric=false)=>{
    const text=String(v??"");
    const safe=(!numeric||numericValue(v)===null)&&/^[\s\u0000-\u001f]*[=+@-]|^[\t\r\n]/.test(text)?"'"+text:text;
    return '"'+safe.replaceAll('"','""')+'"';
  };
  function saveCsv(parts,name){
    const url=URL.createObjectURL(new Blob(["\ufeff",...parts],{type:"text/csv;charset=utf-8"}));
    const a=element("a","");a.href=url;a.download=name+".csv";document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function stopExport(message){
    if(!exportJob)return;
    const job=exportJob;exportJob=null;job.controller.abort();
    cancelExport.disabled=true;
    download.disabled=!times.length;
    graphDownload.disabled=!times.length;
    engineeringDownload.disabled=!times.length;
    if(message&&current(cycle))status.textContent=message;
  }
  // Export owns its cancellable GET; never abort a shared graph request.
  async function exportPage(path,job){
    const controller=new AbortController();
    const abort=()=>controller.abort();
    job.controller.signal.addEventListener("abort",abort,{once:true});
    if(job.controller.signal.aborted)abort();
    const timer=setTimeout(abort,15000);
    try{
      const response=await fetch("/api/v1"+path,{cache:"no-store",credentials:"same-origin",signal:controller.signal});
      if(!response.ok)throw Error("Помилка API RAKURS ("+response.status+")");
      return await response.json();
    }finally{clearTimeout(timer);job.controller.signal.removeEventListener("abort",abort);}
  }
  function sourceFor(key,dk){return shared(key)?reference:devices.find(d=>d.device_key===dk);}
  function syncSource(){const d=sourceFor(picker.value,preferredDevice);device.value=d?.device_key||"";device.disabled=shared(picker.value)||!picker.value;}
  function filter(wanted){
    picker.replaceChildren();const groups=new Map();
    for(const s of signals){
      if(!(s.label_uk+" "+s.signal_key).toLowerCase().includes(search.value.trim().toLowerCase()))continue;
      const group=["pv_power","load_power","grid_power","battery_power","battery_soc"].includes(s.signal_key)?"Основні":/^pv/.test(s.signal_key)?"Сонце":/^(battery|bms)/.test(s.signal_key)?"АКБ":/^grid/.test(s.signal_key)?"Мережа":/^load/.test(s.signal_key)?"Навантаження":"Інвертор та інші";
      if(!groups.has(group)){const g=document.createElement("optgroup");g.label=group;groups.set(group,g);}
      const opt=element("option","",s.label_uk+" · "+s.signal_key);opt.value=s.signal_key;groups.get(group).appendChild(opt);
    }
    for(const group of ["Основні","Сонце","АКБ","Мережа","Навантаження","Інвертор та інші"])if(groups.has(group))picker.appendChild(groups.get(group));
    if([...picker.options].some(o=>o.value===wanted))picker.value=wanted;
    syncSource();
  }
  function addSeries(key,dk){
    const sig=signals.find(s=>s.signal_key===key),d=sourceFor(key,dk);
    if(!sig||!d||series.length>=MAX_SERIES||series.some(s=>s.key===key&&s.d===d.device_key))return false;
    series.push({key,d:d.device_key,unit:sig.unit||"",label:(shared(key)?sharedTitle(key)+" · звіт "+deviceLabel(d):deviceLabel(d))+" · "+sig.label_uk});return true;
  }
  for(const v of params.getAll("s").slice(0,MAX_SERIES)){const [dk,k]=v.split("/");if(k)addSeries(k,dk);}
  const clippedLink=params.getAll("s").length>MAX_SERIES;
  if(!series.length)addSeries(focus?.key||"pv_power",focus?.device||primary.device_key);
  if(!series.length)addSeries(signals[0].signal_key,primary.device_key);
  preferredDevice=series[0].d;filter(series[0].key);
  search.oninput=()=>{filter(picker.value);updateActions();};picker.onchange=()=>{syncSource();updateActions();};
  device.onchange=()=>{preferredDevice=device.value;updateActions();};
  function inputs(){begin.value=localValue(new Date(range.start));end.value=localValue(new Date(range.end));}
  const apply=action("Знайти в архіві",()=>{
    const a=+parseKyiv(begin.value,false),b=+parseKyiv(end.value,true);
    if(!picker.value||!validRange(a,b)){status.textContent="Оберіть показник і період до 31 доби.";return;}
    range={start:a,end:b};whole={...range};selected=null;sharedCursor(null);series=[];addSeries(picker.value,device.value);refresh();
  });
  const addLine=action("Додати показник поруч",()=>{if(!picker.value){status.textContent="Показників не знайдено.";return;}if(!sourceFor(picker.value,device.value)){status.textContent="Джерело недоступне.";return;}if(addSeries(picker.value,device.value))refresh();else status.textContent=series.length>=MAX_SERIES?"Доступно до "+MAX_SERIES+" серій одночасно.":"Цей показник уже вибрано.";});
  function updateActions(){const available=!!picker.value&&!!sourceFor(picker.value,device.value);addLine.disabled=!available||series.length>=MAX_SERIES;apply.disabled=!available;if(!available)status.textContent=picker.value?"Джерело недоступне.":"Показників не знайдено.";}
  updateActions();
  function shiftPeriod(direction){
    const duration=whole.end-whole.start;
    const a=whole.start+direction*duration,b=whole.end+direction*duration;
    if(!validRange(a,b))return;
    whole={start:a,end:b};range={...whole};selected=null;
    sharedCursor(null);inputs();refresh();
  }
  const prevPeriod=action("Попередній період",()=>shiftPeriod(-1));
  const nextPeriod=action("Наступний період",()=>shiftPeriod(1));
  const reset=action("Увесь період",()=>{range={...whole};inputs();refresh();});
  const zoom=action("Година навколо точки",()=>{if(!selected)return;const t=Date.parse(selected);const duration=Math.min(3600000,whole.end-whole.start),start=Math.max(whole.start,Math.min(t-duration/2,whole.end-duration));range={start,end:start+duration};inputs();refresh();});
  const urlFor=()=>{const p=new URLSearchParams({a:new Date(range.start).toISOString(),b:new Date(range.end).toISOString()});for(const s of series)p.append("s",s.d+"/"+s.key);if(selected)p.set("t",selected);return location.origin+location.pathname+"#/archive?"+p;};
  const share=action("Скопіювати посилання",async()=>{const url=urlFor();try{await navigator.clipboard.writeText(url);status.textContent="Посилання на вибірку скопійовано.";}catch(_){const a=element("a","","Посилання на вибірку");a.href=url;status.replaceChildren(a);}});
  const query=s=>"/history/range?"+new URLSearchParams({device:s.d,key:s.key})+"&"+rangeQuery(range);
  const cancelExport=action("Скасувати експорт",()=>stopExport("Експорт скасовано. Файл не створено."));
  cancelExport.disabled=true;
  const graphDownload=action("CSV точок графіка",()=>{
    if(!times.length||exportJob)return;
    const header=["observed_at_utc","device_key","signal_key","unit","value_decimal","quality","resolution","sample_count","ingest_source"];
    const parts=[header.map(v=>csvCell(v)).join(",")+"\r\n"];
    for(const [i,line] of display.entries())for(const p of line.points){
      const t=stampKey(p.observed_at_utc);
      parts.push([csvCell(t),csvCell(series[i].d),csvCell(series[i].key),csvCell(series[i].unit),csvCell(numericValue(p.value_decimal)===null?null:p.value_decimal,true),csvCell(p.quality),csvCell(line.resolution||"raw"),csvCell(line.sample_count??"",true),csvCell(p.ingest_source)].join(",")+"\r\n");
    }
    saveCsv(parts,"rakurs-archive-graph-"+begin.value.slice(0,10));
    status.textContent="CSV точок графіка сформовано. Це не повний первинний архів.";
  });
  graphDownload.disabled=true;
  const engineeringDownload=action("Інженерний CSV",()=>{
    if(!times.length||exportJob)return;
    const p=new URLSearchParams(rangeQuery(range));
    for(const s of series)p.append("s",s.d+"/"+s.key);
    const a=element("a","");a.href="/api/v1/archive/engineering.csv?"+p;a.download="rakurs-engineering-archive.csv";
    document.body.appendChild(a);a.click();a.remove();
    status.textContent="Потокове завантаження у браузері. Перевірте останній рядок export_end: complete та рівність expected_records і written_records. Скасування — у завантаженнях браузера.";
  });
  engineeringDownload.disabled=true;
  engineeringDownload.title="Первинні записи з архівними посиланнями на докази; серверний потік";
  const download=action("Експорт CSV",async()=>{
    if(exportJob)return;
    const token=revision,lines=[...series],job={controller:new AbortController()};exportJob=job;
    const active=()=>current(cycle)&&token===revision&&exportJob===job&&!job.controller.signal.aborted;
    const leave=()=>{if(exportJob===job)stopExport();};window.addEventListener("hashchange",leave,{once:true});
    download.disabled=true;graphDownload.disabled=true;engineeringDownload.disabled=true;cancelExport.disabled=false;
    status.textContent="Експорт первинних записів…";
    try{
      const data=new Map();let received=0;
      for(const [i,s] of lines.entries()){
        let before="";
        do{
          if(!active())return;
          const page=await exportPage(query(s)+(before?"&before="+encodeURIComponent(before):""),job);
          if(!active())return;
          if(!Array.isArray(page.points)||page.state==="unavailable"||page.state==="not_applicable")throw Error("Первинні записи недоступні.");
          for(const p of page.points||[]){const t=stampKey(p.observed_at_utc);if(!t)throw Error("Некоректна часова мітка експорту.");if(++received>EXPORT_LIMIT)throw Error("Перевищено 250 000 первинних записів. Зменште період або кількість серій.");if(!data.has(t))data.set(t,[]);if(data.get(t)[i])throw Error("Повторний запис у вибірці CSV.");data.get(t)[i]=p;}
          status.textContent="Експорт первинних записів · серія "+(i+1)+"/"+lines.length+" · "+received.toLocaleString("uk-UA")+" значень";
          const next=page.truncated?stampKey(page.next_before):null;
          if(page.truncated&&(!next||(before&&next>=before)))throw Error("Помилка сторінки експорту: курсор не рухається назад.");
          before=next||"";
        }while(before);
      }
      if(!data.size)throw Error("За цей період немає записів.");
      if(!active())return;
      const head=["observed_at_utc",...lines.flatMap(s=>[s.label+" ["+s.unit+"]",s.key+" "+s.d+" · якість"])];
      const out=[head.map(v=>csvCell(v)).join(",")+"\r\n"];
      for(const t of [...data.keys()].sort()){const r=data.get(t);out.push([csvCell(t),...lines.flatMap((s,i)=>[csvCell(r[i]?.value_decimal,true),csvCell(r[i]?.quality)])].join(",")+"\r\n");}
      saveCsv(out,(productCharts()?.exportContext?.(lines.map(s=>({key:s.key,label:s.label,device_key:s.d})),null,range.start*1000,range.end*1000,"archive")?.filename||"rakurs-archive-"+begin.value.slice(0,10)));
      status.textContent="CSV первинних записів сформовано: "+received.toLocaleString("uk-UA")+" значень. Роздільність може відрізнятися від графіка.";
    }catch(e){if(active())status.textContent=e.name==="AbortError"?"Час очікування експорту вичерпано. Файл не створено.":e.message;}
    finally{
      window.removeEventListener("hashchange",leave);
      if(exportJob===job){exportJob=null;cancelExport.disabled=true;download.disabled=!times.length;graphDownload.disabled=!times.length;engineeringDownload.disabled=!times.length;}
    }
  });
  const chooser=element("details","archive-chooser"),chooseActions=element("div","archive-actions");
  chooser.open=!window.matchMedia("(max-width:760px)").matches;
  add(chooseActions,apply,addLine);add(chooser,element("summary","","Показники й період"),fields,chooseActions);
  download.title="Повні первинні записи, до 250 000 значень";graphDownload.title="Тільки точки поточного графіка, включно з відібраними екстремумами";
  status.setAttribute("role","status");
  add(actions,prevPeriod,nextPeriod,zoom,reset,share,download,graphDownload,engineeringDownload,cancelExport);add(root,chooser,actions,chips,status,coverage,plot,inspect);
  const palette=["#347bc6","#bb7619","#168d79","#9268bf","#bb5865","#537c86"];
  let display=[],times=[],cursors=[];
  const exactFmt=v=>{
    if(numericValue(v)===null)return "—";
    const raw=String(v).trim();
    // Decimal zero may be serialized as 0E-9; preserve other exact digits.
    if(/^[+-]?0+(?:\.0*)?(?:[eE][+-]?\d+)?$/.test(raw))return "0";
    return raw.replace(/(\.\d*?[1-9])0+$|\.0+$/,"$1").replace(".",",");
  };
  async function select(stamp){
    const t=stampKey(stamp);if(!t)return;
    selected=t;const token=++detailRevision;sharedCursor(t);
    for(const move of cursors)move(t);
    try{
      const nearby=[],requested=[...display],sources=[...series];
      for(let i=0;i<requested.length;i+=READ_CONCURRENCY){
        if(token!==detailRevision||!current(cycle))return;
        nearby.push(...await Promise.all(requested.slice(i,i+READ_CONCURRENCY).map(async(line,j)=>{
          if(line.resolution==="extrema"){
            const r=await api(query(sources[i+j])+"&around="+encodeURIComponent(t));return r.points||[];
          }
          return line.points;
        })));
      }
      if(token!==detailRevision||!current(cycle))return;
      const map=new Map();
      nearby.forEach((points,i)=>{for(const p of points){const k=stampKey(p.observed_at_utc);if(!k)continue;if(!map.has(k))map.set(k,[]);map.get(k)[i]=p;}});
      const stamps=[...new Set([...map.keys(),t])].sort(),idx=stamps.indexOf(t),row=map.get(t)||[];
      const nav=element("div","archive-actions"),prev=action("Попередній запис",()=>select(stamps[idx-1])),next=action("Наступний запис",()=>select(stamps[idx+1]));
      prev.disabled=!idx;next.disabled=idx===stamps.length-1;add(nav,prev,next);
      const values=element("div","archive-inspect-values");
      series.forEach((s,i)=>{const p=row[i],v=p?.value_decimal;const entry=element("div","");add(entry,element("small","",s.label),element("strong","",numericValue(v)===null?"—":exactFmt(v)+" "+s.unit),element("small","archive-point-quality",qualityLabel(p)));values.appendChild(entry);});
      const table=element("table","data-table"),header=element("tr","");header.appendChild(element("th","","Час (Київ)"));
      for(const s of series)header.appendChild(element("th","",s.label+" · "+s.unit));table.appendChild(header);
      for(const k of stamps.slice(Math.max(0,idx-2),idx+3)){
        const tr=element("tr",k===t?"archive-active":""),td=element("td","");
        td.appendChild(action(fullTime(k),()=>select(k)));tr.appendChild(td);
        series.forEach((_,i)=>tr.appendChild(element("td","",exactFmt(map.get(k)?.[i]?.value_decimal))));
        tr.onclick=()=>{if(selected!==k)select(k);};table.appendChild(tr);
      }
      const wrap=element("div","archive-rows");wrap.appendChild(table);
      inspect.replaceChildren(element("strong","period-reading",fullTime(t)+(series.length===1?" · "+exactFmt(row[0]?.value_decimal)+" "+series[0].unit:"")),nav,values,wrap);
    }catch(e){if(current(cycle)&&token===detailRevision)inspect.textContent="Записи недоступні: "+e.message;}
  }
  function draw(){
    plot.replaceChildren();cursors=[];
    const groups=new Map();series.forEach((s,i)=>{if(!groups.has(s.unit))groups.set(s.unit,[]);groups.get(s.unit).push(i);});
    const svgNode=(tag,attrs={},txt)=>{const n=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);if(txt!==undefined)n.textContent=txt;return n;};
    for(const [unit,ids] of groups){
      const legend=element("div","archive-legend");for(const i of ids){const label=element("strong","",series[i].label);label.style.borderColor=palette[i%palette.length];legend.appendChild(label);}if(series.length>1)plot.appendChild(legend);
      const values=ids.flatMap(i=>display[i].points.map(p=>numericValue(p.value_decimal)).filter(v=>v!==null));
      if(!values.length){plot.appendChild(element("p","subtle","Немає числових вимірювань за цей період."));continue;}
      const min=values.reduce((a,b)=>Math.min(a,b)),max=values.reduce((a,b)=>Math.max(a,b)),pad=Math.max(.01,(max-min)*.08);
      const svg=svgNode("svg",{class:"chart product-timeseries",viewBox:"0 0 640 194",tabindex:0,role:"group","aria-label":"Архів · "+unit+" · стрілки переміщують курсор"});
      const x=t=>49+(t-range.start)/(range.end-range.start)*576,y=v=>153-(v-min+pad)/(max-min+2*pad)*120;
      for(let j=0;j<4;j++){
        const v=min-pad+(max-min+2*pad)*j/3,t=range.start+(range.end-range.start)*j/3;
        add(svg,svgNode("line",{x1:49,x2:625,y1:y(v),y2:y(v),class:"product-gridline"}),svgNode("text",{x:44,y:y(v)+4,"text-anchor":"end",class:"product-axis"},pretty(v,2)),svgNode("text",{x:x(t),y:184,"text-anchor":j===0?"start":j===3?"end":"middle",class:"product-axis"},localValue(new Date(t)).slice(range.end-range.start>86400000?5:11).replace("T"," ")));
      }
      svg.appendChild(svgNode("text",{x:5,y:15,class:"product-axis"},unit));
      for(const i of ids){
        const points=display[i].points,steps=points.slice(1).map((p,n)=>Date.parse(p.observed_at_utc)-Date.parse(points[n].observed_at_utc)).filter(v=>v>0).sort((a,b)=>a-b),gap=3*(steps[Math.floor((steps.length-1)/2)]||Infinity);
        let prev=null,path="";const color=palette[i%palette.length];
        for(const p of points){const t=Date.parse(p.observed_at_utc),v=numericValue(p.value_decimal);if(v===null||!Number.isFinite(t)){prev=null;continue;}const first=prev===null||t-prev>gap;
          path+=(first?" M":" L")+x(t)+" "+y(v);if(first)svg.appendChild(svgNode("circle",{cx:x(t),cy:y(v),r:2,fill:color}));prev=t;}
        svg.appendChild(svgNode("path",{d:path,stroke:color,fill:"none","stroke-width":2.5,"stroke-dasharray":i%2?"7 3":"none"}));
      }
      const cursor=svgNode("line",{y1:22,y2:155,class:"product-cursor"}),caption=svgNode("text",{x:625,y:16,"text-anchor":"end",class:"product-chart-label"});add(svg,cursor,caption);
      cursors.push(t=>{cursor.setAttribute("x1",x(Date.parse(t)));cursor.setAttribute("x2",x(Date.parse(t)));caption.textContent=fullTime(t);});
      const eventX=e=>{const p=svg.createSVGPoint();p.x=e.clientX;p.y=e.clientY;return Math.max(0,Math.min(1,(p.matrixTransform(svg.getScreenCTM().inverse()).x-49)/576));};
      const brush=svgNode("rect",{y:22,height:133,width:0,fill:"#548cd0",opacity:".2","pointer-events":"none"});svg.appendChild(brush);
      let drag=null;
      svg.onpointermove=e=>{if(drag){const f=eventX(e);brush.setAttribute("x",49+Math.min(f,drag.f)*576);brush.setAttribute("width",Math.abs(f-drag.f)*576);}};
      svg.onpointerdown=e=>{drag={x:e.clientX,f:eventX(e)};svg.setPointerCapture(e.pointerId);};
      svg.onpointercancel=()=>{drag=null;brush.setAttribute("width",0);};
      svg.onpointerup=e=>{if(!drag)return;const f=eventX(e),g=drag.f,moved=Math.abs(e.clientX-drag.x)>10;drag=null;brush.setAttribute("width",0);
        const point=u=>Math.round(range.start+u*(range.end-range.start));
        if(moved&&Math.abs(point(f)-point(g))>=1){range={start:point(Math.min(f,g)),end:point(Math.max(f,g))};inputs();refresh();}
        else {const target=point(f);select(times.reduce((a,b)=>Math.abs(Date.parse(a)-target)<=Math.abs(Date.parse(b)-target)?a:b));}};
      svg.onkeydown=e=>{if(["Home","End","ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();if(e.key==="Home"||e.key==="End")select(e.key==="Home"?times[0]:times.at(-1));else inspect.querySelectorAll("button")[e.key==="ArrowLeft"?0:1]?.click();}};
      const modern=makeProductChart({lines:ids.map(i=>({label:series[i].label,key:series[i].key,device_key:series[i].d,slot:Number(devices.find(d=>d.device_key===series[i].d)?.slot_no||1),dashed:i%2===1,points:display[i].points.map(p=>numericValue(p.value_decimal)===null?{...p,value_decimal:null}:p)})),unit,start:range.start,end:range.end,zoom:true,initialStamp:selected,onSelect:stamp=>select(stamp),fallback:()=>svg});
      if(modern)cursors.push(t=>modern.showStamp(Date.parse(t),null,t));
      plot.appendChild(modern||svg);if(!modern)window.RakursV7?.fitChart?.(svg);
    }
  }
  async function refresh(){
    if(!current(cycle)||!setRange(range.start,range.end))return;
    // Deep links, initial visits, reset and hour zoom all change the query
    // interval; publish it before fetching graph/table/export data.
    if(selected&&(Date.parse(selected)<range.start||Date.parse(selected)>range.end))selected=null;
    stopExport();const token=++revision;++detailRevision;
    display=[];times=[];cursors=[];updateActions();
    plot.replaceChildren();inspect.replaceChildren();chips.replaceChildren();coverage.replaceChildren();status.textContent="Читання архіву…";download.disabled=true;graphDownload.disabled=true;engineeringDownload.disabled=true;
    for(const s of (series.length>1?series:[])){const chip=action(s.label+" ×",()=>{series=series.filter(v=>v!==s);refresh();});chip.disabled=series.length===1;chip.setAttribute("aria-label","Прибрати "+s.label);chips.appendChild(chip);}
    try{
      const loaded=[],requested=[...series];
      for(let i=0;i<requested.length;i+=READ_CONCURRENCY){
        if(!current(cycle)||token!==revision)return;
        loaded.push(...await Promise.all(requested.slice(i,i+READ_CONCURRENCY).map(s=>api(query(s)+"&resolution=auto"))));
      }
      if(!current(cycle)||token!==revision)return;
      display=loaded.map(l=>({...l,points:(l.points||[]).filter(p=>stampKey(p.observed_at_utc))}));times=[...new Set(display.flatMap(l=>l.points.map(p=>stampKey(p.observed_at_utc))))].sort();
      for(const [i,line] of display.entries()){
        const card=element("div","");
        add(card,element("strong","",series[i].label),
          element("small","",pointCountLabel(line)),
          element("small","",Number.isInteger(line.sample_count)&&line.sample_count>=line.points.length?"Первинних записів у вибірці: "+line.sample_count.toLocaleString("uk-UA"):"Кількість усіх первинних записів не підтверджена"),
          element("small","",line.points?.length?"Джерело: "+deviceLabel(devices.find(d=>d.device_key===series[i].d)):"За період записів немає"));
        coverage.appendChild(card);
      }
      const invalidTimes=loaded.reduce((n,l,i)=>n+(l.points||[]).length-display[i].points.length,0);
      status.textContent=invalidTimes?"Записи з некоректним часом виключено з графіка: "+invalidTimes:times.length?(clippedLink?"Посилання обмежено першими "+MAX_SERIES+" серіями.":""):"За вибраний період немає записів.";download.disabled=!times.length;graphDownload.disabled=!times.length;engineeringDownload.disabled=!times.length;
      if(!times.length)return;
      draw();await select(selected&&Date.parse(selected)>=range.start&&Date.parse(selected)<=range.end?selected:times.at(-1));
    }catch(e){if(current(cycle)&&token===revision)status.textContent="Архів недоступний: "+e.message;}
  }
  await refresh();
}
    return Object.freeze({renderHistory,renderArchive});
  }
  root.RakursArchiveRoutes=Object.freeze({create});
})(window);
