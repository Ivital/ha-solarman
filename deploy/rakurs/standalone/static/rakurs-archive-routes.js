"use strict";
/* History and archive UI; shared range and cursor ownership stays in the router. */
(function(root){
  const CONDITIONAL_DIGEST="bfafc001ea655db79d851b8cac8975e7153289255e2a4ccccd2f3c480dac1314";
  const CONDITIONAL_START=Date.parse("2026-12-14T21:46:27.717512Z"),CONDITIONAL_END=Date.parse("2026-12-14T21:46:59.439631Z");
  function conditionalArchivePoints(report,key,slot,start,end){
    if(slot!==1||!Number.isFinite(start)||!Number.isFinite(end)||start>end||
       report?.format!=="rakurs.conditional-candidate.v1"||report.scope!=="V1066_R12_TRANSIENT"||
       report.rows!==68||report.frames!==4||report.signals!==64||report.import_available!==false||
       report.aggregate_eligible!==false||report.firmware_compatibility_proven!==false||
       report.database_writes!==0||report.quality!=="conditional_unapproved"||report.candidates?.length!==68)return [];
    const frames=new Set([1271477,1271506,1271534,1271538]);
    const points=[];
    for(const row of report.candidates){
      if(row.signal_key!==key||row.signal_id==null||row.quality!=="conditional_unapproved"||!frames.has(row.frame_id))continue;
      const t=Date.parse(row.observed_at_utc),v=row.candidate_signal_value;
      if(typeof v!=="string"||!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(v)||!Number.isFinite(Number(v))||
         !Number.isFinite(t)||t<start||t>end||t<CONDITIONAL_START||t>CONDITIONAL_END)continue;
      points.push({observed_at_utc:row.observed_at_utc,value_decimal:v,frame_id:row.frame_id,quality:"conditional_unapproved"});
    }
    if(points.length>4||new Set(points.map(p=>p.frame_id)).size!==points.length)return [];
    return points.sort((a,b)=>a.observed_at_utc.localeCompare(b.observed_at_utc));
  }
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
function historyArchiveSwitch(active){
  const bar=element("nav","history-mode-switch");bar.setAttribute("aria-label","Історія й архів");
  for(const [route,label] of [["history","Історія"],["archive","Архів"]]){
    const link=element("a",route===active?"active":"",label);link.href="#/"+route;
    if(route===active)link.setAttribute("aria-current","page");
    bar.appendChild(link);
  }
  main.appendChild(bar);
}
async function renderHistory(cycle, archived) {
  addStatusMessage();
  section((archived ? "Архів вимірювань" : "Історія показників") +
    " · Deye №" + state.selectedSlotNo,
    "Графік і журнал обраного інвертора · час Київ");
  historyArchiveSwitch("history");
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
      // Extrema resolution keeps the minimum and maximum of each chart
      // bucket, not every record; say so, or the rows read as a slow poll.
      head.appendChild(element("span", "subtle", result.resolution==="extrema"
        ? "Мінімуми й максимуми інтервалів графіка, до 30 останніх · не всі записи архіву · час Київ"
        : "До 30 останніх отриманих точок · час Київ · MySQL"));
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
  historyArchiveSwitch("archive");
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
  const systemMode=params.get("mode")==="system";
  let showConditional=false,conditionalReport=null,conditionalBySeries=[];
  const conditionalAllowed=!systemMode&&state.role==="admin";
  let systemScope=params.get("scope")==="master_external_ct"?"master_external_ct":"native_branch_sum",siteReport=null;
  const fields=element("div","settings-fields"),actions=element("div","archive-actions"),chips=element("div","archive-chips"),coverage=element("div","archive-series-summary"),plot=element("div","archive-plots"),inspect=element("div","archive-inspect"),status=element("p","subtle");
  const search=settingsField(fields,"Пошук показника","","search"),picker=settingsField(fields,"Показник","","select",[]);
  const device=settingsField(fields,"Джерело",focus?.device||primary.device_key,"select",devices.map(d=>[d.device_key,deviceLabel(d)]));
  picker.setAttribute("aria-label","Показник");device.setAttribute("aria-label","Джерело");
  const latest=devices.flatMap(d=>Object.values(d.values||{})).map(p=>Date.parse(p.observed_at_utc)).filter(Number.isFinite);
  const anchor=focus?Date.parse(focus.stamp):latest.length?Math.max(...latest):Date.now();
  let initial=focus?{start:anchor-3600000,end:Math.floor(anchor/60000)*60000+59999}:ranges.analysis||ranges.overview||{start:anchor-72*3600000+60000,end:anchor};
  const maxSpan=systemMode?25*3600000:31*86400000;
  const validRange=(a,b)=>Number.isFinite(a)&&Number.isFinite(b)&&a<b&&b-a<=maxSpan;
  const sa=Date.parse(params.get("a")),sb=Date.parse(params.get("b"));
  const shortened=systemMode&&Number.isFinite(sa)&&Number.isFinite(sb)&&sb-sa>maxSpan;
  if(validRange(sa,sb))initial={start:sa,end:sb};
  else if(shortened)initial={start:sb-24*3600000,end:sb};
  if(!validRange(initial.start,initial.end))initial={start:initial.end-Math.min(maxSpan,24*3600000),end:initial.end};
  let range={...initial},whole={...range},selected=focus?.stamp||params.get("t")||productCharts()?.getCursor()||null,series=[],revision=0,detailRevision=0;
  const stampKey=s=>{
    if(typeof s!=="string"||!s.trim())return null;
    const t=Date.parse(s);if(!Number.isFinite(t))return null;
    const frac=(String(s).match(/\.(\d+)(?:Z|[+-]\d\d:\d\d)$/)||[])[1]||"";
    return new Date(t).toISOString().slice(0,19)+"."+frac.padEnd(6,"0").slice(0,6)+"Z";
  };
  const micros=s=>{const k=stampKey(s);return k?Date.parse(k)*1000+Number(k.slice(23,26)):NaN;};
  selected=stampKey(selected);
  const wa=Date.parse(params.get("wa")),wb=Date.parse(params.get("wb"));if(validRange(wa,wb)&&wa<=range.start&&wb>=range.end)whole={start:wa,end:wb};
  const fullTime=typeof exactTime==="function"?exactTime:time;
  const begin=settingsField(fields,"Від (час Києва)",localValue(new Date(range.start)),"datetime-local");
  const end=settingsField(fields,"До (час Києва)",localValue(new Date(range.end)),"datetime-local");
  const action=(label,fn)=>{const b=element("button","rv7-range",label);b.type="button";b.onclick=fn;return b;};
  const MAX_SERIES=8, READ_CONCURRENCY=2, EXPORT_LIMIT=250000;
  const systemSeries=[["pv_power","Сонячна генерація"],["load_power","Офіс"],["battery_power","АКБ"],["grid_power","Мережа"],["generator_power","Генератор"]];
  const scopeField=systemMode?settingsField(fields,"Джерело системних інтервалів",systemScope,"select",[["native_branch_sum","Сума гілок"],["master_external_ct","Зовнішні CT MASTER (не підтверджено)"]]):null;
  if(systemMode)for(const c of [search,picker,device])c.parentElement.remove();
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
  if(systemMode)series=systemSeries.map(([key,label])=>({key,d:"system",unit:"кВт",label:"Система · "+label}));
  search.oninput=()=>{filter(picker.value);updateActions();};picker.onchange=()=>{syncSource();updateActions();};
  device.onchange=()=>{preferredDevice=device.value;updateActions();};
  function inputs(){begin.value=localValue(new Date(range.start));end.value=localValue(new Date(range.end));}
  const apply=action("Знайти в архіві",()=>{
    const a=+parseKyiv(begin.value,false),b=+parseKyiv(end.value,!systemMode);
    if((!systemMode&&!picker.value)||!validRange(a,b)){status.textContent=systemMode?"Системний архів: період до 25 годин.":"Оберіть показник і період до 31 доби.";return;}
    range={start:a,end:b};whole={...range};selected=null;sharedCursor(null);if(!systemMode){series=[];addSeries(picker.value,device.value);}refresh();
  });
  const addLine=action("Додати показник поруч",()=>{if(!picker.value){status.textContent="Показників не знайдено.";return;}if(!sourceFor(picker.value,device.value)){status.textContent="Джерело недоступне.";return;}if(addSeries(picker.value,device.value))refresh();else status.textContent=series.length>=MAX_SERIES?"Доступно до "+MAX_SERIES+" серій одночасно.":"Цей показник уже вибрано.";});
  function updateActions(){if(systemMode){apply.disabled=false;addLine.disabled=true;return;}const available=!!picker.value&&!!sourceFor(picker.value,device.value);addLine.disabled=!available||series.length>=MAX_SERIES;apply.disabled=!available;if(!available)status.textContent=picker.value?"Джерело недоступне.":"Показників не знайдено.";}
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
  let pendingZoom=null;
  const commitZoom=action("Застосувати масштаб",()=>{if(!pendingZoom)return;range={...pendingZoom};inputs();refresh();});
  commitZoom.disabled=true;
  function stageZoom(a,b){
    a=Math.max(range.start,Math.floor(a));b=Math.min(range.end,Math.ceil(b));
    pendingZoom=validRange(a,b)&&(a>range.start||b<range.end)?{start:a,end:b}:null;
    commitZoom.disabled=!pendingZoom;
    if(pendingZoom)status.textContent="Масштаб вибрано. Застосуйте його для читання точнішої архівної вибірки.";
  }
  const urlFor=(mode=systemMode?"system":"local")=>{
    const p=new URLSearchParams({mode,a:new Date(range.start).toISOString(),b:new Date(range.end).toISOString(),wa:new Date(whole.start).toISOString(),wb:new Date(whole.end).toISOString()});
    if(mode==="system")p.set("scope",systemScope);
    for(const v of (systemMode?params.getAll("s"):series.map(s=>s.d+"/"+s.key)))p.append("s",v);
    if(selected)p.set("t",selected);return location.origin+location.pathname+"#/archive?"+p;
  };
  const modeSwitch=action(systemMode?"Локальні записи":"Системні інтервали",()=>{location.hash=urlFor(systemMode?"local":"system").split("#")[1];});
  if(scopeField)scopeField.onchange=()=>{systemScope=scopeField.value;selected=null;sharedCursor(null);refresh();};
  const share=action("Скопіювати посилання",async()=>{const url=urlFor();try{await navigator.clipboard.writeText(url);status.textContent="Посилання на вибірку скопійовано.";}catch(_){const a=element("a","","Посилання на вибірку");a.href=url;status.replaceChildren(a);}});
  const query=s=>"/history/range?"+new URLSearchParams({device:s.d,key:s.key})+"&"+rangeQuery(range);
  const cancelExport=action("Скасувати експорт",()=>stopExport("Експорт скасовано. Файл не створено."));
  cancelExport.disabled=true;
  const graphDownload=action(systemMode?"CSV системних інтервалів":"CSV точок графіка",()=>{
    if(!times.length||exportJob)return;
    if(systemMode){if(!siteReport)return;saveCsv([window.RakursV7Model.siteHistoryCsv(siteReport)],"rakurs-system-archive-"+systemScope+"-"+begin.value.slice(0,10));status.textContent="CSV системних інтервалів сформовано з тієї самої вибірки. Це оцінка, не первинні записи.";return;}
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
  addLine.hidden=systemMode;download.hidden=systemMode;engineeringDownload.hidden=systemMode;cancelExport.hidden=systemMode;
  add(chooseActions,apply);if(!systemMode)add(chooseActions,addLine);add(chooser,element("summary","","Показники й період"),fields,chooseActions);
  download.title="Повні первинні записи, до 250 000 значень";graphDownload.title="Тільки точки поточного графіка, включно з відібраними екстремумами";
  status.setAttribute("role","status");
  const diagnostic=element("details","archive-coverage-details"),diagnosticBody=element("div",""),diagnosticButton=action("Перевірити первинні прогалини",()=>loadCoverage());
  const threshold=element("select","");threshold.setAttribute("aria-label","Поріг прогалини");
  for(const n of [60,120,300,900]){const o=element("option","",n+" с");o.value=String(n);threshold.appendChild(o);}threshold.value="120";
  add(diagnostic,element("summary","","Покриття первинних записів"),element("p","subtle","Діагностика за фактичними часовими мітками до 25 годин; поріг не є доказом пропущеного опитування."),threshold,diagnosticButton,diagnosticBody);
  diagnostic.hidden=systemMode;
  const conditionalControl=element("label",""),conditionalCheck=element("input",""),conditionalStatus=element("p","subtle","");
  conditionalCheck.type="checkbox";
  conditionalCheck.setAttribute("aria-label","Показати умовні вимірювання V1066");
  conditionalStatus.setAttribute("aria-live","polite");
  add(conditionalControl,conditionalCheck,element("span",""," Показати умовні вимірювання V1066"));
  conditionalCheck.onchange=()=>{showConditional=conditionalCheck.checked;refresh();};
  conditionalControl.hidden=!conditionalAllowed;conditionalStatus.hidden=!conditionalAllowed;
  if(systemMode)root.appendChild(element("p","subtle","Системний архів V2 · розрахункові спільні UTC5-інтервали; лише повні інтервали мають середню потужність. SOC доступний у локальному архіві MASTER. Фізична топологія та знаки не підтверджені."));
  add(actions,modeSwitch,prevPeriod,nextPeriod,zoom,commitZoom,reset,share,graphDownload);if(!systemMode)add(actions,download,engineeringDownload,cancelExport);add(root,chooser,actions,chips,status,coverage,diagnostic);
  if(conditionalAllowed)add(root,conditionalControl,conditionalStatus);
  add(root,plot,inspect);
  async function loadCoverage(){
    if(systemMode||range.end-range.start>25*3600000){diagnosticBody.textContent="Виберіть проміжок до 25 годин.";return;}
    const token=revision,requested=[...series],windowRange={...range},limit=threshold.value;
    diagnosticButton.disabled=true;diagnosticBody.textContent="Перевірка первинних записів…";
    try{
      const reports=[];
      for(let i=0;i<requested.length;i+=READ_CONCURRENCY){
        if(!current(cycle)||token!==revision)return;
        reports.push(...await Promise.all(requested.slice(i,i+READ_CONCURRENCY).map(async s=>{
          try{return await api("/archive/series-coverage?"+new URLSearchParams({key:s.key,device:s.d,gap_seconds:limit})+"&"+(windowRange.end-windowRange.start===25*3600000?new URLSearchParams({start:new Date(windowRange.start).toISOString(),end:new Date(windowRange.end).toISOString()}):rangeQuery(windowRange)));}
          catch(e){return {state:"unavailable"};}
        })));
      }
      if(!current(cycle)||token!==revision)return;
      diagnosticBody.replaceChildren();
      reports.forEach((r,i)=>{
        const box=element("div","archive-series-summary"),card=element("div","");
        card.appendChild(element("strong","",requested[i].label));
        if(r.state==="empty"){card.appendChild(element("small","","За період немає первинних записів."));}
        else if(r.method!=="stored_timestamp_gaps_v1"||r.state!=="available"){card.appendChild(element("small","","Діагностика недоступна."));}
        else{
          const seconds=n=>n==null?"—":pretty(n/1000000,3)+" с";
          add(card,element("small","","Записів: "+r.record_count+" · числових: "+r.finite_count),
            element("small","","Якість: "+Object.entries(r.quality_counts||{}).map(([q,n])=>q+": "+n).join("; ")),
            element("small","","Перший / останній: "+fullTime(stampKey(r.first_at))+" — "+fullTime(stampKey(r.last_at))),
            element("small","","Без спостережень до / після: "+seconds(r.leading_unobserved_us)+" / "+seconds(r.trailing_unobserved_us)),
            element("small","","Внутрішні проміжки > "+limit+" с: "+r.interior_gap_count+" · найдовший "+seconds(r.longest_interior_gap_us)));
          for(const gap of r.largest_gaps||[])card.appendChild(element("small","",fullTime(stampKey(gap.after_utc))+" — "+fullTime(stampKey(gap.before_utc))+" · "+seconds(gap.duration_us)));
        }
        box.appendChild(card);diagnosticBody.appendChild(box);
      });
    }finally{if(current(cycle)&&token===revision)diagnosticButton.disabled=false;}
  }
  const palette=["#347bc6","#bb7619","#168d79","#9268bf","#bb5865","#537c86"];
  let display=[],times=[],cursors=[];
  const exactFmt=v=>{
    if(numericValue(v)===null)return "—";
    const raw=String(v).trim();
    // Decimal zero may be serialized as 0E-9; preserve other exact digits.
    if(/^[+-]?0+(?:\.0*)?(?:[eE][+-]?\d+)?$/.test(raw))return "0";
    // Three decimals are enough to read; the exact value stays in CSV export.
    const n=Number(raw),shown=Math.abs(n)>=1000?pretty(n,1):pretty(n,3);
    return shown;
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
      series.forEach((s,i)=>{const p=row[i],v=p?.value_decimal;const entry=element("div","");add(entry,element("small","",s.label),element("strong","",numericValue(v)===null?"—":exactFmt(v)+" "+s.unit),element("small","archive-point-quality",systemMode?(p?.value_decimal==null?"Неповний інтервал":"Розрахункове середнє"):qualityLabel(p)));values.appendChild(entry);});
      const table=element("table","data-table"),header=element("tr","");header.appendChild(element("th","","Час (Київ)"));
      for(const s of series)header.appendChild(element("th","",s.label+" · "+s.unit));table.appendChild(header);
      for(const k of stamps.slice(Math.max(0,idx-2),idx+3)){
        const tr=element("tr",k===t?"archive-active":""),td=element("td","");
        td.appendChild(action(fullTime(k),()=>select(k)));tr.appendChild(td);
        series.forEach((_,i)=>tr.appendChild(element("td","",exactFmt(map.get(k)?.[i]?.value_decimal))));
        tr.onclick=()=>{if(selected!==k)select(k);};table.appendChild(tr);
      }
      const wrap=element("div","archive-rows");wrap.appendChild(table);
      inspect.replaceChildren(element("strong","period-reading",fullTime(t)+(systemMode?" · середина інтервалу":"")+(series.length===1?" · "+exactFmt(row[0]?.value_decimal)+" "+series[0].unit:"")),nav,values,wrap);
    }catch(e){if(current(cycle)&&token===detailRevision)inspect.textContent="Записи недоступні: "+e.message;}
  }
  function navigate(key){if(key==="Home"||key==="End")select(key==="Home"?times[0]:times.at(-1));else inspect.querySelectorAll("button")[key==="ArrowLeft"?0:1]?.click();}
  function draw(){
    plot.replaceChildren();cursors=[];
    const groups=new Map();series.forEach((s,i)=>{if(!groups.has(s.unit))groups.set(s.unit,[]);groups.get(s.unit).push(i);});
    const svgNode=(tag,attrs={},txt)=>{const n=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);if(txt!==undefined)n.textContent=txt;return n;};
    for(const [unit,ids] of groups){
      const legend=element("div","archive-legend");for(const i of ids){const label=element("strong","",series[i].label);label.style.borderColor=palette[i%palette.length];legend.appendChild(label);}if(series.length>1)plot.appendChild(legend);
      const conditional=ids.flatMap(i=>(conditionalBySeries[i]||[]).map(p=>({...p,label:series[i].label})));
      if(conditional.length){
        plot.appendChild(element("p","subtle","◇ Умовні точки V1066 · не підтверджені вимірювання · не включено до CSV та статистики"));
        const detail=element("details","");detail.appendChild(element("summary","","Умовні значення ("+conditional.length+")"));
        const list=element("ul","");
        for(const p of conditional)list.appendChild(element("li","",fullTime(stampKey(p.observed_at_utc))+" · "+p.label+" = "+exactFmt(p.value_decimal)+" "+unit+" · кадр "+p.frame_id));
        detail.appendChild(list);plot.appendChild(detail);
      }
      const values=ids.flatMap(i=>display[i].points.map(p=>numericValue(p.value_decimal)).filter(v=>v!==null));
      for(const p of conditional)values.push(Number(p.value_decimal));
      if(!values.length){plot.appendChild(element("p","subtle","Немає числових вимірювань за цей період."));continue;}
      const min=values.reduce((a,b)=>Math.min(a,b)),max=values.reduce((a,b)=>Math.max(a,b)),pad=Math.max(.01,(max-min)*.08);
      const svg=svgNode("svg",{class:"chart product-timeseries",viewBox:"0 0 640 194",tabindex:0,role:"group","aria-label":"Архів · "+unit+" · стрілки переміщують курсор"});
      const x=t=>49+(t-range.start*1000)/((range.end-range.start)*1000+(systemMode?0:999))*576,y=v=>153-(v-min+pad)/(max-min+2*pad)*120;
      for(let j=0;j<4;j++){
        const v=min-pad+(max-min+2*pad)*j/3,t=range.start+(range.end-range.start)*j/3;
        add(svg,svgNode("line",{x1:49,x2:625,y1:y(v),y2:y(v),class:"product-gridline"}),svgNode("text",{x:44,y:y(v)+4,"text-anchor":"end",class:"product-axis"},pretty(v,2)),svgNode("text",{x:x(t*1000),y:184,"text-anchor":j===0?"start":j===3?"end":"middle",class:"product-axis"},localValue(new Date(t)).slice(range.end-range.start>86400000?5:11).replace("T"," ")));
      }
      svg.appendChild(svgNode("text",{x:5,y:15,class:"product-axis"},unit));
      for(const i of ids){
        const points=display[i].points,steps=points.slice(1).map((p,n)=>micros(p.observed_at_utc)-micros(points[n].observed_at_utc)).filter(v=>v>0).sort((a,b)=>a-b),gap=3*(steps[Math.floor((steps.length-1)/2)]||Infinity);
        let prev=null,path="";const color=palette[i%palette.length];
        for(const p of points){const t=micros(p.observed_at_utc),v=numericValue(p.value_decimal);if(v===null||!Number.isFinite(t)){prev=null;continue;}const first=prev===null||t-prev>gap;
          path+=(first?" M":" L")+x(t)+" "+y(v);if(first)svg.appendChild(svgNode("circle",{cx:x(t),cy:y(v),r:2,fill:color}));prev=t;}
        svg.appendChild(svgNode("path",{d:path,stroke:color,fill:"none","stroke-width":2.5,"stroke-dasharray":i%2?"7 3":"none"}));
      }
      for(const p of conditional){
        const px=x(micros(p.observed_at_utc)),py=y(Number(p.value_decimal));
        const mark=svgNode("path",{d:"M "+px+" "+(py-5)+" L "+(px+5)+" "+py+" L "+px+" "+(py+5)+" L "+(px-5)+" "+py+" Z",fill:"#eab308",stroke:"#92400e","stroke-width":1.5,"data-conditional":"V1066"});
        mark.appendChild(svgNode("title",{},"Умовне V1066 · "+p.label+" · "+fullTime(stampKey(p.observed_at_utc))+" · "+p.value_decimal+" "+unit+" · кадр "+p.frame_id));
        svg.appendChild(mark);
      }
      const cursor=svgNode("line",{y1:22,y2:155,class:"product-cursor"}),caption=svgNode("text",{x:625,y:16,"text-anchor":"end",class:"product-chart-label"});add(svg,cursor,caption);
      cursors.push(t=>{svg.dataset.stamp=t;cursor.setAttribute("x1",x(micros(t)));cursor.setAttribute("x2",x(micros(t)));caption.textContent=fullTime(t);});
      const eventX=e=>{const p=svg.createSVGPoint();p.x=e.clientX;p.y=e.clientY;return Math.max(0,Math.min(1,(p.matrixTransform(svg.getScreenCTM().inverse()).x-49)/576));};
      const brush=svgNode("rect",{y:22,height:133,width:0,fill:"#548cd0",opacity:".2","pointer-events":"none"});svg.appendChild(brush);
      let drag=null;
      svg.onpointermove=e=>{if(drag){const f=eventX(e);brush.setAttribute("x",49+Math.min(f,drag.f)*576);brush.setAttribute("width",Math.abs(f-drag.f)*576);}};
      svg.onpointerdown=e=>{drag={x:e.clientX,f:eventX(e)};svg.setPointerCapture(e.pointerId);};
      svg.onpointercancel=()=>{drag=null;brush.setAttribute("width",0);};
      svg.onpointerup=e=>{if(!drag)return;const f=eventX(e),g=drag.f,moved=Math.abs(e.clientX-drag.x)>10;drag=null;brush.setAttribute("width",0);
        const point=u=>Math.round(range.start+u*(range.end-range.start));
        if(moved&&Math.abs(point(f)-point(g))>=1){stageZoom(point(Math.min(f,g)),point(Math.max(f,g)));if(pendingZoom){brush.setAttribute("x",49+Math.min(f,g)*576);brush.setAttribute("width",Math.abs(f-g)*576);}}
        else {const target=range.start*1000+f*(range.end-range.start)*1000;
          if(systemMode){const p=display[ids[0]].points.find(p=>micros(p.interval_start_utc)<=target&&target<micros(p.interval_end_utc));if(p)select(p.observed_at_utc);}
          else if(times.length)select(times.reduce((a,b)=>Math.abs(micros(a)-target)<=Math.abs(micros(b)-target)?a:b));}};
      svg.onkeydown=e=>{if(["Home","End","ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();navigate(e.key);}};
      const modern=makeProductChart({lines:ids.map(i=>({label:series[i].label,key:series[i].key,device_key:series[i].d,slot:Number(devices.find(d=>d.device_key===series[i].d)?.slot_no||1),dashed:i%2===1,points:display[i].points.map(p=>numericValue(p.value_decimal)===null?{...p,value_decimal:null}:p)})),conditionalPoints:conditional,unit,start:range.start,end:range.end,zoom:true,calendarIntervals:systemMode,initialStamp:selected,onSelect:stamp=>select(stamp),onNavigate:key=>navigate(key),onZoomChange:(a,b)=>{if(current(cycle)&&plot.contains(modern))stageZoom(a,b);},fallback:()=>svg});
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
    display=[];times=[];cursors=[];conditionalBySeries=[];conditionalStatus.textContent="";siteReport=null;pendingZoom=null;commitZoom.disabled=true;diagnosticButton.disabled=false;diagnosticBody.replaceChildren();updateActions();
    plot.replaceChildren();inspect.replaceChildren();chips.replaceChildren();coverage.replaceChildren();status.textContent="Читання архіву…";download.disabled=true;graphDownload.disabled=true;engineeringDownload.disabled=true;
    for(const s of (!systemMode&&series.length>1?series:[])){const chip=action(s.label+" ×",()=>{series=series.filter(v=>v!==s);refresh();});chip.disabled=series.length===1;chip.setAttribute("aria-label","Прибрати "+s.label);chips.appendChild(chip);}
    try{
      const loaded=[],requested=[...series];
      if(systemMode){
        const model=window.RakursV7Model;
        const report=await model.loadSiteHistory((start,end)=>api("/parallel/site-history?"+new URLSearchParams({start,end})),systemScope,range.start,range.end,()=>!current(cycle)||token!==revision);
        if(!current(cycle)||token!==revision)return;
        siteReport=report;loaded.push(...requested.map(s=>model.siteHistoryRows(report,s.key)));
      }else for(let i=0;i<requested.length;i+=READ_CONCURRENCY){
        if(!current(cycle)||token!==revision)return;
        loaded.push(...await Promise.all(requested.slice(i,i+READ_CONCURRENCY).map(s=>api(query(s)+"&resolution=auto"))));
      }
      if(!current(cycle)||token!==revision)return;
      display=loaded.map(l=>({...l,points:(l.points||[]).filter(p=>stampKey(p.observed_at_utc))}));times=[...new Set(display.flatMap(l=>l.points.map(p=>stampKey(p.observed_at_utc))))].sort();
      if(systemMode&&siteReport){const buckets=siteReport.scenario.buckets;const covered=buckets.reduce((n,b)=>n+Number(b.covered_seconds),0),expected=buckets.reduce((n,b)=>n+Number(b.expected_seconds),0);const c=element("div","");add(c,element("strong","","Спільне покриття V2"),element("small","",pretty(100*covered/expected,2)+"% · "+buckets.filter(b=>b.state==="full").length+" повних / "+buckets.length+" інтервалів"),element("small","","Повернуто: "+fullTime(stampKey(buckets[0].start))+" — "+fullTime(stampKey(buckets.at(-1).end))));coverage.appendChild(c);}
      for(const [i,line] of display.entries()){
        const card=element("div","");
        add(card,element("strong","",series[i].label),
          element("small","",systemMode?line.points.length+" інтервалів":pointCountLabel(line)),
          element("small","",systemMode?"Розрахунковий ряд V2":Number.isInteger(line.sample_count)&&line.sample_count>=line.points.length?"Первинних записів у вибірці: "+line.sample_count.toLocaleString("uk-UA"):"Кількість усіх первинних записів не підтверджена"),
          element("small","",systemMode?"Джерело: "+systemScope:line.points?.length?"Джерело: "+deviceLabel(devices.find(d=>d.device_key===series[i].d)):"За період записів немає"));
        coverage.appendChild(card);
      }
      const invalidTimes=loaded.reduce((n,l,i)=>n+(l.points||[]).length-display[i].points.length,0);
      status.textContent=invalidTimes?"Записи з некоректним часом виключено з графіка: "+invalidTimes:times.length?(shortened?"Системний режим обмежено останніми 24 годинами вибраного проміжку.":clippedLink?"Посилання обмежено першими "+MAX_SERIES+" серіями.":""):"За вибраний період немає записів.";download.disabled=!times.length;graphDownload.disabled=!times.length;engineeringDownload.disabled=!times.length;
      if(conditionalAllowed&&showConditional){
        if(range.end<CONDITIONAL_START||range.start>CONDITIONAL_END)conditionalStatus.textContent="У вибраному періоді немає умовних точок V1066.";
        else if(!requested.some(s=>Number(devices.find(d=>d.device_key===s.d)?.slot_no)===1))conditionalStatus.textContent="Пакет V1066 стосується лише Deye №1.";
        else try{
          const report=conditionalReport||await api("/jsonl-intake/"+CONDITIONAL_DIGEST+"/reconcile");
          if(!current(cycle)||token!==revision)return;
          if(report?.format!=="rakurs.conditional-candidate.v1"||report.scope!=="V1066_R12_TRANSIENT"||report.rows!==68||
             report.frames!==4||report.signals!==64||report.quality!=="conditional_unapproved"||
             report.import_available!==false||report.aggregate_eligible!==false||report.firmware_compatibility_proven!==false||
             report.database_writes!==0||report.candidates?.length!==68)throw Error("Цілісність пакета не підтверджено");
          conditionalReport=report;
          conditionalBySeries=requested.map(s=>conditionalArchivePoints(report,s.key,Number(devices.find(d=>d.device_key===s.d)?.slot_no),range.start,range.end));
          const count=conditionalBySeries.reduce((n,p)=>n+p.length,0);
          conditionalStatus.textContent=count?"Умовних точок: "+count+". Окремий шар; підтверджена історія, CSV і статистика незмінні.":"У вибраних показниках немає умовних точок.";
        }catch(e){if(!current(cycle)||token!==revision)return;conditionalStatus.textContent="Умовні дані недоступні: "+(e.message||"помилка API");}
      }
      if(!times.length&&!conditionalBySeries.some(p=>p.length))return;
      draw();if(!times.length)return;await select(selected&&(systemMode?times.includes(selected):Date.parse(selected)>=range.start&&Date.parse(selected)<=range.end)?selected:times.at(-1));
    }catch(e){if(current(cycle)&&token===revision)status.textContent="Архів недоступний: "+e.message;}
  }
  await refresh();
}
    return Object.freeze({renderHistory,renderArchive});
  }
  root.RakursArchiveRoutes=Object.freeze({create,conditionalArchivePoints});
})(window);
