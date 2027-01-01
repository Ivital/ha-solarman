"use strict";
// Rakurs standalone: the ONLY data API is this app's /api/v1/* backed by MySQL.
const base = "/api/v1";
const views = [
  ["overview", "Огляд", "◈"],
  ["pv", "Сонце", "☀"],
  ["battery", "Акумулятор", "▣"],
  ["grid", "Мережа", "⌁"],
  ["load", "Навантаження", "⌂"],
  ["inverter", "Інвертор", "▤"],
  ["parallel", "Паралельна система", "⧉"],
  ["trends", "Графіки", "▥"],
  ["history", "Історія", "◷"],
  ["events", "Події", "◇"],
  ["archive", "Архів", "▦"],
  ["modbus", "Modbus", "▤"],
  ["registers", "Регістри V105.3", "▥"],
  ["system", "Система", "⚙"],
  ["settings", "Керування", "⚙"],
  ["jsonl-review", "Імпорт даних", "↓"]
];
const localDeviceRoute=route=>["pv","inverter","history","modbus"].includes(route);
const state = { catalog: null, status: null, verified: [], route: "overview", cycle: 0,
  selectedDeviceKey: null, selectedSlotNo: 1, role: "viewer", csrf: null };
  // The controls are explicitly Kyiv wall time, regardless of client timezone.
  const kyivFormatter=new Intl.DateTimeFormat("en-GB",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
  const localValue=date=>{
    const p=Object.fromEntries(kyivFormatter.formatToParts(date).map(x=>[x.type,x.value]));
    return p.year+"-"+p.month+"-"+p.day+"T"+p.hour+":"+p.minute;
  };
  const parseKyiv=(value,upper)=>{
    if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value))return new Date(NaN);
    const wall=Date.parse(value+":00Z");
    if(!Number.isFinite(wall))return new Date(NaN);
    const candidates=[];
    for(let offset=-180;offset<=180;offset+=30){
      const d=new Date(wall-offset*60000);
      if(localValue(d)===value)candidates.push(d.getTime());
    }
    if(!candidates.length)return new Date(NaN);
    // During autumn overlap include both occurrences, without losing samples.
    return new Date(upper?Math.max(...candidates)+59999:Math.min(...candidates));
  };

// One interval follows the operator across the three history workspaces.
let analysisRange=null, overviewRange=null, archiveFocus=null,energyProfileObserver=null,energyDiagnosticsHost=null,overviewWeatherObserver=null,overviewWeatherExpiry=null;
const productCharts=()=>window.RakursProductCharts;
function sharedCursor(stamp){productCharts()?.select(stamp);}
function sharedDay(fallback){const r=analysisRange||overviewRange;const t=productCharts()?.getCursor();return localValue(new Date(t||r?.end||fallback)).slice(0,10);}
function engineeringRow(summary,title,hint,note,tone){
  summary.replaceChildren();const b=document.createElement("b");b.className="rv7-eng-title";b.textContent=title;
  const h=document.createElement("span");h.className="rv7-eng-hint";h.textContent=hint||"";
  const st=document.createElement("span");st.className="rv7-eng-state";if(note)st.dataset.note=note;if(tone)st.dataset.tone=tone;
  summary.append(b,h,st);return summary;
}
function chooseDay(date){if(!/^\d{4}-\d\d-\d\d$/.test(date))return;const next=new Date(date+"T12:00:00Z");next.setUTCDate(next.getUTCDate()+1);const start=+parseKyiv(date+"T00:00",false),end=+parseKyiv(next.toISOString().slice(0,10)+"T00:00",false)-1;if(setRange(start,end))sharedCursor(null);}
function makeProductChart(options){return productCharts()?.create(options)||null;}
function setRange(start,end){
  if(!Number.isFinite(start)||!Number.isFinite(end)||start>=end||end-start>31*86400000)return false;
  analysisRange={start,end};productCharts()?.setRange(start,end);
  const selected=productCharts()?.getCursor();if(selected&&(Date.parse(selected)<start||Date.parse(selected)>end))sharedCursor(null);
  return true;
}
function rangeQuery(range){
  return new URLSearchParams({start:new Date(range.start).toISOString(),end:new Date(range.end).toISOString().replace(/Z$/,range.end-range.start>=31*86400000?"Z":"999Z")}).toString();
}
function rangeEditor(range,onApply){
  const controls=element("div","settings-fields");
  const from=settingsField(controls,"Від · Київ",localValue(new Date(range.start)),"datetime-local");
  const to=settingsField(controls,"До · Київ",localValue(new Date(range.end)),"datetime-local");
  const apply=element("button","settings-save","Застосувати період");
  apply.type="button";
  apply.addEventListener("click",()=>{
    const start=+parseKyiv(from.value,false),end=+parseKyiv(to.value,true);
    if(!setRange(start,end)){to.setCustomValidity("Виберіть інтервал до 31 доби");to.reportValidity();return;}
    to.setCustomValidity("");onApply();
  });
  to.addEventListener("input",()=>to.setCustomValidity(""));
  controls.syncRange=(start,end)=>{from.value=localValue(new Date(start));to.value=localValue(new Date(end));};
  controls.appendChild(apply);return controls;
}
function openArchivePoint(key,stamp,device){
  if(device){
    const select=document.getElementById("device-select");
    if(select && [...select.options].some(o=>o.value===device)){
      const opt=[...select.options].find(o=>o.value===device);
      state.selectedDeviceKey=device;state.selectedSlotNo=Number(opt.textContent.match(/№\s*(\d+)/)?.[1])||state.selectedSlotNo;
    }
  }
  sharedCursor(stamp);archiveFocus={key,stamp,device};
  location.hash="#/archive";
}
const main = document.getElementById("content");
const navigation = document.getElementById("nav");
function setupColorTheme() {
  const button = document.getElementById("theme-toggle");
  if (!button || !document.body || !document.body.setAttribute) return;
  let theme = "light";
  try { theme = localStorage.getItem("rakurs_theme") === "dark" ? "dark" : "light"; }
  catch (_error) { /* Private browsing can disable local storage. */ }
  function apply(value) {
    document.body.setAttribute("data-theme", value);
    button.textContent = value === "light" ? "☾ Темна тема" : "☀ Світла тема";
    button.setAttribute("aria-label","Темна тема");
    button.setAttribute("aria-pressed", value === "dark" ? "true" : "false");
  }
  apply(theme);
  button.addEventListener("click", () => {
    theme = theme === "light" ? "dark" : "light"; apply(theme);
    try { localStorage.setItem("rakurs_theme", theme); } catch (_error) {}
  });
}
setupColorTheme();
// Root HTML contains authoritative MySQL readings. Never erase those readings
// until the browser has fetched the same readings successfully.
const SSR_PRESENT = Boolean(main && main.querySelector(
  '.cards[aria-label="Показники Deye з бази даних"]'));
const SSR_ORIGINAL_NODES = SSR_PRESENT ?
  Array.from(main.childNodes).map(node => node.cloneNode(true)) : [];
function restoreServerReadings() {
  if (SSR_ORIGINAL_NODES.length) {
    main.replaceChildren(...SSR_ORIGINAL_NODES.map(node => node.cloneNode(true)));
    // Reveal the server snapshot only on the explicit failure path.
    main.querySelector(".rakurs-startup")?.remove();
    const fallback=main.querySelector(".rakurs-server-fallback");
    if(fallback)fallback.hidden=false;
  }
}

function element(tag, className, content) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (content !== undefined && content !== null) item.textContent = String(content);
  return item;
}
function add(parent, ...nodes) { for (const node of nodes) parent.appendChild(node); return parent; }
function clear(node) { node.replaceChildren(); }
function time(value) {
  if(window.RakursV7Model?.displayTime)return window.RakursV7Model.displayTime(value);
  if (!value) return "Немає часу вимірювання";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "Некоректна дата" :
    d.toLocaleString("uk-UA", { timeZone: "Europe/Kyiv", year: "numeric", month: "2-digit",
      day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
// Archive cursors name one stored record, so they keep its microsecond.
function exactTime(value){
  if(window.RakursV7Model?.displayTimeExact)return window.RakursV7Model.displayTimeExact(value);
  const base=time(value),fraction=(String(value||"").match(/T\d\d:\d\d:\d\d\.(\d{1,6})/)?.[1]||"").padEnd(6,"0");
  return /\d\d:\d\d:\d\d$/.test(base)&&fraction!=="000000"?base+"."+fraction:base;
}
function number(value) {
  if(window.RakursV7Model?.formatNumber)return window.RakursV7Model.formatNumber(value,4);
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString("uk-UA", {maximumFractionDigits: 4}) : "—";
}
function createEmpty(title, detail) {
  const box = element("div", "empty");
  add(box, element("strong", "", title), element("span", "", detail));
  return box;
}
function section(title, caption) {
  const row = element("div", "section-header product-section-heading");
  const copy=element("div","product-section-copy");
  add(copy,element("h2","",title),element("span","subtle",caption||""));
  row.appendChild(copy);
  main.appendChild(row);
  return row;
}
function message(title, detail, warning) {
  const box = element("div", "banner" + (warning ? " warning" : ""));
  const content = element("div", "");
  add(content, element("strong", "", title), element("p", "", detail));
  add(box, element("div", "banner-icon", warning ? "!" : "◎"), content);
  main.appendChild(box);
}
// A thin top bar while any read has been pending for over 0.7 s, so an empty
// panel reads as "loading" rather than "no data". Fast live refreshes never show it.
let slowReads=0;
function trackSlowRead(pending){
  if(typeof window.setTimeout!=="function"||!document.body?.setAttribute)return;
  let shown=false;
  const timer=window.setTimeout(()=>{shown=true;slowReads++;document.body.setAttribute("data-api-busy","true");},700);
  const done=()=>{window.clearTimeout?.(timer);if(shown&&--slowReads<=0){slowReads=0;document.body.removeAttribute?.("data-api-busy");}};
  pending.then(done,done);
}
const inFlightReads=new Map();
const readControllers=new Map();
function abortObsoleteReads(cycle){
  for(const [key,entry] of readControllers){
    if(entry.cycle!==cycle){
      readControllers.delete(key);
      entry.controller.abort();
    }
  }
}
let metadataReady=false,snapshotSupported=false,bootPair=null,bootStatus=null;
function decodeChartPayload(data){
  if(data?.bucket_format==="common-compact-v1"){
    const baseFields=["start","end","covered_seconds","expected_seconds","state"];
    const channels=["load","battery","grid","pv"],energy=["positive_kwh","negative_kwh","mean_kw"];
    const aligned=["pv1","pv2","soc","soc-other"],branches=["load1","load2","battery1","battery2","grid1","grid2"];
    const gen=data.generator_history==="verified_master_full_interval_v1";
    if(data.scope!=="common_eight_stream_history"||!Array.isArray(data.buckets)||!data.buckets.length)
      throw Error("Некоректний формат спільної історії");
    const buckets=data.buckets.map(row=>{
      if(!Array.isArray(row)||row.length!==27+Number(gen))
        throw Error("Некоректний інтервал спільної історії");
      let i=0;
      const take=keys=>Object.fromEntries(keys.map(k=>[k,row[i++]]));
      const bucket=take(baseFields);
      bucket.channels=Object.fromEntries(channels.map(ch=>[ch,take(energy)]));
      bucket.aligned_values=take(aligned);
      bucket.branch_values=take(branches);
      if(gen)bucket.generator_mean_kw=row[i++];
      return bucket;
    });
    const {bucket_format:_format,...rest}=data;
    return {...rest,buckets};
  }
  if(data?.bucket_format!==undefined)throw Error("Невідомий формат спільної історії");
  if(data?.point_format!=="compact-v1")return data;
  const columns=["observed_at_utc","value_decimal","raw_value","quality","unit"];
  if(data.resolution==="extrema")columns.push("bucket_id");
  if(!Array.isArray(data.columns)||data.columns.length!==columns.length||
     !columns.every((key,i)=>data.columns[i]===key)||!Array.isArray(data.points))
    throw Error("Некоректний формат графіка");
  const points=data.points.map(row=>{
    if(!Array.isArray(row)||row.length!==columns.length)throw Error("Некоректний ряд графіка");
    return Object.fromEntries(columns.map((key,i)=>[key,row[i]]));
  });
  const {point_format:_format,columns:_columns,...rest}=data;
  return {...rest,points};
}
async function api(path, options = {}) {
  const scoped = /^\/(latest|history(?:\/range)?|modbus-fields|energy|bms\/cells)(\?|$)/.test(path);
  const commonHistory = /^\/history\/range\?/.test(path) && /[?&]net=1(?:&|$)/.test(path);
  const localScope=localDeviceRoute(state.route)||(state.route==="overview"&&!window.RakursV7?.enabled?.());
  const suffix = scoped && localScope && !commonHistory && state.selectedDeviceKey && !/[?&]device=/.test(path) ?
    (path.includes("?") ? "&" : "?") +
    "device=" + encodeURIComponent(state.selectedDeviceKey) : "";
  const chartFormat=!commonHistory&&!options.body&&/^\/(?:parallel\/history|history(?:\/range)?)(\?|$)/.test(path)&&/[?&]resolution=auto(?:&|$)/.test(path)&&!/[?&]format=/.test(path)&&!/[?&]around=/.test(path)?"&format=compact-v1":"";
  const url = base + path + suffix + chartFormat;
  // Deduplicate concurrent identical reads only, never cache telemetry or POST.
  const key=options.body?null:state.cycle+"|"+url;
  if(key&&inFlightReads.has(key))return inFlightReads.get(key);
  const controller=typeof AbortController==="function"?new AbortController():null;
  const pending=performRequest(url,options,controller);
  if(typeof trackSlowRead==="function")trackSlowRead(pending);
  if(key){
    inFlightReads.set(key,pending);
    if(controller)readControllers.set(key,{controller,cycle:state.cycle});
  }
  try{return await pending;}finally{
    if(key&&inFlightReads.get(key)===pending){inFlightReads.delete(key);readControllers.delete(key);}
  }
}
async function performRequest(url, options, controller) {
  // The outer controller belongs to the route; each attempt has its own timeout.
  const parent=controller?.signal;
  const read=!options.body;
  for(let attempt=0;;attempt++){
    if(parent?.aborted)throw Error("Запит скасовано.");
    const request=controller?new AbortController():null;
    const cancel=()=>request?.abort();
    parent?.addEventListener("abort",cancel,{once:true});
    let timedOut=false;
    const timer=request&&typeof window.setTimeout==="function"?window.setTimeout(()=>{timedOut=true;request.abort();},15000):null;
    let retryable=false,networkFailure=false;
    try {
      const response = await fetch(url, {cache:"no-store",credentials:"same-origin",signal:request?.signal,
        method:options.body ? "POST" : "GET",
        headers:options.body ? {"Content-Type":"application/json",
          "X-CSRF-Token":state.csrf || ""} : {},
        body:options.body ? JSON.stringify(options.body) : undefined}).catch(error=>{networkFailure=error instanceof TypeError;throw error;});
      if (!response.ok) {
        retryable=[408,500,502,503,504].includes(response.status);
        const error = await response.json().catch(() => ({}));
        throw new Error(error.error || "Помилка API RAKURS (" + response.status + ")");
      }
      const data=decodeChartPayload(await response.json());
      if(parent?.aborted)throw Error("Запит скасовано.");
      return data;
    } catch(error){
      if(parent?.aborted)throw Error("Запит скасовано.");
      // Never retry a POST, invalid payload, permission error or obsolete route.
      if(!read||attempt!==0||!(retryable||timedOut||networkFailure)){
        if(timedOut||error.name==="AbortError")throw Error("Час очікування API вичерпано. Повторіть запит.");
        throw error;
      }
    } finally {
      if(timer!==null)window.clearTimeout(timer);
      parent?.removeEventListener("abort",cancel);
    }
  }
}
function createLogout(auth) {
  const actions = document.querySelector(".top-actions");
  if (!actions || !auth || !auth.authenticated || !auth.csrf) return;
  const form = document.createElement("form");
  form.method = "post";
  form.action = "/logout";
  form.className = "logout-form";
  const csrf = document.createElement("input");
  csrf.type = "hidden";
  csrf.name = "csrf";
  csrf.value = auth.csrf;
  const button = document.createElement("button");
  button.type = "submit";
  button.className = "logout-button";
  button.textContent = "Вийти (" + auth.username + ")";
  button.title = auth.logout_revokes_all_sessions ? "Вихід відкликає всі сесії цього облікового запису" : "Вийти з системи";
  if(auth.session_expires_at_utc){
    const expires=new Date(auth.session_expires_at_utc);
    if(Number.isFinite(expires.getTime()))button.title+=" · Сесія до "+time(auth.session_expires_at_utc);
  }
  form.append(csrf, button);
  actions.appendChild(form);
}
function activeRoute() {
  const name = location.hash.replace(/^#\/?/, "").split("?")[0];
  return views.some(v => v[0] === name) ? name : "overview";
}
function buildNav() {
  clear(navigation);
  const sections = [
    ["МОНІТОРИНГ", ["overview", "parallel", "pv", "battery", "grid", "load", "inverter"]],
    ["АНАЛІТИКА", ["trends", "history", "archive", "events"]],
    ["НАЛАШТУВАННЯ", ["modbus", "registers", "settings", ...(state.role==="admin"?["jsonl-review"]:[]), "system"]]
  ];
  for (const [label, names] of sections) {
    navigation.appendChild(element("div","nav-group-label",label));
    for (const name of names) {
      const view=views.find(item=>item[0]===name);
      const item=element("a",state.route===name?"active":"");
      item.href="#/"+name;
      if(state.route===name)item.setAttribute("aria-current","page");
      item.title=view[1];
      item.setAttribute("aria-label",view[1]);
      const symbol=element("span","symbol",view[2]);symbol.setAttribute("aria-hidden","true");
      add(item,symbol,element("span","",view[1]));
      navigation.appendChild(item);
    }
  }
}
function updateConnection(connected) {
  const mode = document.getElementById("mode-indicator");
  if (mode) {
    if(!connected){mode.textContent="MySQL недоступна";mode.className="mode-indicator mode-pending";mode.title="Не вдалося отримати стан бази даних.";}else{
    const empty = !(state.status?.has_stored_samples ?? state.status?.has_real_samples);
    mode.textContent = empty ? "Очікування показників" : "Архів MySQL";
    mode.className = "mode-indicator " + (empty ? "mode-pending" : "mode-archive");
    mode.title = empty ? "У базі ще немає вимірювань" :
      "Збережені вимірювання · актуальність за часовою міткою";
    }
  }
  const node = document.getElementById("connection");
  node.className = "connection " + (connected ? "ok" : "error");
  node.title = connected ? "Працює база MySQL, а не обов’язково зв’язок із Deye" : "MySQL недоступна";
  node.replaceChildren();
  add(node, element("i", ""), document.createTextNode(connected ? "MySQL доступна" : "MySQL недоступна"));
  const checkedAt = new Date().toISOString();
  document.getElementById("updated").textContent = "З’єднання перевірено: " + (window.RakursV7Model?.uiTime ? window.RakursV7Model.uiTime(checkedAt) : time(checkedAt));
}
function groupItems(groups) {
  if (!state.catalog) return [];
  const items = [];
  for (const group of groups) {
    for (const item of (state.catalog.groups[group] || [])) items.push(item);
  }
  return items;
}
function verifiedKeys() {
  return new Set(state.verified.map(s => s.signal_key));
}
function addStatusMessage() {
    if (!state.status) {
    message("MySQL недоступна",
      "Перевірте окремий read-only обліковий запис і локальний сервіс Rakurs. Значення не підставляються.", true);
  } else if (!(state.status.has_stored_samples ?? state.status.has_real_samples)) {
    message("Очікування показників Deye",
      "Поки немає збережених показників. «—» означає відсутність значення, не нуль.");
  }
}
function reading(values, key) {
  const item = values[key];
  return item && item.value_decimal !== null && item.value_decimal !== undefined && item.value_decimal !== "" ?
    Number(item.value_decimal) : null;
}
function pretty(value, decimals = 1) {
  if(window.RakursV7Model?.pretty)return window.RakursV7Model.pretty(value,decimals);
  if(value === null || !Number.isFinite(value))return "—";
  const formatted=value.toLocaleString("uk-UA", {minimumFractionDigits: 0, maximumFractionDigits: decimals});
  return formatted==="-0"?"0":formatted;
}
function panel(title, description) {
  const p = element("section", "panel");
  if (title) p.appendChild(element("h2", "", title));
  if (description) p.appendChild(element("p", "", description));
  return p;
}
function current(cycle) { return cycle === state.cycle; }

// Future weather is independent of the selected archive frame and Deye picker.
// Start asynchronously; no external request is made directly by the browser.
function renderOverviewWeather(cycle,host){
  const panel=element("section","overview-weather");panel.setAttribute("aria-label","Прогноз погоди для електростанції");
  const link=()=>{const a=element("a","overview-weather-link","Деталі сонячної генерації та точність прогнозу →");a.href="#/pv";return a;};
  const active=()=>current(cycle)&&host.isConnected;
  const M=window.RakursV7Model;
  let revision=0;
  const placeholder=()=>{panel.replaceChildren(element("strong","","Погода та сонячна генерація"),element("small","subtle","Прогноз завантажується при перегляді."),link());};
  const refresh=async()=>{
    if(!active())return;
    const token=++revision;overviewWeatherObserver?.disconnect();overviewWeatherObserver=null;
    if(overviewWeatherExpiry!==null){clearTimeout(overviewWeatherExpiry);overviewWeatherExpiry=null;}
    panel.dataset.state="loading";panel.replaceChildren(element("strong","","Погода та сонячна генерація"),element("small","subtle","Завантаження прогнозу…"));
    try{
      const [weather,pv]=await Promise.allSettled([api("/solar-forecast"),api("/weather/pv-forecast?cached=1")]);if(!active()||token!==revision)return;
      const model=M.uiForecastDays(weather.status==="fulfilled"?weather.value:null,Date.now(),pv.status==="fulfilled"?pv.value:null);
      panel.dataset.state=model.state;
      const heading=element("div","overview-weather-heading"),status=element("small","subtle",
        model.state==="available"?"Модельний прогноз · не вимірювання":model.state==="stale"?"Прогноз застарів або немає майбутніх годин":"Прогноз тимчасово недоступний");
      const retry=element("button","rv7-range","Оновити");retry.type="button";retry.onclick=refresh;
      add(heading,element("strong","","Погода та сонячна генерація"),status,retry);
      const sourceStatus={available:"доступний",stale:"застарів",unavailable:"недоступний"};
      const sourceDetails=element("details","overview-weather-provenance");sourceDetails.appendChild(element("summary","","Джерела та час оновлення"));sourceDetails.open=model.weatherState!=="available"||model.pvState!=="available";
      for(const [label,provider,stamp,sourceState] of [["Погода",model.weatherProvider,model.weatherUpdated,model.weatherState],["Прогноз PV",model.pvProvider,model.pvUpdated,model.pvState]]){
        const row=element("small","subtle",label+": "+(provider||"—")+" · "+(sourceStatus[sourceState]||"недоступний")+(stamp!=null?" · Оновлено: "+M.uiTime(new Date(stamp).toISOString()):""));sourceDetails.appendChild(row);
      }
      const updatedText=[["Погода",model.weatherUpdated],["PV",model.pvUpdated]].map(([name,stamp])=>name+": "+(Number.isFinite(stamp)?M.uiTime(new Date(stamp).toISOString()):"—")).join(" · ");
      panel.replaceChildren(heading,element("p","overview-forecast-updated","Оновлено · "+updatedText),sourceDetails);
      if(model.state==="available"){
        const days=element("div","overview-weather-days");
        const unit=(n,u,d=1)=>n===null?"—":M.uiNumber(n,d)+" "+u;
        for(const [i,d] of model.days.entries()){
          const day=element("article","overview-weather-day");day.dataset.forecastDay=d.date;day.dataset.dayRole=i===0?"today":"tomorrow";
          add(day,element("h3","",(i===0?"Сьогодні":"Завтра")+" · "+d.date.split("-").reverse().join(".")),
            element("p","subtle",(d.remaining<d.expected?"Лише майбутні повні години доби":"Повна календарна доба")+" · "+d.weatherHours+" / "+d.remaining+" год метеоданих"));
          const metrics=element("div","overview-weather-metrics");
          const tile=(label,value,count)=>{const item=element("div","overview-weather-metric"),number=element("strong",""),match=String(value).match(/^(.*) (кВт·год\/м²|°C|м\/с|мм|см|%)$/);if(match){number.append(document.createTextNode(match[1]+" "),element("span","overview-weather-unit",match[2]));}else number.textContent=value;add(item,element("small","",label),number,element("small","subtle",count+" / "+d.remaining+" год"));metrics.appendChild(item);};
          tile("Температура",d.tempMin===null||d.tempMax===null?"—":M.uiNumber(d.tempMin,1)+"…"+M.uiNumber(d.tempMax,1)+" °C",d.coverage.temp);
          tile("Хмарність",unit(d.cloud,"%"),d.coverage.cloud);
          tile("Опади",unit(d.precip,"мм"),d.coverage.precip);
          tile("Вітер, макс.",unit(d.wind,"м/с"),d.coverage.wind);
          tile("Сніг",unit(d.snow,"см"),d.coverage.snow);
          tile("Опромінення площини PV 1",unit(d.gti,"кВт·год/м²",3),d.coverage.gti);
          day.appendChild(metrics);
          const energy=element("div","overview-forecast-energy");
          for(const [key,label,value,count,color] of [["pv1","PV №1",d.pv1,d.pv1Hours,M.SERIES_COLORS.pv1],["pv2","PV №2",d.pv2,d.pv2Hours,M.SERIES_COLORS.pv2],["total","Разом за спільні години",d.total,d.commonHours,M.SERIES_COLORS.load]]){
            const cell=element("div","overview-forecast-value");cell.dataset.forecastSeries=key;cell.style.borderInlineStartColor=color;add(cell,element("small","",label),element("strong","",M.uiMetric(value,"кВт·год")),element("small","subtle",count+" / "+d.remaining+" год"));energy.appendChild(cell);
          }
          day.appendChild(energy);
          const peak=M.uiForecastPeak(model.hours,d.date);
          const peakSummary=element("div","overview-forecast-peak");peakSummary.dataset.peakState=peak?peak.total>0?"positive":"zero":"missing";
          if(peak&&peak.total>0)add(peakSummary,element("span","","Максимум прогнозу за доступні години"),element("strong","",M.uiMetric(peak.total,"кВт")+" · "+M.uiTime(new Date(peak.start).toISOString())));
          else peakSummary.textContent=peak?"У доступних спільних годинах генерація не очікується":"Немає спільних прогнозних годин PV";
          day.appendChild(peakSummary);
          days.appendChild(day);
        }
        panel.appendChild(days);
        const hours=model.hours;
        if(hours.some(h=>h.pv1!==null||h.pv2!==null)){
          const graph=makeProductChart({lines:[["pv1","PV №1",M.SERIES_COLORS.pv1],["pv2","PV №2",M.SERIES_COLORS.pv2],["total","Разом",M.SERIES_COLORS.load]].map(([key,label,color])=>({key:"pv_power",label,color,forecast:true,points:hours.map(h=>({observed_at_utc:new Date(h.start).toISOString(),value_decimal:h[key],unit:"кВт",quality:"forecast"}))})),unit:"кВт",start:hours[0].start,end:hours.at(-1).end,sync:false,zoom:false,overviewPresentation:true,label:"Погодинний прогноз сонячної потужності"});
          if(graph){const plot=element("div","overview-forecast-plot");add(plot,element("h3","","Очікувана сонячна потужність · кВт"),graph);panel.appendChild(plot);}
        }else panel.appendChild(element("p","subtle","Прогноз PV недоступний; метеодані не замінюють прогноз виробітку."));
        panel.appendChild(element("p","overview-weather-source","Погода: "+(model.weatherProvider==="MET Norway"?"MET Norway · CC BY 4.0":model.weatherProvider||"—")+". Прогноз PV: "+(model.pvProvider||"—")+". "+(model.pvPowerScope==="dc_pv_potential"?"Розрахунковий DC-потенціал встановлених панелей, не AC-виробіток. ":"Розрахунковий потенціал, не фактична генерація. ")+"Сума — лише спільні години двох інверторів."));
        const expiry=model.expiry;
        if(Number.isFinite(expiry))overviewWeatherExpiry=setTimeout(()=>{if(active()&&token===revision){panel.dataset.state="stale";status.textContent="Щонайменше одне джерело прогнозу застаріло — оновіть.";panel.querySelector(".overview-weather-days")?.setAttribute("data-stale","true");}},Math.max(0,expiry-Date.now()));
      }else if(model.state==="stale")panel.appendChild(element("p","subtle","Немає актуального прогнозу. Старі показники не підставляються."));
      else panel.appendChild(element("p","subtle","Метеодані або прогноз PV недоступні."));
      // Forecast archive by date: what was forecast in advance beside the measured counters.
      // Past hours: the latest issue made at least the chosen lead before the hour.
      const comparison=element("details","overview-forecast-comparison");
      const summary=element("summary","","Архів прогнозу та фактична генерація");
      const form=element("div","product-analytics-controls"),out=element("div","overview-forecast-comparison-result");
      const date=settingsField(form,"Доба звірки прогнозу (Київ)",localValue(new Date()).slice(0,10),"date");
      const lead=settingsField(form,"Прогноз, виданий щонайменше за",3,"select",[[1,"1 год"],[3,"3 год"],[6,"6 год"],[12,"12 год"],[24,"24 год"]]);
      const run=element("button","rv7-range","Порівняти");run.type="button";form.appendChild(run);
      let compareRevision=0;
      const counterWords={full:"",missing:"немає відліків лічильника (обрив зв’язку або живлення)",partial:"відліки лише за частину години",
        future:"година ще не настала",ongoing:"година триває",unavailable:"архів лічильників недоступний",device_unregistered:"інвертор не зареєстровано",
        invalid:"непридатні відліки",reset:"скидання лічильника",invalid_window:"непридатне вікно лічильника"};
      const hourReason=h=>{
        const reasons=[];
        if(h.forecast_kwh==null)reasons.push(h.state==="completed"?"немає прогнозу, виданого за "+lead.value+"+ год":"немає прогнозу");
        const counter=[...new Set(["1","2"].map(s=>h.actual?.[s]?.status).filter(v=>v&&v!=="full"))];
        for(const c of counter)reasons.push(counterWords[c]||"немає факту");
        return reasons.join("; ");
      };
      const weatherText=h=>{
        const parts=[];
        if(h.met){if(h.met.temperature_c!=null)parts.push(M.uiNumber(h.met.temperature_c,1)+" °C");if(h.met.cloud_pct!=null)parts.push("хмарність "+M.uiNumber(h.met.cloud_pct,0)+" %");if(h.met.precipitation_mm)parts.push(M.uiNumber(h.met.precipitation_mm,1)+" мм");}
        else if(h.pv_weather){if(h.pv_weather.temperature_c!=null)parts.push(M.uiNumber(h.pv_weather.temperature_c,1)+" °C");if(h.pv_weather.ghi_wh_m2!=null)parts.push(M.uiNumber(h.pv_weather.ghi_wh_m2,0)+" Вт·год/м²");}
        if(h.nasa?.temperature_c!=null)parts.push("факт NASA "+M.uiNumber(h.nasa.temperature_c,1)+" °C");
        return parts.join(" · ")||"—";
      };
      const reasonSummary=(row)=>{
        const r=row?.unmatched_reasons||{},words=[];
        if(r.missing)words.push(r.missing+" год без відліків лічильника (обрив зв’язку або живлення)");
        if(r.partial)words.push(r.partial+" год з відліками лише за частину години");
        if(r.invalid_window||r.invalid||r.reset)words.push(((r.invalid_window||0)+(r.invalid||0)+(r.reset||0))+" год з непридатними відліками");
        if(r.device_unregistered)words.push("інвертор не зареєстровано");
        if(row&&row.completed_hours>row.forecast_hours)words.push((row.completed_hours-row.forecast_hours)+" год без прогнозу, виданого за 3+ год");
        return words.join("; ");
      };
      date.onchange=()=>{compareRevision++;run.disabled=false;out.replaceChildren();};
      lead.onchange=date.onchange;
      run.onclick=async()=>{
        const requested=date.value;if(!requested)return;
        const owned=++compareRevision;run.disabled=true;out.textContent="Зіставлення годин…";
        try{
          const [accuracy,archive]=await Promise.allSettled([
            api("/weather/pv-forecast/accuracy?"+new URLSearchParams({date:requested,period:"day",lead_band:"all",days:"1"})),
            api("/weather/forecast-archive?"+new URLSearchParams({date:requested,period:"day",lead:lead.value}))]);
          if(!active()||token!==revision||owned!==compareRevision||!comparison.isConnected)return;
          out.replaceChildren();
          const r=accuracy.status==="fulfilled"?accuracy.value:null;
          if(r?.state==="available"){
            for(const [caption,row] of [["СЕС · спільні години",r.site],...([1,2].map(slot=>["PV №"+slot,r.arrays?.find(a=>a.slot===slot)]))]){
              if(!row||!Number.isInteger(row.matched_hours)||row.matched_hours<=0)continue;
              const cell=element("div","overview-forecast-compare-row");
              add(cell,element("strong","",caption),element("span","","Архів: "+M.uiMetric(row.archive_kwh,"кВт·год")),element("span","","Прогноз: "+M.uiMetric(row.forecast_kwh,"кВт·год")),element("span","","WAPE: "+M.uiMetric(row.wape_pct,"%")),element("small","",row.matched_hours+" зіставлених годин"));out.appendChild(cell);
            }
          }
          const why=[1,2].map(slot=>{const row=r?.arrays?.find(a=>a.slot===slot),text=reasonSummary(row);return text?"PV №"+slot+": "+text:"";}).filter(Boolean);
          if(!out.childElementCount){
            const empty=element("p","overview-forecast-empty","Немає зіставлених завершених годин.");out.appendChild(empty);
          }
          if(why.length){const reasons=element("p","overview-forecast-reasons","Чому години не зіставлено · "+why.join(" · "));out.appendChild(reasons);}
          const a=archive.status==="fulfilled"?archive.value:null;
          if(a&&Array.isArray(a.hours)&&a.hours.length){
            const table=element("table","overview-forecast-archive-table"),head=element("tr","");
            for(const title of ["Година","Прогноз, кВт·год","Факт, кВт·год","Різниця","Погода (прогноз)","Чому без порівняння"])head.appendChild(element("th","",title));
            const thead=element("thead","");thead.appendChild(head);const body=element("tbody","");
            for(const h of a.hours){
              const tr=element("tr","");tr.dataset.hourState=h.state;
              const diff=h.forecast_kwh!=null&&h.actual_kwh!=null?h.forecast_kwh-h.actual_kwh:null;
              add(tr,element("td","",h.label),element("td","",M.uiNumber(h.forecast_kwh,2)),element("td","",M.uiNumber(h.actual_kwh,2)),
                element("td","",diff==null?"—":(diff>0?"+":"")+M.uiNumber(diff,2)),element("td","",weatherText(h)),element("td","subtle",hourReason(h)));
              body.appendChild(tr);
            }
            add(table,thead,body);
            const hasSeries=a.hours.some(h=>h.forecast_kwh!=null||h.actual_kwh!=null);
            const archiveBlock=element("div","overview-forecast-archive");archiveBlock.dataset.archiveState=a.archive?.state||"unavailable";
            archiveBlock.appendChild(element("h3","","Прогноз і факт по годинах · "+requested.split("-").reverse().join(".")));
            if(hasSeries){
              const point=(h,key)=>({observed_at_utc:new Date(h.start+(String(h.start).endsWith("Z")?"":"Z")).toISOString(),value_decimal:h[key],unit:"кВт·год",quality:"good"});
              const graph=makeProductChart({lines:[{key:"pv_energy",label:"Факт",color:M.SERIES_COLORS.pv1,points:a.hours.map(h=>point(h,"actual_kwh"))},
                {key:"pv_energy",label:"Прогноз",color:M.SERIES_COLORS.load,dashed:true,points:a.hours.map(h=>point(h,"forecast_kwh"))}],
                unit:"кВт·год",start:new Date(a.hours[0].start+"Z").getTime(),end:new Date(a.hours.at(-1).end+"Z").getTime(),sync:false,zoom:false,overviewPresentation:true,label:"Прогноз і факт сонячної генерації по годинах"});
              if(graph){const plot=element("div","overview-forecast-plot");plot.appendChild(graph);archiveBlock.appendChild(plot);}
            }
            const s=a.summary||{};
            if(s.matched_hours>0)archiveBlock.appendChild(element("p","overview-forecast-archive-summary","Зіставлено "+s.matched_hours+" год · факт "+M.uiMetric(s.actual_kwh,"кВт·год")+" · прогноз "+M.uiMetric(s.forecast_kwh,"кВт·год")+" · WAPE "+M.uiMetric(s.wape_pct,"%")));
            const scroll=element("div","overview-forecast-archive-scroll");scroll.appendChild(table);archiveBlock.appendChild(scroll);
            const since=a.archive?.first_pv_issue_utc?"Архів прогнозів веде запис з "+M.uiTime(a.archive.first_pv_issue_utc)+". ":a.archive?.state==="not_started"?"Архів прогнозів ще порожній: запис почнеться з наступного оновлення прогнозу. ":"";
            archiveBlock.appendChild(element("p","overview-profile-description",since+"Минулі години показують прогноз, виданий щонайменше за "+lead.value+" год до години; майбутні — останній прогноз. Факт — лічильник PV між межовими відліками (до "+M.uiNumber(a.boundary_tolerance_seconds,0)+" с після години)."));
            out.appendChild(archiveBlock);
          }
          if(r?.state==="available")out.appendChild(element("p","overview-profile-description","Лише однакові зіставлені години. WAPE — відносна сума абсолютних похибок; прогноз не є вимірюванням."));
          if(accuracy.status==="rejected"&&archive.status==="rejected")out.textContent="Зіставлення тимчасово недоступне.";
        }catch(_error){if(active()&&token===revision&&owned===compareRevision)out.textContent="Зіставлення тимчасово недоступне.";}
        finally{if(owned===compareRevision)run.disabled=false;}
      };
      add(comparison,summary,form,out);panel.appendChild(comparison);
      panel.appendChild(link());
    }catch(_error){
      if(!active()||token!==revision)return;
      panel.dataset.state="unavailable";const retry=element("button","rv7-range","Оновити");retry.type="button";retry.onclick=refresh;
      panel.replaceChildren(element("strong","","Прогноз тимчасово недоступний"),retry,link());
    }
  };
  placeholder();host.appendChild(panel);
  if(typeof IntersectionObserver==="function"){
    overviewWeatherObserver?.disconnect();const owned=new IntersectionObserver(entries=>{if(overviewWeatherObserver!==owned||!active())return;if(entries.some(e=>e.isIntersecting))refresh();},{rootMargin:"120px"});
    overviewWeatherObserver=owned;owned.observe(host);
  }else refresh();
}
// Supplementary blocks are presentation preferences only. The physical board
// and both registered inverters remain present regardless of these choices.
function overviewModuleControls(weatherHost,energyHost){
  const key="rakurs.overview.modules.v1",normalize=window.RakursV7Model?.overviewModulePreferences;
  // A stale pre-V73 model must not prevent the core overview from rendering.
  if(typeof normalize!=="function")return null;
  let raw=null;
  try{raw=JSON.parse(localStorage.getItem(key)||"null");}catch(_error){}
  let prefs=normalize(raw);
  const settings=element("details","product-analytics overview-module-settings rv7-eng-row"),anchor=element("div","overview-modules-anchor");anchor.hidden=true;
  settings.appendChild(engineeringRow(element("summary",""),"Блоки погоди та енергії","Порядок і видимість додаткових блоків"));
  const fields=element("div","product-analytics-controls");
  const order=settingsField(fields,"Порядок додаткових блоків",prefs.order,"select",[["weather-first","Погода, енергопрофіль"],["energy-first","Енергопрофіль, погода"]]);
  const weather=settingsField(fields,"Показувати блок погоди",prefs.weather,"checkbox");
  const energy=settingsField(fields,"Показувати енергопрофіль",prefs.energy,"checkbox");
  const reset=element("button","rv7-range","Відновити додаткові блоки");reset.type="button";
  const apply=()=>{
    for(const [host,visible] of [[weatherHost,prefs.weather],[energyHost,prefs.energy]]){
      host.hidden=!visible;host.style.display=visible?"":"none";
    }
    const ordered=prefs.order==="energy-first"?[energyHost,weatherHost]:[weatherHost,energyHost];
    // Reparent only when the order actually changes. Preserve loaded charts.
    if(anchor.previousElementSibling!==ordered[1]||ordered[1].previousElementSibling!==ordered[0]){main.insertBefore(ordered[0],anchor);main.insertBefore(ordered[1],anchor);}
  };
  const save=()=>{try{localStorage.setItem(key,JSON.stringify(prefs));}catch(_error){}};
  for(const control of [order,weather,energy])control.addEventListener("change",()=>{
    prefs=normalize({order:order.value,weather:weather.checked,energy:energy.checked});save();apply();
  });
  reset.onclick=()=>{prefs=normalize(null);order.value=prefs.order;weather.checked=prefs.weather;energy.checked=prefs.energy;save();apply();};
  fields.appendChild(reset);settings.appendChild(fields);main.appendChild(anchor);apply();
  return settings;
}
function readOverviewTopology(){
  return api("/weather/pv-profile").then(p=>p?.topology?.state==="configured"?p.topology:null).catch(()=>null);
}
async function renderOverview(cycle, primedValues = null, preparedDevices = null, preparedTopology = null) {
  addStatusMessage();
  const v7 = Boolean(window.RakursV7 && window.RakursV7.enabled());
  const keys = ["pv_power", "load_power", "grid_power", "battery_soc",
    "battery_power", "inverter_temperature", "pv_energy_today", "load_energy_today"];
  let values = v7 && primedValues === null ? {} : primedValues;
  if (!values) {
    try {
      values = (await api("/latest?keys=" + keys.join(","))).values || {};
    } catch (_error) {
      if (current(cycle)) message("Дані тимчасово недоступні",
        "Останні відомі значення залишаються на сервері.", true);
      return;
    }
  }
  if (!current(cycle)) return;

  const boardHost = element("div",v7?"v7-host":"overview-unavailable-host");
  main.appendChild(boardHost);
  const twinPromise = preparedDevices !== null ? Promise.resolve(preparedDevices) :
    fetchParallelDevices(cycle).catch(() => null);
  const pvTopologyPromise=v7?(preparedTopology||readOverviewTopology()):Promise.resolve(null);
  let pvTopology=null,moduleSettings=null,engineeringNode=null;
  const engineeringHost=element("div","rv7 overview-engineering-host");
  // Counter-energy diagnostics (table, data quality, hour boundaries) live in the collapsed engineering section.
  const energyDiagnostics=element("div","rakurs-energy-body overview-energy-diagnostics");energyDiagnosticsHost=energyDiagnostics;
  const attachModuleSettings=()=>{const zone=engineeringNode?.querySelector(".rv7-engineer");if(zone)zone.append(...[moduleSettings,energyDiagnostics].filter(Boolean));};
  let boardDevices = [], boardDay=null, boardStamp=null, boardFollowLatest=false, followEnergyDay=null, requestedMinute=null;
  const minuteForm=document.getElementById("archive-minute-form"),minuteInput=minuteForm?.querySelector?.("input"),minuteResult=minuteForm?.querySelector?.("output");
  function notifyArchiveDay(day,stamp,available=true,followLatest=false){
    if(minuteInput&&stamp){const actual=localValue(new Date(stamp));if(requestedMinute&&minuteResult){minuteResult.textContent=!available?"За вибраний період немає записів":actual===requestedMinute?"":"Запис: "+actual.replace("T"," ")+" (найближчий попередній)";requestedMinute=null;}if(document.activeElement!==minuteInput)minuteInput.value=actual;}
    if(day===boardDay&&stamp===boardStamp&&followLatest===boardFollowLatest)return;boardDay=day;boardStamp=stamp;boardFollowLatest=followLatest;followEnergyDay?.(day,stamp,followLatest);
  }
  function showBoard(devices,loading) {
    if (!current(cycle)) return;
    if (v7) {
      window.RakursV7.render(boardHost,{
        devices:devices||[],fallbackValues:values,
        selectedDeviceKey:state.selectedDeviceKey,selectedSlotNo:state.selectedSlotNo,
        status:state.status,loading,pvTopology,mountEngineering:node=>{engineeringNode=node;engineeringHost.replaceChildren(node);attachModuleSettings();},
        historyLoader:(device,key,frame)=>api("/parallel/history?device="+
          encodeURIComponent(device)+"&key="+encodeURIComponent(key)+
          "&hours="+encodeURIComponent(frame)+"&anchor=latest&resolution=auto"),
        range:analysisRange,setRange,rangeEditor,openArchivePoint,sharedCursor:productCharts()?.getCursor(),onCursor:sharedCursor,onArchiveDay:notifyArchiveDay,
        rememberRange:(start,end)=>{overviewRange={start,end};productCharts()?.setRange(start,end);},
        frameLoader:at=>api("/parallel/frame?mode=prior"+"&group=overview"+"&at="+encodeURIComponent(at)),
        pairedHistoryLoader:loadPairedHistoryReport,
        batteryProfileLoader:()=>api("/battery/profile"),
        residualBaselineLoader:()=>api("/energy/balance?method=night-baseline-v1"),
        commonHistoryLoader:(start,end,grid)=>api("/history/range?net=1&method=aligned-v1&grid="+(grid==="utc1"?"utc1":"utc5")+"&key=load_power&format=common-compact-v1&start="+
          encodeURIComponent(start)+"&end="+encodeURIComponent(end)),
        historyRangeLoader:(device,key,start,end)=>api("/history/range?device="+encodeURIComponent(device)+
          "&key="+encodeURIComponent(key)+"&start="+encodeURIComponent(start)+"&end="+encodeURIComponent(end)+"&resolution=auto")
      });
      return;
    }
    clear(boardHost);
    boardHost.appendChild(createEmpty("Енергетична схема поки недоступна",
      "Збережені показники доступні нижче. Оновіть сторінку."));
  }
  if (!v7 || preparedDevices === null) showBoard([],true);
  const [resolvedDevices,topology]=await Promise.all([twinPromise,pvTopologyPromise]);pvTopology=topology;
  if(!current(cycle))return;
  boardDevices=resolvedDevices||[];
  showBoard(boardDevices,false);
  if (v7) {
    const weatherHost=element("div","overview-weather-host");
    main.appendChild(weatherHost);
    renderOverviewWeather(cycle,weatherHost);
    const stamp=boardDevices.flatMap(d=>Object.values(d.values||{}).map(r=>Date.parse(r.observed_at_utc))).filter(Number.isFinite);
    const anchor=analysisRange?.end||overviewRange?.end||(stamp.length?Math.max(...stamp):Date.now());
    const host=element("section","product-analytics rakurs-energy-section");
    main.appendChild(host);
    moduleSettings=overviewModuleControls(weatherHost,host);attachModuleSettings();
    const gridReport=element("details","product-analytics overview-grid-report");
    const gridForm=element("div","product-analytics-controls"),gridOut=element("div","overview-grid-result");gridOut.setAttribute("aria-live","polite");
    const gridDate=settingsField(gridForm,"Доба доступності мережі (Київ)",sharedDay(anchor),"date");
    const gridRun=element("button","rv7-range","Перевірити доступність");gridRun.type="button";gridForm.appendChild(gridRun);
    let gridRevision=0;
    gridDate.onchange=()=>{gridRevision++;gridRun.disabled=false;gridOut.replaceChildren();};
    gridRun.onclick=async()=>{
      const owned=++gridRevision,day=gridDate.value;if(!day)return;gridRun.disabled=true;gridOut.textContent="Читання архіву напруги…";
      try{
        const data=await api("/grid/day?"+new URLSearchParams({day,slot:"1",method:"verified-v1"})),r=data?.timeline;
        if(!current(cycle)||owned!==gridRevision||!gridReport.isConnected)return;
        const keys=["normal_window","all_low","partial_low","outside_window","transition","unknown"];
        const valid=v=>v!=null&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v))&&Number(v)>=0;
        if(data?.day!==day||Number(data.slot_no)!==1||r?.method!=="grid_endpoint_timeline_v1"||r.physical_verified!==false||r.continuous_outage_verified!==false||r.max_gap_seconds!==45||!valid(r.expected_seconds)||!keys.every(k=>valid(r.state_seconds?.[k]))||Math.abs(keys.reduce((n,k)=>n+Number(r.state_seconds[k]),0)-Number(r.expected_seconds))>=.001){gridOut.textContent="Немає узгодженої часової оцінки.";return;}
        gridOut.replaceChildren();
        const stats=element("div","overview-grid-stats"),bar=element("div","overview-grid-distribution");
        const labels=[];
        for(const [label,key] of [["Напруга в межах","normal_window"],["Усі фази ≤30 В","all_low"],["Частина фаз ≤30 В","partial_low"],["Поза межами","outside_window"],["Перехід","transition"],["Невідомо","unknown"]]){
          const seconds=Number(r.state_seconds[key]),duration=pretty(seconds/3600,3)+" год";
          const cell=element("div","overview-forecast-compare-row");cell.dataset.gridState=key;cell.dataset.hasDuration=String(seconds>0);
          add(cell,element("small","",label),element("strong","",duration));if(key==="unknown"&&seconds>0)cell.appendChild(element("small","overview-grid-unknown-note","≈"+Math.max(1,Math.round(seconds/60))+" хв · прогалини між кадрами"));stats.appendChild(cell);
          labels.push(label+": "+duration);
          if(seconds>0){const segment=element("span","");segment.dataset.gridState=key;segment.style.flexGrow=String(seconds);segment.title=label+" · "+duration;bar.appendChild(segment);}
        }
        if(bar.childElementCount){
          bar.setAttribute("role","img");bar.setAttribute("aria-label",labels.join("; "));
          add(gridOut,element("div","overview-grid-total","Розподіл оціненого часу · "+pretty(Number(r.expected_seconds)/3600,3)+" год"),bar);
        }
        add(gridOut,stats,element("p","overview-profile-description","Deye №1. Тривалість між сусідніми узгодженими кадрами. Це не підтверджений журнал знеструмлень; пропуски залишаються невідомими."));
        const events=Array.isArray(r.events)?r.events.filter(e=>e.kind==="voltage_loss_candidate"):[];
        const last=events.at(-1);
        if(last&&Number.isFinite(Date.parse(last.start))&&Number.isFinite(Date.parse(last.end)))gridOut.appendChild(element("p","overview-profile-description","Останній показаний кандидат зникнення напруги: "+time(last.start)+" — "+time(last.end)));
        const link=element("a","overview-weather-link","Погодинна карта і переходи →");link.href="#/grid";gridOut.appendChild(link);const eventsLink=element("a","overview-weather-link","Події зв’язку →");eventsLink.href="#/events?day="+encodeURIComponent(day)+"&channels=1";eventsLink.dataset.connectionEvents="1";gridOut.appendChild(eventsLink);
      }catch(_error){if(current(cycle)&&owned===gridRevision)gridOut.textContent="Архів доступності тимчасово недоступний.";}
      finally{if(owned===gridRevision)gridRun.disabled=false;}
    };
    add(gridReport,element("summary","","Доступність мережі за добу"),gridForm,gridOut);main.appendChild(gridReport);main.appendChild(engineeringHost);
    followEnergyDay=renderEnergyProfile(host,cycle,anchor,true);if(boardDay)followEnergyDay?.(boardDay,boardStamp,boardFollowLatest);
    if(minuteInput&&stamp.length){minuteForm.hidden=false;minuteInput.max=localValue(new Date(Math.max(...stamp)));if(!minuteInput.value)minuteInput.value=localValue(new Date(anchor));
      minuteForm.onsubmit=event=>{event.preventDefault();const value=minuteInput.value,at=+parseKyiv(value,true);if(!Number.isFinite(at)||!window.RakursV7.seekMinute(at)){minuteInput.setCustomValidity("Виберіть доступну архівну хвилину");minuteInput.reportValidity();return;}requestedMinute=value;minuteInput.setCustomValidity("");if(minuteResult)minuteResult.textContent="Читання архіву…";};
      minuteInput.oninput=()=>minuteInput.setCustomValidity("");
    }
    return;
  }
}
function loadPairedHistoryReport(start,end){return api("/history/range?net=1&method=paired-v1&key=load_power&start="+encodeURIComponent(start)+"&end="+encodeURIComponent(end));}
// Range-owned promises keep the chart, ledger, and totals on one V2
// dataset. Clear on route change, never retain across data refreshes.
const siteHistoryReads=new Map();let siteHistoryCycle=null;
function readSiteHistory(range,scope,cycle){
  if(siteHistoryCycle!==cycle){siteHistoryReads.clear();siteHistoryCycle=cycle;}
  const key=scope+"|"+range.start+"|"+range.end;
  if(siteHistoryReads.has(key))return siteHistoryReads.get(key);
  const pending=window.RakursV7Model.loadSiteHistory((start,end)=>api("/parallel/site-history?"+new URLSearchParams({start,end})),scope,range.start,range.end,()=>!current(cycle));
  siteHistoryReads.set(key,pending);
  pending.catch(()=>{if(siteHistoryReads.get(key)===pending)siteHistoryReads.delete(key);});
  return pending;
}
// The Graphs route's exact, bounded archive chunks are immutable for this
// render cycle. All consumers validate the same response independently.
// No sharing with live overview refresh or across periods/navigation.
const trendAlignedReads=new Map(),trendArchiveChunks=new Map();let trendAlignedCycle=null;
function readTrendAligned(range,cycle,branch=false){
  if(!current(cycle))return Promise.reject(Error("Cancelled history"));
  if(trendAlignedCycle!==cycle){trendAlignedReads.clear();trendArchiveChunks.clear();trendAlignedCycle=cycle;}
  const key=(branch?"branch|":"system|")+range.start+"|"+range.end;
  if(trendAlignedReads.has(key))return trendAlignedReads.get(key);
  function chunk(start,end){
    if(!current(cycle))return Promise.reject(Error("Cancelled history"));
    const k=start+"|"+end;
    if(trendArchiveChunks.has(k))return trendArchiveChunks.get(k);
    const pending=api("/history/range?net=1&method=aligned-v1&grid=utc5&key=load_power&format=common-compact-v1&start="+encodeURIComponent(start)+"&end="+encodeURIComponent(end));
    trendArchiveChunks.set(k,pending);
    pending.catch(()=>{if(trendArchiveChunks.get(k)===pending)trendArchiveChunks.delete(k);});
    return pending;
  }
  const model=window.RakursV7Model;
  const pending=(branch?model.loadBranchHistory:model.loadAlignedHistory)(chunk,range.start,range.end,()=>!current(cycle),undefined,2);
  trendAlignedReads.set(key,pending);
  pending.catch(()=>{if(trendAlignedReads.get(key)===pending){trendAlignedReads.delete(key);trendArchiveChunks.clear();}});
  return pending;
}
async function readSystemHistory(range,cancelled=()=>false){
  const model=window.RakursV7Model;
  if(!model?.loadCommonHistory||!model?.commonHistoryRows)throw Error("Common history unavailable");
  return model.loadAlignedHistory((start,end)=>api("/history/range?net=1&method=aligned-v1&grid=utc5&key=load_power&format=common-compact-v1&start="+encodeURIComponent(start)+"&end="+encodeURIComponent(end)),range.start,range.end,cancelled,undefined,2);
}
async function renderTrendDeck(cycle, initialHours = 24, compact = false,sharedKey=null,compactEnd=Date.now()) {
  const siteScope=!compact&&["native_branch_sum","master_external_ct"].includes(state.trendHistoryScope)?state.trendHistoryScope:null;
  const root = element("section", compact ? "trend-section" : "trend-section full-trends");
  const heading = element("div", "trend-section-head");
  const title = element("div", "");
  add(title, element("h2", "", compact ? "Динаміка показників" : "Графіки енергосистеми"),
    element("p", "", "Час за Києвом · SOC — Deye №1"));
  heading.appendChild(title);
  const ranges = element("div", "range-control");
  ranges.setAttribute("role", "group");
  ranges.setAttribute("aria-label", "Період графіків");
  const frames = siteScope?[[24,"24 год"]]:[[24, "24 год"], [72, "3 доби"], [168, "7 діб"]];
  let hours = !compact && analysisRange?(analysisRange.end-analysisRange.start)/3600000:initialHours;
  const buttons = frames.map(([value, label]) => {
    const btn = element("button", value === hours ? "active" : "", label);
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(value === hours));
    btn.addEventListener("click", () => selectHours(value));
    ranges.appendChild(btn);
    return btn;
  });

  heading.appendChild(ranges);
  root.appendChild(heading);
  const tooltip=element("div","period-tooltip");
  if(!compact)root.appendChild(tooltip);
  const grid = element("div", "trend-grid");
  root.appendChild(grid);
  const compactEmpty = element("div", "trend-empty-summary");
  compactEmpty.hidden = true;
  compactEmpty.setAttribute("aria-live","polite");
  root.appendChild(compactEmpty);
  const series = [
    ["pv_power", "Сонячна генерація", "кВт", "solar"],
    ["load_power", "Навантаження", "кВт", "load"],
    ["battery_soc", "Заряд акумулятора", "%", "battery"],
    ["grid_power", "Обмін із мережею", "кВт", "network"]
  ];
  if(!compact)series.push(["battery_power","Потужність АКБ","кВт","battery"]);
  if(!compact)series.push(["generator_power","Генератор · MASTER","кВт","generator"]);
  const cards=[];
  const bodies = series.map(([key, label, unit, tone]) => {
    const chartCard = element("article", "trend-card trend-" + tone);
    const cap = element("div", "trend-card-caption");
    add(cap, element("h3", "", label), element("span", "", unit));
    chartCard.appendChild(cap);
    const container = element("div", "trend-content");
    chartCard.appendChild(container);
    grid.appendChild(chartCard);
    cards.push({key,tone,chartCard});
    return container;
  });
  let exportSite=null,showCards=()=>{},genSupported=!!siteScope;
  if(!compact){
    const source=element("select","trend-history-source");source.setAttribute("aria-label","Джерело історії потужності");
    for(const [value,label] of [["legacy","Архів V1 · до 31 доби"],["native_branch_sum","V2 · сума гілок мережі · до 25 год"],["master_external_ct","V2 · CT MASTER (не підтверджено) · до 25 год"]]){const o=element("option","",label);o.value=value;source.appendChild(o);}
    source.value=siteScope||"legacy";source.addEventListener("change",()=>{state.trendHistoryScope=source.value;if(source.value!=="legacy"&&analysisRange&&analysisRange.end-analysisRange.start>25*3600000){const end=analysisRange.end;setRange(end-24*3600000,end);}render();});heading.appendChild(source);
    if(siteScope){exportSite=element("button","rv7-range","CSV потужностей V2");exportSite.type="button";exportSite.title="Точний набір відображеного графіка, без повторного зчитування MySQL";exportSite.disabled=true;heading.appendChild(exportSite);}
    const picker=element("select","trend-series-filter");
    picker.setAttribute("aria-label","Вибір графіків енергосистеми");
    const choices=[["all","Усі графіки"],["solar","Генерація PV"],["load","Навантаження"],["battery","Акумулятор · SOC і потужність"],["network","Електромережа"]];
    for(const [value,label] of choices){const o=element("option","",label);o.value=value;picker.appendChild(o);}
    {const o=element("option","","Генератор · MASTER");o.value="generator";picker.appendChild(o);choices.push(["generator","Генератор · MASTER"]);}
    picker.value=choices.some(x=>x[0]===state.trendSeriesFilter)?state.trendSeriesFilter:"all";
    showCards=()=>{
      state.trendSeriesFilter=picker.value;
      let count=0;
      for(const card of cards){card.chartCard.hidden=(picker.value!=="all"&&card.tone!==picker.value)||(card.tone==="generator"&&!genSupported&&picker.value==="all");if(!card.chartCard.hidden)count++;}
      grid.dataset.visibleCount=String(count);
    };
    picker.addEventListener("change",showCards);heading.appendChild(picker);showCards();
  }
  main.appendChild(root);
  let requestIndex = 0;
  function selectHours(value) {
    hours = value;
    if(!compact && analysisRange){const end=analysisRange.end;setRange(end-hours*3600000,end);render();return;}
    buttons.forEach((button, i) => {
      button.className = frames[i][0] === hours ? "active" : "";
      button.setAttribute("aria-pressed", String(frames[i][0] === hours));
    });
    refresh();
  }
  async function refresh() {
    const index = ++requestIndex;
    bodies.forEach(body => body.replaceChildren(element("p", "subtle", "Завантаження графіка…")));
    const range=compact?{start:compactEnd-hours*3600000,end:compactEnd}:analysisRange?{...analysisRange}:null;

    let paired=null,pairedFailed=false;
    if(exportSite){exportSite.disabled=true;exportSite.onclick=null;}
    if(siteScope&&(!range||range.end-range.start>25*3600000)){
      grid.hidden=true;compactEmpty.hidden=false;compactEmpty.replaceChildren(element("strong","","V2: проміжок до 25 годин"),element("p","","Оберіть 24 години або явно перемкніться на архів V1. Методики не змішуються."));return;
    }
    const pairedMode=!siteScope&&!!range&&range.end-range.start<=600000;
    if(pairedMode){try{paired=await window.RakursV7Model.loadPairedHistory(loadPairedHistoryReport,range.start,range.end,()=>!current(cycle)||index!==requestIndex);}catch(_error){pairedFailed=true;}}
    if(!current(cycle)||index!==requestIndex)return;
    const usePaired=pairedMode;
    const commonRequest=range&&!usePaired?(compact?readSystemHistory(range,()=>!current(cycle)||index!==requestIndex):readTrendAligned(range,cycle)):null;
    const siteRequest=siteScope?readSiteHistory(range,siteScope,cycle):null;
    const socRequest=siteScope?commonRequest.then(r=>window.RakursV7Model.commonHistoryRows(r,"battery_soc").points).catch(()=>[]):null;
    const description=title.querySelector("p");
    if(!compact&&description)description.textContent=siteScope?"Час за Києвом · "+(siteScope==="native_branch_sum"?"Мережа — сума гілок":"Мережа — CT MASTER")+" · SOC — Deye №1":"Час за Києвом · SOC — Deye №1";
    const results=await Promise.allSettled(series.map(async([key])=>{
      if(siteScope)return window.RakursV7Model.siteHistoryRows(await siteRequest,key,key==="battery_soc"?await socRequest:null);
      if(usePaired){if(pairedFailed)throw Error("Paired history unavailable");return window.RakursV7Model.pairedHistoryRows(paired,key);}
      if(range)return window.RakursV7Model.commonHistoryRows(await commonRequest,key);
      throw Error("Common range unavailable");
    }));
    if (!current(cycle) || index !== requestIndex) return;
    if(!compact){const gen=results[series.findIndex(s=>s[0]==="generator_power")];genSupported=!!siteScope||gen?.status==="fulfilled";showCards();}
    if(exportSite&&siteRequest){try{const v=await siteRequest, csv=window.RakursV7Model.siteHistoryCsv(v);const cached=v.chunks?.reduce((n,c)=>n+(c.materialized_buckets||0),0)||0;if(current(cycle)&&index===requestIndex){exportSite.disabled=false;exportSite.onclick=()=>{const url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));const a=element("a","");a.href=url;a.download="rakurs-site-"+siteScope+".csv";document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);};}}catch(_){}}
    const relevant=results.filter((_,i)=>series[i][0]!=="generator_power"||genSupported);
    const allEmpty = relevant.every(result => result.status === "fulfilled" &&
      !(result.value.points || []).some(point => point.value_decimal !== null &&
        point.value_decimal !== undefined && point.value_decimal !== "" && Number.isFinite(Number(point.value_decimal))));
    const allFailed = relevant.every(result => result.status === "rejected");
    if (allEmpty || allFailed) {
      grid.hidden = true;
      compactEmpty.hidden = false;
      clear(compactEmpty);
      add(compactEmpty,
        element("div","trend-empty-symbol",allFailed ? "!" : "◷"),
        element("strong","",allFailed ? "Графіки зараз недоступні" : "За обраний період вимірювань немає"),
        element("p","",allFailed ?
          (siteScope?"V2: "+String(results.find(r=>r.status==="rejected")?.reason?.message||"Запит недоступний")+". Дані архіву не змінено.":"Дані архіву не змінено. Можна повторити запит.") :
          "Це не означає, що архів порожній. Виберіть довший період або відкрийте історію."));
      const actions = element("div","trend-empty-actions");
      if (allFailed) {
        const retry = element("button","trend-empty-button","Повторити");
        retry.type="button";retry.addEventListener("click",siteScope?()=>render():refresh);actions.appendChild(retry);
      } else if (!siteScope&&hours < 168) {
        const target = hours === 24 ? 72 : 168;
        const next = element("button","trend-empty-button",
          target === 72 ? "Показати 3 доби" : "Показати 7 діб");
        next.type="button";next.addEventListener("click",()=>selectHours(target));
        actions.appendChild(next);
      }
      const link=element("a","trend-history-link","Відкрити історію");
      link.href="#/history";actions.appendChild(link);
      compactEmpty.appendChild(actions);
      return;
    }
    grid.hidden=false;
    compactEmpty.hidden=true;
    clear(compactEmpty);
    results.forEach((result, i) => {
      const body = bodies[i];
      clear(body);
      if (result.status !== "fulfilled") {
        body.appendChild(createEmpty("Дані недоступні", "Не вдалося прочитати історію MySQL."));
        return;
      }
      const points = result.value.points || [];
      const numeric = points.filter(p => p.value_decimal != null && p.value_decimal !== "" && Number.isFinite(Number(p.value_decimal)));
      if (!numeric.length) {
        body.appendChild(createEmpty("Немає вимірювань", "За вибраний період записів немає."));
        return;
      }
      const common=result.value.resolution==="common_bucket_mean",paired=result.value.resolution==="physical_batch_v1";
      const lastNumeric=numeric.at(-1),currentValue=lastNumeric.value_decimal;
      const latest=element("strong","trend-latest",pretty(Number(currentValue))+" "+series[i][2]);latest.title="Останнє доступне значення за вибраний період, не поточна телеметрія";body.appendChild(latest);
      if(!compact)body.appendChild(element("small","subtle","Останнє доступне: "+time(lastNumeric.observed_at_utc)+(Date.parse(points.at(-1)?.observed_at_utc)-Date.parse(lastNumeric.observed_at_utc)>600000?" · далі є пропуски":"")));
      const values=numeric.map(p=>Number(p.value_decimal));
      body.appendChild(element("p","subtle","Мін./макс. · "+pretty(Math.min(...values))+" / "+pretty(Math.max(...values))+" "+series[i][2]));
      const key=series[i][0];
      const domain=!compact?{...range,key,...(common?{label:series[i][1],maxGap:300000}:paired?{label:series[i][1],maxGap:25000}:{}),onSelect:(stamp,exact)=>{
        const group=grid.querySelectorAll(".product-timeseries");
        for(const graph of group)graph.showStamp?.(stamp,key,exact);
        const exactStamp=window.RakursV7Model.historyStamp(exact||new Date(stamp).toISOString());
        const cursorText=exactTime(exactStamp||new Date(stamp).toISOString());
        tooltip.replaceChildren(element("strong","",cursorText));
        for(const [j,peer] of bodies.entries()){
          const readout=peer.querySelector(".period-reading");
          const response=results[j].status==="fulfilled"?results[j].value:null;
          const cursorStamp=window.RakursV7Model.historyStamp(exact||new Date(stamp).toISOString());
          const value=response?.points.find(p=>response.resolution==="common_bucket_mean"?
            (cursorStamp!==null&&p.interval_start_utc<=cursorStamp&&cursorStamp<p.interval_end_utc):
            exact&&productCharts()?productCharts().canonical(p.observed_at_utc)===productCharts().canonical(exact):Date.parse(p.observed_at_utc)===stamp);

          const entry=element(series[j][0]===key?"strong":"span","",series[j][1]+" · "+(value?.value_decimal!=null?pretty(Number(value.value_decimal))+" "+series[j][2]:"—"));
          tooltip.appendChild(entry);
          if(readout)readout.textContent=cursorText+" · "+(value?.value_decimal!=null?pretty(Number(value.value_decimal))+" "+series[j][2]:"—");
        }
      }}:{...range,key,maxGap:300000,label:series[i][1],onSelect:(stamp,exact)=>{for(const graph of grid.querySelectorAll(".product-timeseries"))graph.showStamp?.(stamp,key,exact);}};
      const graph=interactiveChart(points,series[i][2],domain);
      body.appendChild(graph);
      if(!compact){
        const readout=element("strong","period-reading");
        const action=element("button","settings-save","Відкрити в архіві");
        if(siteScope&&key!=="battery_soc"){action.title="Відкрити той самий метод V2 та часовий інтервал, а не первинний запис";action.onclick=()=>{const p=new URLSearchParams({mode:"system",scope:siteScope,a:new Date(range.start).toISOString(),b:new Date(range.end).toISOString(),t:graph.querySelector(".product-timeseries")?.dataset.stamp||numeric.at(-1).observed_at_utc});location.hash="#/archive?"+p;};}
        else if(common||paired){action.disabled=true;action.title=paired?"Координата парного пакета не є часом кожного окремого вимірювання.":"Середнє за інтервал не є записом окремого інвертора.";}else action.onclick=()=>openArchivePoint(key,graph.querySelector(".product-timeseries")?.dataset.stamp||numeric.at(-1).observed_at_utc,sharedKey);
        add(body,readout,action);
      }
      body.appendChild(element("p", "subtle", (numeric.length<points.length?"Доступно "+numeric.length+" із ":"") + points.length +
        " точок · " + time(points[0].observed_at_utc) +
        " — " + time(points[points.length - 1].observed_at_utc)));
    });
  }
  await refresh();
}
function renderEnergyProfile(host,cycle,anchor,lazy=false){
  const A=productCharts();if(!A)return;
  const head=element("div","product-analytics-head"),tools=element("div","product-analytics-controls");
  const body=element("div","rakurs-energy-body");
  const periodSelect=settingsField(tools,"Період профілю енергії","day","select",[["day","Доба"],["month","Місяць"],["year","Рік"]]);
  const date=settingsField(tools,"Дата за Києвом",sharedDay(anchor),"date");
  const compare=settingsField(tools,"Порівняти попередній період",false,"checkbox");
  const showTable=element("details",state.route==="overview"?"rakurs-energy-table rv7-eng-row":"rakurs-energy-table");
  const summary=element("summary","","Таблиця лічильників");if(state.route==="overview")engineeringRow(summary,"Таблиця лічильників","Показники, прирости й спільний приріст по Deye №1 і Deye №2","CSV");
  showTable.appendChild(summary);
  add(head,element("h2","",state.route==="overview"?"Енергія за вибраний період":"Профіль енергії"),tools);add(host,head,body);
  const overviewBalance=state.route==="overview"?element("section","rakurs-energy-shares overview-site-balance"):null;
  if(overviewBalance)host.insertBefore(overviewBalance,body);
  const diagnosticsHost=overviewBalance?energyDiagnosticsHost:null;
  const countersGroup=diagnosticsHost?element("div","overview-counters-diagnostics"):null;
  if(countersGroup)diagnosticsHost.appendChild(countersGroup);
  let counterSummaryRow=null;
  if(overviewBalance){
    // One section, two methods: power balance (with generator) or accumulated counters (without).
    const methodKey="rakurs.overview.energy-method",buttons=[];
    const methodSwitch=element("div","rv7-balance-switch overview-energy-switch");
    methodSwitch.setAttribute("role","group");methodSwitch.setAttribute("aria-label","Метод розрахунку енергії");
    const choose=key=>{
      overviewBalance.hidden=key!=="power";body.hidden=key!=="counters";
      for(const b of buttons)b.setAttribute("aria-pressed",String(b.dataset.energyMethod===key));
      try{localStorage.setItem(methodKey,key);}catch(_error){}
    };
    for(const [key,label] of [["power","За потужністю"],["counters","За лічильниками"]]){
      const button=element("button","rv7-range",label);button.type="button";button.dataset.energyMethod=key;
      button.onclick=()=>choose(key);buttons.push(button);methodSwitch.appendChild(button);
    }
    host.insertBefore(methodSwitch,overviewBalance);
    let initial="power";try{if(localStorage.getItem(methodKey)==="counters")initial="counters";}catch(_error){}
    choose(initial);
  }
  let refreshBoundaryDiagnostic=()=>{};
  if(overviewBalance){
    const diagnostic=element("details","overview-hour-boundaries rv7-eng-row");
    diagnostic.appendChild(engineeringRow(element("summary",""),"Погодинна фіксація лічильників","Покази двох інверторів на межах годин: прийняті й відхилені години","Перевірити записи"));
    const detail=element("div","rakurs-energy-body"),read=element("button","rv7-range","Перевірити записи");
    read.type="button";
    diagnostic.append(read,detail);
    if(diagnosticsHost)diagnosticsHost.appendChild(diagnostic);else host.insertBefore(diagnostic,body);
    if(diagnosticsHost){
      const methodRow=element("details","overview-method-row rv7-eng-row");
      methodRow.appendChild(engineeringRow(element("summary",""),"Методика розрахунку","Інтегрування потужності, інтерполяція до 120 с, правила покриття"));
      add(methodRow,element("p","subtle","Енергобаланс за потужністю: інтегрування потужності зі спільним покриттям, включно з генератором. Допустима лінійна інтерполяція між вимірами до 120 с. 100% розрахункового покриття не означає безперервності первинного архіву. Мережа — сума нативних гілок. Майбутній час не входить до знаменника; нові виміри після межі готового архіву не враховані. Не підсумовувати з окремим профілем лічильників. Фізичну межу і знак CT ще не підтверджено; нев’язка не є виміряними втратами."),element("p","subtle","Профіль за накопичувальними лічильниками обох Deye, без генератора. Нев’язка не є прямим виміром втрат. Показник обчислено лише для спільних повних інтервалів. Межі можуть бути оцінені; неповні періоди не масштабуються. Профіль не визначає джерело заряджання АКБ."));
      diagnosticsHost.appendChild(methodRow);
    }
    let readRevision=0,diagnosticSelection="";
    const reset=()=>{diagnosticSelection=periodSelect.value+":"+date.value;readRevision++;read.disabled=periodSelect.value!=="day";detail.replaceChildren(element("p","subtle",read.disabled?"Виберіть добу.":"Покази двох інверторів окремо. Системні підсумки ще не переключено."));};
    const num=v=>v==null?"—":window.RakursV7Model.uiMetric(Number(v),"кВт·год");
    const labels={pv_energy_total:"Сонце",load_energy_total:"Споживання",grid_import_total:"Імпорт",grid_export_total:"Експорт",battery_charge_total:"Заряд АКБ",battery_discharge_total:"Розряд АКБ",generator_energy_total:"Генератор"};
    read.onclick=async()=>{
      const token=++readRevision,value=date.value;
      if(periodSelect.value!=="day"||!/^\d{4}-\d{2}-\d{2}$/.test(value))return;
      read.disabled=true;
      detail.replaceChildren(element("p","subtle","Перевірка погодинних пакетів…"));
      try{
        const r=await api("/energy/hour-boundaries?"+new URLSearchParams({period:"day",date:value}));
        if(token!==readRevision||!current(cycle)||!diagnostic.isConnected||date.value!==value||periodSelect.value!=="day")return;
        if(r?.method!=="hour_boundary_counter_ledger_v1"||r.date!==value||r.state==="unavailable"){
          detail.replaceChildren(element("p","subtle","Погодинний архів недоступний."));return;
        }
        const accepted=r.accepted_boundaries||[],rejected=r.rejected_boundaries||[],streams=r.streams||[];
        detail.replaceChildren(element("p","subtle",value.split("-").reverse().join(".")+" · Прийняті межі годин: "+accepted.length+" · відхилені: "+rejected.length));
        if(!accepted.length){detail.appendChild(element("p","subtle","Підтверджених погодинних пакетів за цю добу немає."));return;}
        const last=accepted.at(-1);
        for(const d of last.devices||[])detail.appendChild(element("p","subtle","Deye №"+d.device_id+" · "+window.RakursV7Model.uiTime(d.read_at)));
        if(accepted.length===1)detail.appendChild(element("p","subtle","Для приросту потрібні дві прийняті межі."));
        const common=r.common_balance?.method==="common_hour_boundary_counter_v1"?r.common_balance.summary:null;
        const balance=common?.supported_balance;
        if(common){
          const commonBox=element("div","overview-hour-common");
          commonBox.appendChild(element("h4","","Спільний підсумок за лічильниками"));
          commonBox.appendChild(element("p","subtle","Придатні години: "+common.supported_hours+" / "+common.elapsed_hours+" · умовні: "+common.conditional_hours+" · заблоковані: "+common.blocked_hours+" · відсутні: "+common.missing_elapsed_hours+" · нерозподілені: "+common.unallocated_hours));
          commonBox.appendChild(element("p","subtle","Надходження: "+num(balance?.incoming_kwh)+" · використання: "+num(balance?.outgoing_kwh)+" · небаланс: "+num(balance?.residual_kwh)+(balance?.residual_pct==null?"":" ("+pretty(Number(balance.residual_pct),2)+"%)")));
          if(common.conditional_hours)commonBox.appendChild(element("p","subtle","Умовні прирости не включено до підсумку: "+num(common.conditional_balance?.incoming_kwh)+" / "+num(common.conditional_balance?.outgoing_kwh)+" (надходження / використання)."));
          commonBox.appendChild(element("p","subtle","Сума гілок двох інверторів за однаковими інтервалами. Фізичний облік спільних потоків ще не підтверджено; зворотну енергію генератора лічильник не вимірює."));
          detail.appendChild(commonBox);
        }
        const table=element("table","data-table"),thead=element("thead",""),hr=element("tr","");
        for(const h of ["Лічильник","Deye №1 · показ","Deye №2 · показ","Deye №1 · приріст","Deye №2 · приріст",...(common?["Спільний приріст"]:[])])hr.appendChild(element("th","",h));
        thead.appendChild(hr);table.appendChild(thead);
        const tbody=element("tbody","");
        for(const [key,label] of Object.entries(labels)){
          const row=element("tr","");row.appendChild(element("th","",label));
          for(const slot of [1,2])row.appendChild(element("td","",num(last.devices?.find(d=>d.device_id===slot)?.counters_kwh?.[key])));
          for(const slot of [1,2]){
            const s=streams.find(x=>x.slot===slot&&x.signal_key===key)?.summary;
            const cell=element("td","",num(s?.continuity_supported_delta_kwh));
            if(s){cell.title="Приріст із підтвердженою спостереженнями безперервністю: "+num(s.continuity_supported_delta_kwh)+" · годин: "+s.continuity_supported_hours+"; умовний приріст: "+num(s.observed_delta_kwh)+" · нерозподілених годин: "+s.unallocated_hours;}
            row.appendChild(cell);
          }
          if(common)row.appendChild(element("td","",num(balance?.channels?.[key])));
          tbody.appendChild(row);
        }
        table.appendChild(tbody);
        const wrap=element("div","balance-scroll");wrap.appendChild(table);detail.appendChild(wrap);
        detail.appendChild(element("p","subtle","Покази — остання прийнята межа. Прирости — лише інтервали з підтвердженою спостереженнями безперервністю. Нерозподілені проміжки не підміняються нулями. Спільний приріст включає лише інтервали, придатні одночасно для всіх 14 лічильників."));
      }catch(_error){
        if(token===readRevision&&diagnostic.isConnected)detail.replaceChildren(element("p","subtle","Не вдалося перевірити погодинний архів."));
      }finally{if(token===readRevision&&diagnostic.isConnected)read.disabled=periodSelect.value!=="day";}
    };
    periodSelect.addEventListener("change",reset);date.addEventListener("change",reset);
    refreshBoundaryDiagnostic=()=>{if(diagnosticSelection!==periodSelect.value+":"+date.value)reset();};
    reset();
  }

  let revision=0,started=false,selected=null,focusStamp=null,followLatest=false,focusGraph=null,lazyObserver=null,operatorInterval=null;
  let lastHourRead=null,lastHourReadAt=0,hourRetry=false,lastClosedMissing=false,refreshing=false;
  function stopLazy(){
    const owned=lazyObserver;
    if(!owned)return;
    lazyObserver=null;
    owned.takeRecords?.();owned.disconnect();
    if(energyProfileObserver===owned)energyProfileObserver=null;
  }
  const intervalAt=buckets=>{const t=Date.parse(focusStamp);return Number.isFinite(t)?buckets.findIndex(b=>Date.parse(b.start)<=t&&t<Date.parse(b.end)):-1;};
  const fmt=v=>state.route==="overview"?window.RakursV7Model.uiMetric(v,"кВт·год"):v==null?"—":pretty(Number(v),2)+" кВт·год";
  const isOverview=state.route==="overview";
  function energyMetric(value,cls=""){
    const strong=element("strong",cls),match=String(value).match(/^(.*?)( кВт·год)(.*)$/);
    if(!match){strong.textContent=String(value);return strong;}
    strong.append(document.createTextNode(match[1]),element("span","overview-metric-unit",match[2]));
    if(match[3])strong.appendChild(element("span","overview-metric-unit",match[3]));
    return strong;
  }
  const intervalLabel=(b,mode)=>{
    const M=window.RakursV7Model;
    if(mode==="year")return new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",month:"long",year:"numeric"}).format(new Date(b.start));
    if(mode==="month")return M.uiTime(b.start).split(" · ")[0];
    const clock=t=>M.uiTime(t).split(" · ")[1]?.slice(0,5)||"—";
    return clock(b.start)+"–"+clock(b.end);
  };
  const statuses={full:"Повне покриття",partial:"Частково",missing:"Немає показів",reset:"Зменшення лічильника",invalid:"Некоректні дані",future:"Майбутній інтервал"};
  function priorDate(value,mode){
    const d=new Date(value+"T12:00:00Z");
    if(mode==="year"){d.setUTCMonth(0,1);d.setUTCFullYear(d.getUTCFullYear()-1);}else if(mode==="month"){d.setUTCDate(1);d.setUTCMonth(d.getUTCMonth()-1);}else d.setUTCDate(d.getUTCDate()-1);
    return d.toISOString().slice(0,10);
  }
  function paired(current,previous,mode){
    const byKey=new Map(previous.map(b=>[mode!=="day"?b.label:b.local_key,b]));
    return current.flatMap(b=>{
      const p=byKey.get(mode!=="day"?b.label:b.local_key);
      if(!p||Date.parse(b.end)-Date.parse(b.start)!==Date.parse(p.end)-Date.parse(p.start))return [];
      if(b.counter_scope==="branch_gross_sum"||p.counter_scope==="branch_gross_sum")return b.common?.matched_hours===b.expected_hours&&p.common?.matched_hours===p.expected_hours&&b.expected_hours===p.expected_hours&&b.expected_hours>0&&A.energySummary([b]).covered&&A.energySummary([p]).covered?[[b,p]]:[];
      return A.energySummary([b]).covered&&A.energySummary([p]).covered?[[b,p]]:[];
    });
  }
  function proportions(buckets){
    const s=A.energySummary(buckets),panel=element("section","rakurs-energy-shares");
    panel.appendChild(element("h3","",state.route==="overview"?"Контроль за лічильниками":"Надходження та використання енергії"));
    panel.appendChild(element("p","subtle",s.covered?"Спільне повне покриття: "+(s.hours??s.covered)+" год · календарний період "+(s.expectedHours??s.total)+" год":"Для відсоткового розподілу недостатньо синхронних повних показів."));
    if(!s.covered){panel.classList.add("rakurs-energy-no-coverage");if(state.route==="overview")window.dispatchEvent(new CustomEvent("rakurs:balance-method",{detail:{key:"counters",pct:null}}));return panel;}
    for(const [title,sign] of [["Надходження",1],["Використання",-1]]){
      const metrics=A.energyMetrics.filter(m=>m[3]===sign);
      const total=s.covered?metrics.reduce((v,[k])=>v+s.totals[k],0):null;
      const header=element("div","rakurs-energy-share-head");add(header,element("span","",title),element("strong","",fmt(total)));panel.appendChild(header);
      const bar=element("div","rakurs-energy-share-bar"),legend=element("div","rakurs-energy-share-legend");
      for(const [k,n] of metrics){
        const v=s.totals[k],pct=total>0?100*v/total:null;
        if(pct>0){const segment=element("span","");segment.style.flexGrow=String(v);segment.dataset.energyKey=k;segment.title=n+" · "+fmt(v);bar.appendChild(segment);}
        const item=element("div","");const mark=element("i","");mark.dataset.energyKey=k;
        add(item,mark,element("span","",n),element("strong","",(pct===null?"—":pretty(pct,1)+"%")+" · "+fmt(v)));legend.appendChild(item);
      }
      add(panel,bar,legend);
    }
    const incoming=A.energyMetrics.filter(m=>m[3]===1),outgoing=A.energyMetrics.filter(m=>m[3]===-1);
    const residual=s.covered?incoming.reduce((v,[k])=>v+s.totals[k],0)-outgoing.reduce((v,[k])=>v+s.totals[k],0):null;
    if(state.route==="overview"){const inc=incoming.reduce((v,[k])=>v+s.totals[k],0);window.dispatchEvent(new CustomEvent("rakurs:balance-method",{detail:{key:"counters",pct:residual!=null&&inc>0?100*residual/inc:null}}));}
    const balance=element("div","rakurs-energy-share-head");add(balance,element("span","","Нев’язка енергобалансу"),element("strong","",fmt(residual)+(residual!=null&&incoming.reduce((v,[k])=>v+s.totals[k],0)>0?" · "+pretty(100*residual/incoming.reduce((v,[k])=>v+s.totals[k],0),2)+"%":"")));panel.appendChild(balance);
    const method=element("details","overview-energy-method-note");
    add(method,element("summary","","Методика розрахунку"),element("p","subtle","Профіль за накопичувальними лічильниками обох Deye, без генератора. Нев’язка не є прямим виміром втрат. Показник обчислено лише для спільних повних інтервалів. Межі можуть бути оцінені; неповні періоди не масштабуються. Профіль не визначає джерело заряджання АКБ."));
    if(state.route==="overview")panel.appendChild(method);else {method.open=true;panel.appendChild(method);}
    return panel;
  }
  // Hourly profile for the power method: reuses the same immutable V2 site history the Graphs route reads.
  function renderHourlyProfile(box,value,lastIso,token){
    const M=window.RakursV7Model,next=new Date(value+"T12:00:00Z");next.setUTCDate(next.getUTCDate()+1);
    const dayStart=+parseKyiv(value+"T00:00",false),dayEnd=+parseKyiv(next.toISOString().slice(0,10)+"T00:00",false);
    const lastEdge=Math.floor(Date.parse(lastIso)/300000)*300000,end=Math.min(dayEnd,lastEdge);
    if(!Number.isFinite(dayStart)||!Number.isFinite(dayEnd)||dayEnd<=dayStart||dayEnd-dayStart>25*3600000||!Number.isFinite(end)||end<=dayStart)return;
    box.replaceChildren(element("p","subtle","Профіль за годинами: читання архіву…"));
    const alive=()=>current(cycle)&&token===revision&&box.isConnected;
    readSiteHistory({start:dayStart,end},"native_branch_sum",cycle).then(site=>{
      if(!alive())return;
      const hours=new Map();
      for(const h of M.siteHourly(site))hours.set(Math.floor((Date.parse(h.start)-dayStart)/3600000),h);
      const slots=Math.round((dayEnd-dayStart)/3600000),clock=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
      const amount=(h,i)=>h&&h.covered?Number(h.values[i])||0:0;
      let peak=.5;
      for(const h of hours.values())if(h.covered)peak=Math.max(peak,amount(h,0)+amount(h,1),amount(h,4));
      const head=element("div","overview-hourly-head");add(head,element("strong","","Профіль за годинами · "+value.split("-").reverse().join(".")),element("span","subtle","кВт·год за годину"));
      const plot=element("div","overview-hourly-plot");plot.setAttribute("role","img");plot.setAttribute("aria-label","Погодинний профіль: PV, імпорт і споживання");
      const gaps=[];
      for(let i=0;i<slots;i++){
        const at=dayStart+i*3600000,h=hours.get(i),col=element("div","overview-hourly-col"),label=clock.format(new Date(at));
        const span=label+"–"+clock.format(new Date(at+3600000));
        col.dataset.hour=String(i);
        if(h&&h.covered){
          const pv=amount(h,0),imp=amount(h,1),load=amount(h,4),part=h.state==="full"?"":" · неповні дані: "+pretty(h.covered/60,0)+" з "+pretty(h.elapsed/60,0)+" хв";
          col.dataset.state=h.state;
          if(h.state!=="full")gaps.push(span);
          col.title=span+" · PV "+pretty(pv,2)+" · Імпорт "+pretty(imp,2)+" · Споживання "+pretty(load,2)+" кВт·год"+part;
          const up=element("div","overview-hourly-up");
          for(const [cls,v] of [["imp",imp],["pv",pv]]){const bar=element("span","overview-hourly-bar");bar.dataset.series=cls;bar.style.height=(100*v/peak).toFixed(2)+"%";up.appendChild(bar);}
          const down=element("div","overview-hourly-down"),bar=element("span","overview-hourly-bar");bar.dataset.series="load";bar.style.height=(100*load/peak).toFixed(2)+"%";down.appendChild(bar);
          col.append(up,down);
        }else if(at<end){
          col.dataset.state="missing";gaps.push(span);col.title=span+" · немає даних";col.appendChild(element("span","overview-hourly-nodata",""));
        }else{col.dataset.state="future";col.title=span+" · попереду";}
        if(i%3===0)col.appendChild(element("small","overview-hourly-label",label));
        plot.appendChild(col);
      }
      const legend=element("div","overview-hourly-legend");
      for(const [series,text] of [["pv","Сонячна генерація"],["imp","Імпорт"],["load","Споживання"]]){const item=element("span","");const mark=element("i","");mark.dataset.series=series;add(item,mark,document.createTextNode(text));legend.appendChild(item);}
      if(gaps.length){const item=element("span","");const mark=element("i","");mark.dataset.series="gap";add(item,mark,document.createTextNode("Немає даних або неповна година: "+gaps.join(", ")));legend.appendChild(item);}
      box.replaceChildren(head,plot,legend);
    }).catch(()=>{if(alive())box.replaceChildren(element("p","subtle","Погодинний профіль тимчасово недоступний."));});
  }
  async function refreshOverviewBalance(mode,value,token){
    if(!overviewBalance)return;
    overviewBalance.replaceChildren(element("h3","","Енергобаланс"),element("p","subtle","Завантаження енергобалансу…"));
    try{
      const r=await api("/parallel/site-rollup?"+new URLSearchParams({period:mode,date:value}));
      if(!current(cycle)||token!==revision||!host.isConnected)return;
      const s=r?.scenarios?.native_branch_sum,M=window.RakursV7Model;
      if(r?.cache!=="persisted_v2"||r.period!==mode||r.date!==value||!s||!M?.SITE_ENERGY_KEYS)throw Error("Invalid V2 report");
      const elapsed=Number(r.elapsed_seconds),covered=Number(s.covered_seconds);
      if(r.elapsed_seconds==null||s.covered_seconds==null||!Number.isFinite(elapsed)||!Number.isFinite(covered)||elapsed<0||covered<0||covered>elapsed)throw Error("Invalid V2 coverage");
      overviewBalance.replaceChildren(element("h3","","Енергобаланс · за потужністю"),element("p","overview-profile-description","Основний підсумок за спільним покриттям потужності, включно з генератором."));
      const pct=elapsed>0?pretty(100*covered/elapsed,2)+"%":"—";
      const coverageState=elapsed===0?"future":covered===0?"missing":covered/elapsed>=.95?"full":"partial";
      const coverageText=element("p","subtle","Розрахункове покриття "+pretty(covered/3600,2)+" із "+pretty(elapsed/3600,2)+" год · до "+M.uiTime(r.last));coverageText.title="Точний час: "+exactTime(r.last);coverageText.dataset.coverageState=coverageState;
      const coverBox=element("div","overview-v2-coverage");coverBox.dataset.coverageState=coverageState;
      const coverTitle=element("div","overview-v2-coverage-title");add(coverTitle,element("span","",mode==="day"?"Дані за добу":mode==="month"?"Дані за місяць":"Дані за рік"),element("strong","",pct));coverTitle.dataset.coverageState=coverageState;
      add(coverBox,coverTitle,coverageText,element("small","overview-coverage-explanation","Частка минулого часу з придатними даними; без майбутніх годин."));
      // The persisted contract provides day-level durations, not an hourly
      // coverage bitmap. Show actual seconds, without manufacturing intervals.
      const days=Array.isArray(s.days)?s.days:[],full=days.reduce((n,d)=>n+(Number(d.covered_seconds)===Number(d.elapsed_seconds)?Number(d.covered_seconds):0),0);
      const fullSeconds=Number.isFinite(full)&&full>=0&&full<=covered?full:0;
      const futureRaw=(Date.parse(r.period_end)-Date.parse(r.last))/1000;
      const future=Number.isFinite(futureRaw)&&futureRaw>=0?futureRaw:0,span=elapsed+future;
      if(span>0){
        const coverageBar=element("div","overview-coverage-bar");coverageBar.setAttribute("role","img");coverageBar.setAttribute("aria-label","Покриття даних "+pct);coverageBar.dataset.coverageState=coverageState;
        const coverageLegend=element("div","overview-v2-coverage-legend");
        for(const [state,label,seconds] of [["full","Є дані",covered],["missing","Немає даних",elapsed-covered],["future","Попереду",future]]){
          if(seconds>0){const fill=element("span","");fill.dataset.segment=state;fill.style.flexGrow=String(seconds);fill.title=label+" · "+pretty(seconds/3600,2)+" год";coverageBar.appendChild(fill);}
          const item=element("span","");item.dataset.segment=state;item.textContent=label+": "+pretty(seconds/3600,2)+" год";coverageLegend.appendChild(item);
        }
        add(coverBox,coverageBar,coverageLegend);
      }
      overviewBalance.appendChild(coverBox);
      const day=mode==="day"?s.days?.find(d=>d.date===value):null;
      if(day?.data_end_utc){const boundary=element("p","subtle","Межа готового архіву: "+M.uiTime(day.data_end_utc));boundary.title="Точний час: "+exactTime(day.data_end_utc);overviewBalance.appendChild(boundary);}
      if(!s.totals||covered===0){overviewBalance.appendChild(element("p","subtle","Немає придатного спільного покриття. Енергія не дорівнює нулю."));window.dispatchEvent(new CustomEvent("rakurs:balance-method",{detail:{key:"power",pct:null}}));window.dispatchEvent(new CustomEvent("rakurs:balance-day",{detail:null}));return;}
      const groups=element("div","overview-balance-groups");
      for(const [title,keys,total] of [["Надходження",M.SITE_ENERGY_KEYS.slice(0,4),s.incoming_kwh],["Використання",M.SITE_ENERGY_KEYS.slice(4),s.outgoing_kwh]]){
        const group=element("section","overview-balance-group");add(group,element("h4","",title),energyMetric(fmt(total),"overview-v2-total"));
        const energyKeys={pv:"pv",battery:"battery_discharge_total",grid:"grid_import_total",generator:"generator_power",load:"load_energy_total"};
        const bar=element("div","rakurs-energy-share-bar");
        const rows=element("div","overview-v2-rows");
        for(const [ch,k,label] of keys){
          const v=s.totals?.[ch]?.[k]??null,row=element("div","rakurs-energy-share-head overview-v2-row");
          const colorKey=ch==="battery"?(k==="positive_kwh"?"battery_discharge_total":"battery_charge_total"):ch==="grid"?(k==="positive_kwh"?"grid_import_total":"grid_export_total"):energyKeys[ch];
          const mark=element("i","overview-energy-dot");if(colorKey)mark.dataset.energyKey=colorKey;
          const name=element("span","overview-energy-name");add(name,mark,element("span","",label));
          const amount=energyMetric(fmt(v),"overview-v2-amount");
          const share=element("small","overview-energy-share-percent",v!=null&&Number.isFinite(Number(v))&&Number(total)>0?M.uiNumber(100*Number(v)/Number(total),1)+"%":"—");
          add(row,name,amount,share);rows.appendChild(row);
          if(v!=null&&Number(v)>0&&Number(total)>0&&colorKey){
            const segment=element("span","");segment.dataset.energyKey=colorKey;segment.style.flexGrow=String(Number(v));segment.title=label+" · "+fmt(v);bar.appendChild(segment);
          }
        }
        if(bar.childElementCount)group.appendChild(bar);
        group.appendChild(rows);groups.appendChild(group);
      }
      overviewBalance.appendChild(groups);
      const residual=element("div","overview-v2-residual overview-balance-total");
      const absolute=element("div",""),relative=element("div","");
      const sign=Number(s.residual_kwh)>0?"+":"";
      add(absolute,element("span","","Нев’язка"),energyMetric(sign+fmt(s.residual_kwh)));
      add(relative,element("span","","Відносна нев’язка"),element("strong","",s.residual_kwh!=null&&Number(s.incoming_kwh)>0?sign+pretty(100*Number(s.residual_kwh)/Number(s.incoming_kwh),2)+"%":"—"));
      const relativeValue=s.residual_kwh!=null&&Number(s.incoming_kwh)>0?100*Number(s.residual_kwh)/Number(s.incoming_kwh):null;
      window.dispatchEvent(new CustomEvent("rakurs:balance-method",{detail:{key:"power",pct:relativeValue}}));
      window.dispatchEvent(new CustomEvent("rakurs:balance-day",{detail:{
        caption:(mode==="day"?"Доба ":mode==="month"?"Місяць ":"Рік ")+value.split("-").reverse().join(".")+" · покриття "+pct,
        incoming:s.incoming_kwh,outgoing:s.outgoing_kwh,residual:s.residual_kwh,pct:relativeValue,
        supply:M.SITE_ENERGY_KEYS.slice(0,4).map(([ch,k,label])=>[ch,label,s.totals?.[ch]?.[k]??null]),
        usage:M.SITE_ENERGY_KEYS.slice(4).map(([ch,k,label])=>[ch,label,s.totals?.[ch]?.[k]??null])}}));
      if(Number.isFinite(relativeValue))residual.dataset.residualDirection=relativeValue>0?"incoming":relativeValue<0?"outgoing":"equal";
      add(residual,absolute,relative);
      residual.appendChild(element("p","overview-residual-explanation","Надходження мінус використання; відсоток від надходження. Це розбіжність розрахунку, не виміряні втрати."));
      overviewBalance.appendChild(residual);
      if(mode==="day"){const hourly=element("section","overview-hourly-profile");overviewBalance.appendChild(hourly);renderHourlyProfile(hourly,value,r.last,token);}
      const method=element("details","overview-energy-method-note");
      add(method,element("summary","","Методика розрахунку"),element("p","subtle","Енергобаланс за потужністю: інтегрування потужності зі спільним покриттям, включно з генератором. Допустима лінійна інтерполяція між вимірами до 120 с. 100% розрахункового покриття не означає безперервності первинного архіву. Мережа — сума нативних гілок. Майбутній час не входить до знаменника; нові виміри після межі готового архіву не враховані. Не підсумовувати з окремим профілем лічильників. Фізичну межу і знак CT ще не підтверджено; нев’язка не є виміряними втратами."));
      overviewBalance.appendChild(method);
    }catch(_error){if(current(cycle)&&token===revision&&host.isConnected){window.dispatchEvent(new CustomEvent("rakurs:balance-day",{detail:null}));overviewBalance.replaceChildren(element("h3","","Енергобаланс"),createEmpty("Енергобаланс недоступний","Немає даних за вибраний період."));}}
  }
  async function refresh(){
    if(!current(cycle)||!host.isConnected)return;
    started=true;focusGraph=null;const token=++revision,mode=periodSelect.value||"day",value=date.value;
    refreshing=true;
    const hour=Math.floor((Date.now()-90000)/3600000);
    if(lastHourRead!==hour){lastHourRead=hour;hourRetry=false;}
    lastHourReadAt=Date.now();
    refreshBoundaryDiagnostic();
    if(!/^\d{4}-\d{2}-\d{2}$/.test(value))return;
    body.replaceChildren(element("p","subtle","Читання енергетичних лічильників…"));
    countersGroup?.replaceChildren();counterSummaryRow=null;
    if(overviewBalance)refreshOverviewBalance(mode,value,token);
    const scope=state.route==="trends"&&["native_branch_sum","master_external_ct"].includes(state.trendHistoryScope)?state.trendHistoryScope:null;
    if(scope){
      const query=d=>"/parallel/site-rollup?"+new URLSearchParams({period:mode,date:d});
      const before=compare.checked?priorDate(value,mode):null;
      const reads=await Promise.allSettled([api(query(value)),...(before?[api(query(before))]:[])]);
      if(!current(cycle)||token!==revision||!host.isConnected)return;
      const report=reads[0].status==="fulfilled"?reads[0].value:null;
      const scenario=report?.scenarios?.[scope];
      if(report?.cache!=="persisted_v2"||report.period!==mode||report.date!==value||!scenario){body.replaceChildren(createEmpty("Профіль V2 недоступний","Немає придатної матеріалізації за вибраний період. V1 не підставляється."));return;}
      const M=window.RakursV7Model;
      const coverage=x=>x==null?"—":pretty(Number(x),2)+"%";
      body.replaceChildren(element("p","subtle","Rollup V2 · "+(scope==="native_branch_sum"?"сума нативних гілок мережі":"зовнішній CT MASTER")+" · Генератор. Покриття "+coverage(scenario.coverage_pct)+" · "+scenario.available_days+" / "+scenario.elapsed_days+" діб із придатними даними. Лише покриті відрізки; не оцінка всього неповного періоду."));
      const values=x=>M.SITE_ENERGY_KEYS.map(([ch,k])=>x?.totals?.[ch]?.[k]??null);
      const rows=element("div","rakurs-energy-shares");
      rows.appendChild(element("h3","","Надходження та використання енергії"));
      for(const [name,v] of [...M.SITE_ENERGY_KEYS.map((x,i)=>[x[2],values(scenario)[i]]),["Надходження",scenario.incoming_kwh],["Використання",scenario.outgoing_kwh],["Нев’язка енергобалансу",scenario.residual_kwh]]){
        const row=element("div","rakurs-energy-share-head");add(row,element("span","",name),element("strong","",fmt(v)));rows.appendChild(row);
      }
      add(rows,element("p","subtle","Фізична межа та знаки не підтверджені. Нев’язка не є виміряними втратами."));body.appendChild(rows);
      if(before){
        const other=reads[1]?.status==="fulfilled"?reads[1].value:null,prev=other?.cache==="persisted_v2"?other.scenarios?.[scope]:null;
        const comparePanel=element("section","rakurs-energy-shares");comparePanel.appendChild(element("h3","","Порівняння з попереднім періодом"));
        if(prev){
          comparePanel.appendChild(element("p","subtle","Покриття "+coverage(scenario.coverage_pct)+" / "+coverage(prev.coverage_pct)+". Різниця лише за двох повністю покритих завершених періодів однакової тривалості."));
          const comparable=Number(scenario.coverage_pct)===100&&Number(prev.coverage_pct)===100&&report.last===report.period_end&&other.last===other.period_end&&Number(report.elapsed_seconds)===Number(other.elapsed_seconds)&&report.source_signature===other.source_signature;
          for(const [i,[,,name]] of M.SITE_ENERGY_KEYS.entries()){const a=values(scenario)[i],b=values(prev)[i],row=element("div","rakurs-energy-comparison");add(row,element("span","",name),element("strong","",fmt(a)),element("small","",fmt(b)),element("strong","",comparable&&a!=null&&b!=null?fmt(Number(a)-Number(b)):"—"));comparePanel.appendChild(row);}
        }else comparePanel.appendChild(element("p","subtle","Попередній Rollup V2 недоступний."));
        body.appendChild(comparePanel);
      }
      const details=element("details","rakurs-energy-table"),wrap=element("div","table-wrap"),table=element("table","data-table"),head=element("tr","");
      details.appendChild(element("summary","","Покриття календарних діб"));for(const label of ["Доба · Київ","Стан","Покрито, год","Минуло, год"])head.appendChild(element("th","",label));table.appendChild(head);
      const labels={estimated:"Оцінено",unavailable:"Немає сумісних даних",missing:"Не матеріалізовано",needs_rebuild:"Потрібен перерахунок",replay_rebuild_required:"Потрібен перерахунок після відновлення"};
      for(const d of scenario.days||[]){const row=element("tr","");for(const v of [d.date,labels[d.state]||"Невідомий стан",pretty(Number(d.covered_seconds)/3600,3),pretty(Number(d.elapsed_seconds)/3600,3)])row.appendChild(element("td","",v));table.appendChild(row);}
      wrap.appendChild(table);details.appendChild(wrap);body.appendChild(details);
      return;
    }
    const query=d=>"/energy/profile?"+new URLSearchParams({period:mode,date:d,method:"branch-calendar-v1"});
    const requests=[api(query(value))];if(compare.checked)requests.push(api(query(priorDate(value,mode))));
    const result=await Promise.allSettled(requests);
    if(!current(cycle)||token!==revision||!host.isConnected)return;
    refreshing=false;
    if(result[0].status!=="fulfilled"){body.replaceChildren(createEmpty("Профіль недоступний","Не вдалося прочитати накопичувальні лічильники."));return;}
    const data=result[0].value,buckets=data.counter_scope==="branch_gross_sum"&&data.physical_scope_verified===false?data.buckets||[]:[];
    if(!buckets.length){body.replaceChildren(createEmpty("Немає інтервалів","Виберіть іншу дату."));return;}
    body.replaceChildren();
    const detail=element("div","rakurs-energy-selected");
    const tableRows=[];let recordWrap=null;
    const revealRecord=()=>{
      const row=tableRows[selected],wrap=recordWrap;
      if(!row||!wrap||!showTable.open||!wrap.clientHeight)return;
      const view=wrap.getBoundingClientRect(),bounds=row.getBoundingClientRect();
      const head=wrap.querySelector("thead")?.getBoundingClientRect().height||0;
      const foot=wrap.querySelector("tfoot")?.getBoundingClientRect().height||0;
      const exit=wrap.querySelector(".overview-table-exit"),exitHeight=exit?.getBoundingClientRect().height||0;
      const top=view.top+head+exitHeight+8,bottom=view.bottom-foot-6;
      if(bounds.top<top||bounds.bottom>bottom)wrap.scrollTop+=bounds.top-(top+bottom-bounds.height)/2;
    };
    const pick=(i,operator=false)=>{
      selected=i;const b=buckets[i];if(!b)return;
      if(isOverview&&operator){operatorInterval={start:Date.parse(b.start),end:Date.parse(b.end)};window.RakursV7?.highlightEnergyInterval(main.querySelector(".v7-host"),operatorInterval);}
      const heading=isOverview?intervalLabel(b,mode)+(mode==="day"?" · "+window.RakursV7Model.uiTime(b.start).split(" · ")[0]:""):mode==="year"?data.date.slice(0,4)+"-"+b.label:mode==="month"?data.date.slice(0,7)+"-"+b.label:b.label+" · "+localValue(new Date(b.start)).slice(0,10);
      detail.replaceChildren(element("strong","",heading));
      for(const [k,n] of A.energyMetrics){
        const r=A.energyReading(b,k),row=element("div","rakurs-energy-value");
        const dot=element("i","");dot.dataset.energyKey=k;
        const quality=(r.state==="estimated"?"Оцінені межі":statuses[r.status]||"—")+(r.expected_hours!=null?" · "+r.complete_hours+"/"+r.expected_hours+" год":"")+(r.status==="partial"&&r.last_at?" · Фактична межа "+window.RakursV7Model.uiTime(r.last_at):"");
        add(row,dot,element("span","",isOverview&&k==="load_energy_total"?"Офіс":n),isOverview?energyMetric(fmt(r.value)):element("strong","",fmt(r.value)));row.title=quality;row.dataset.intervalState=r.status;
        if(!isOverview||r.status!=="full")row.appendChild(element("small","",isOverview?(statuses[r.status]||"—"):quality));
        detail.appendChild(row);
      }
      if(isOverview){
        const full=A.energyMetrics.every(([k])=>A.energyReading(b,k).status==="full");
        detail.appendChild(element("p","rakurs-energy-interval-quality subtle",full?"Повне покриття інтервалу":"Покриття неповне або дані відсутні"));
      }
      tableRows.forEach((row,j)=>{row.dataset.selected=String(j===i);row.querySelector(".energy-row-select")?.setAttribute("aria-pressed",String(j===i));});
      revealRecord();
    };
    const measured=buckets.map((b,i)=>[b,i]).filter(([b])=>A.energyMetrics.some(([k])=>A.energyReading(b,k).value!==null));
    const coverage=A.energySummary(buckets);
    const latestClosed=buckets.filter(b=>Date.parse(b.end)<=Date.now()).at(-1);
    lastClosedMissing=!!latestClosed&&!A.energyMetrics.some(([key])=>A.energyReading(latestClosed,key).value!==null);
    const asOf=Date.now(),finished=buckets.filter(b=>Date.parse(b.end)<=asOf).length,future=buckets.filter(b=>Date.parse(b.start)>asOf).length;
    const elapsedSeconds=buckets.reduce((sum,b)=>sum+Math.max(0,Math.min(asOf,Date.parse(b.end))-Date.parse(b.start))/1000,0);
    const coveredSeconds=coverage.seconds,coverageValid=Number.isFinite(coveredSeconds)&&coveredSeconds>=0&&coveredSeconds<=elapsedSeconds;
    const coveragePct=coverageValid&&elapsedSeconds>0?100*coveredSeconds/elapsedSeconds:null;
    const coverageLine=element("p","rakurs-energy-coverage subtle","Інтервали з придатними даними: "+measured.length+" · Завершені: "+finished+" · Майбутні: "+future+" · Покриття: "+(coveragePct===null?"—":pretty(coveragePct,2)+"%")+" · "+(coverageValid?pretty(coveredSeconds/3600,2):"—")+" / "+pretty(elapsedSeconds/3600,2)+" год");
    coverageLine.dataset.coverageState=elapsedSeconds===0?"future":coveragePct===null?"unknown":coveredSeconds===0?"missing":coveredSeconds/elapsedSeconds>=.95?"full":"partial";
    body.appendChild(coverageLine);
    if(isOverview&&coverageValid){
      // Calendar V1 exposes whole common covered hours. Classify coverage
      // at the selected bucket resolution, without guessing sub-hour data.
      const parts={full:0,partial:0,missing:0,future:0};
      for(const b of buckets){
        const start=Date.parse(b.start),end=Date.parse(b.end);
        const elapsed=Math.max(0,Math.min(asOf,end)-start)/1000;
        const seconds=A.energySummary([b]).seconds;
        const duration=(end-start)/1000;
        if(!Number.isFinite(seconds)||seconds<0||seconds>elapsed||!Number.isFinite(duration)||duration<elapsed)continue;
        parts.full+=seconds;
        parts.missing+=elapsed-seconds;parts.future+=duration-elapsed;
      }
      const total=Object.values(parts).reduce((sum,n)=>sum+n,0);
      if(total>0&&Math.abs(parts.full+parts.partial-coveredSeconds)<.001&&Math.abs(parts.full+parts.partial+parts.missing-elapsedSeconds)<.001){
        const box=element("div","overview-v1-coverage");
        const title=element("div","overview-v2-coverage-title");title.dataset.coverageState=coverageLine.dataset.coverageState;
        add(title,element("span","","Покриття даних"),element("strong","",coveragePct===null?"—":pretty(coveragePct,2)+"%"));
        const bar=element("div","overview-coverage-bar");bar.setAttribute("role","img");bar.setAttribute("aria-label","Покриття даних "+(coveragePct===null?"—":pretty(coveragePct,2)+"%"));
        const legend=element("div","overview-v2-coverage-legend");
        for(const [key,label] of [["full","Є дані"],["missing","Немає даних"],["future","Попереду"]]){
          const seconds=parts[key],text=label+": "+pretty(seconds/3600,2)+" год";
          if(seconds>0){const segment=element("span","");segment.dataset.segment=key;segment.dataset.seconds=String(seconds);segment.style.flexGrow=String(seconds);segment.title=text;bar.appendChild(segment);}
          const item=element("span","",text);item.dataset.segment=key;legend.appendChild(item);
        }
        add(box,title,bar,legend);body.insertBefore(box,coverageLine);
      }
    }
    const focusIndex=()=>{
      if(operatorInterval){const pinned=buckets.findIndex(b=>Date.parse(b.start)===operatorInterval.start&&Date.parse(b.end)===operatorInterval.end);if(pinned>=0)return pinned;}
      const i=intervalAt(buckets);
      if(i>=0&&!followLatest)return i;
      if(i<0||Date.parse(buckets[i].start)>asOf)return measured.filter(([b])=>Date.parse(b.start)<=asOf).at(-1)?.[1]??Math.max(0,buckets.findIndex(b=>Date.parse(b.end)>asOf));
      // Only automatic latest-mode selection may fall back; explicit archive
      // selection must show missing data at the requested coordinate.
      if(followLatest&&!measured.some(([,j])=>j===i))return measured.filter(([,j])=>j<i).at(-1)?.[1]??i;
      return i;
    };
    const index=focusIndex();
    const graph=measured.length||isOverview?A.energyProfile({buckets,date:value,initialIndex:index,onSelect:pick,route:isOverview?"overview":undefined,showEmpty:isOverview,asOf,intervalLabel:b=>intervalLabel(b,mode)}):null;
    if(measured.length||isOverview&&graph){
      if(graph)add(body,detail,graph);else add(body,detail,element("p","subtle","Графік недоступний. Показники є в таблиці."));
      pick(index);
      focusGraph=()=>{const i=focusIndex();if(Number.isInteger(i)&&i!==selected){if(graph?.selectEnergyInterval)graph.selectEnergyInterval(i,false);else pick(i,false);}};
    }
    if(!measured.length){
      if(!graph)selected=null;
      const empty=element("div","rakurs-energy-empty");empty.setAttribute("role","status");
      add(empty,element("strong","","За вибраний період немає придатних показів енергетичних лічильників"),element("p","subtle","Для приросту енергії необхідні щонайменше два придатні покази в інтервалі. Відсутність даних не означає нульове споживання."));
      const previous=element("button","rv7-range rakurs-energy-previous",mode==="day"?"Попередня доба":mode==="month"?"Попередній місяць":"Попередній рік");previous.type="button";
      previous.onclick=()=>{date.value=priorDate(value,mode);followLatest=false;refresh();};empty.appendChild(previous);body.appendChild(empty);
    }
    const openPower=element("button","rv7-range rakurs-energy-open-power",mode==="year"?"Деталізація вибраного місяця":"Показати потужність за вибраний інтервал");openPower.type="button";
    openPower.onclick=()=>{const b=buckets[selected];if(!b)return;if(mode==="year"){periodSelect.value="month";date.value=b.local_key;refresh();return;}if(setRange(Date.parse(b.start),Date.parse(b.end)-1)){sharedCursor(null);if(state.route==="overview")render();else location.hash="#/overview";}};
    if(measured.length)body.appendChild(openPower);
    const shares=proportions(buckets);
    if(isOverview&&countersGroup){
      // Engineering row: control summary of the counters method (the same figures as the counters pane).
      const sm=A.energySummary(buckets),row=element("details","overview-counter-summary-row rv7-eng-row");
      let hint="Для відсоткового контролю потрібне спільне повне покриття";
      if(sm.covered){
        const inc=A.energyMetrics.filter(m=>m[3]===1).reduce((v,[k])=>v+sm.totals[k],0),out=A.energyMetrics.filter(m=>m[3]===-1).reduce((v,[k])=>v+sm.totals[k],0);
        hint="Надходження "+fmt(inc)+" · використання "+fmt(out)+" · небаланс "+fmt(inc-out)+(inc>0?" ("+pretty(100*(inc-out)/inc,2)+" %)":"");
      }
      row.appendChild(engineeringRow(element("summary",""),"Підсумок і контроль за лічильниками",hint));
      const copy=shares.cloneNode(true);copy.querySelector("h3")?.remove();copy.querySelector("details.overview-energy-method-note")?.remove();
      row.appendChild(copy);counterSummaryRow=row;
    }
    if(isOverview){
      const control=element("div","overview-counter-control");
      shares.querySelector("h3")?.remove();control.appendChild(shares);
      body.prepend(control);
      const title=element("h3","overview-v1-title","Енергетичний профіль · за лічильниками");
      body.insertBefore(title,control);
      body.insertBefore(element("p","overview-profile-description","Розподіл за інтервалами накопичувальних лічильників. Окремий метод без генератора; не додається до балансу за потужністю."),title.nextSibling);
    }else body.appendChild(shares);
    if(compare.checked){
      const section=element("section","rakurs-energy-shares");
      section.appendChild(element("h3","","Порівняння з попереднім періодом"));
      if(result[1]?.status==="fulfilled"&&result[1].value.counter_scope==="branch_gross_sum"&&result[1].value.physical_scope_verified===false){
        const pairs=paired(buckets,result[1].value.buckets||[],mode),now=A.energySummary(pairs.map(p=>p[0])),before=A.energySummary(pairs.map(p=>p[1]));
        section.appendChild(element("p","subtle","Однакові повністю покриті інтервали: "+pairs.length+" · "+priorDate(value,mode)));
        if(pairs.length){
        const titles=element("div","rakurs-energy-comparison rakurs-energy-comparison-head");for(const t of ["Показник","Вибраний","Попередній","Різниця"])titles.appendChild(element("small","",t));section.appendChild(titles);
        for(const [k,n] of A.energyMetrics){const row=element("div","rakurs-energy-comparison");add(row,element("span","",n),element("strong","",fmt(now.totals[k])),element("small","",fmt(before.totals[k])),element("strong","",pairs.length?fmt(now.totals[k]-before.totals[k]):"—"));section.appendChild(row);}
        }
      }else section.appendChild(element("p","subtle","Попередній період недоступний."));
      body.appendChild(section);
    }
    showTable.replaceChildren(summary);
    if(isOverview)showTable.appendChild(element("p","overview-table-key","0,000 — виміряний нуль; тире — значення відсутнє; часткові покази позначені окремо. Майбутні інтервали не є пропусками."));
    const coverageTable=element("table","data-table rakurs-energy-coverage-table"),coverageHead=element("tr",""),coverageThead=element("thead",""),coverageTbody=element("tbody","");
    for(const label of ["Лічильник","Повне","Часткове","Недостатньо","Зменшення","Некоректні","Майбутні"])coverageHead.appendChild(element("th","",label));coverageThead.appendChild(coverageHead);coverageTable.appendChild(coverageThead);coverageTable.appendChild(coverageTbody);
    const rawKeys=[["pv1","PV 1"],["pv2","PV 2"],...A.energyMetrics.filter(([key])=>key!=="pv").map(([key,label])=>[key,label])];
    for(const [key,label] of rawKeys){const counts={full:0,partial:0,missing:0,reset:0,invalid:0,future:0};for(const b of buckets){const status=A.energyReading(b,key).status;counts[Object.hasOwn(counts,status)?status:"missing"]++;}const row=element("tr","");row.appendChild(element("th","",label));for(const k of ["full","partial","missing","reset","invalid","future"]){const cell=element("td","",String(counts[k]));if(isOverview){cell.dataset.qualityStatus=k;cell.dataset.nonzero=String(counts[k]>0);}row.appendChild(cell);}coverageTbody.appendChild(row);}
    const coverageWrap=element("div","balance-scroll");coverageWrap.appendChild(coverageTable);
    const qualityDetails=isOverview?element("details","overview-energy-quality"):showTable;
    if(isOverview){
      const affected=buckets.reduce((n,b)=>n+rawKeys.filter(([k])=>["partial","missing","reset","invalid"].includes(A.energyReading(b,k).status)&&Date.parse(b.start)<=asOf).length,0);
      qualityDetails.dataset.hasProblems=String(affected>0);
      if(isOverview){qualityDetails.classList.add("rv7-eng-row");qualityDetails.appendChild(engineeringRow(element("summary",""),"Якість даних",(affected?affected+" проблемних показів у покритті за лічильниками":"Проблемних показів немає")+" · покриття "+(coveragePct===null?"—":pretty(coveragePct,2)+"%"),affected?"Є зауваження":"",affected?"warn":""));}else qualityDetails.appendChild(element("summary","","Якість даних · лічильники "+(coveragePct===null?"—":pretty(coveragePct,2)+"%")+(affected?" · "+affected+" проблемних показів":"")));
      const key="rakurs.overview.energy-quality.open";try{qualityDetails.open=localStorage.getItem(key)==="1";}catch(_error){}
      qualityDetails.addEventListener("toggle",()=>{try{localStorage.setItem(key,qualityDetails.open?"1":"0");}catch(_error){}});
    }
    qualityDetails.appendChild(coverageWrap);
    qualityDetails.appendChild(element("p","subtle","Межі можуть бути оцінені за сусідніми показами до 120 с. Часткові підсумки охоплюють лише повністю покриті години, не весь період. Зменшення не означає підтверджене скидання."));
    const table=element("table","data-table"),hr=element("tr","");
    const thead=element("thead",""),tbody=element("tbody","");
    if(isOverview){
      const groups=element("tr",""),first=element("th","","Інтервал");first.rowSpan=2;first.scope="col";groups.appendChild(first);
      for(const [label,sign] of [["Надходження",1],["Використання",-1]]){
        const th=element("th","",label);th.colSpan=A.energyMetrics.filter(m=>m[3]===sign).length;th.scope="colgroup";groups.appendChild(th);
      }
      thead.appendChild(groups);
      for(const [k,name] of A.energyMetrics){const th=element("th","",name);th.scope="col";th.dataset.energyColumn=k;th.appendChild(element("small","","кВт·год"));hr.appendChild(th);}
    }else for(const name of ["Інтервал",...A.energyMetrics.map(m=>m[1])])hr.appendChild(element("th","",name));
    thead.appendChild(hr);table.appendChild(thead);
    for(const [i,b] of buckets.entries()){
      const tr=element("tr",""),th=element("th","");th.scope="row";
      if(isOverview){
        const select=element("button","energy-row-select",intervalLabel(b,mode));select.type="button";select.setAttribute("aria-pressed",String(i===selected));select.onclick=()=>graph?.selectEnergyInterval?graph.selectEnergyInterval(i,true):pick(i,true);th.appendChild(select);tr.onclick=e=>{if(!e.target.closest("button,a,input"))select.click();};
      }else th.textContent=b.label;
      tr.appendChild(th);tr.dataset.selected=String(i===selected);tableRows.push(tr);
      for(const [k] of A.energyMetrics){const r=A.energyReading(b,k);const td=element("td","",isOverview?window.RakursV7Model.uiNumber(r.value,3):fmt(r.value));td.dataset.intervalState=r.status;td.title=(r.state==="estimated"?"Оцінені межі":statuses[r.status]||"—")+(r.expected_hours!=null?" · "+r.complete_hours+"/"+r.expected_hours+" год":"");if(r.status!=="full"){td.className="subtle";if(isOverview&&r.value!==null)td.appendChild(element("small","overview-table-cell-state",statuses[r.status]||"Неповні дані"));}tr.appendChild(td);}tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    if(isOverview){
      const foot=element("tfoot",""),tr=element("tr",""),th=element("th","","Разом");
      th.scope="row";th.textContent="Разом · доступні";th.title="Сума доступних неперекривних інтервалів кожного каналу; покриття може відрізнятися, це не спільний баланс за лічильниками.";tr.appendChild(th);
      for(const [k] of A.energyMetrics){const available=buckets.map(b=>A.energyReading(b,k)).filter(r=>r.value!==null&&["full","partial"].includes(r.status));const td=element("td","",window.RakursV7Model.uiNumber(available.length?available.reduce((sum,r)=>sum+r.value,0):null,3));td.title=available.length+" із "+buckets.length+" інтервалів із придатними даними";tr.appendChild(td);}
      foot.appendChild(tr);table.appendChild(foot);
    }
    const wrap=element("div","balance-scroll rakurs-energy-records");recordWrap=wrap;wrap.appendChild(table);if(isOverview){wrap.setAttribute("role","region");wrap.setAttribute("aria-label","Таблиця енергії за інтервалами");wrap.tabIndex=0;}
    if(isOverview){const actions=element("div","overview-table-actions"),full=element("button","rv7-range","⛶"),csv=element("button","rv7-range","CSV");full.type=csv.type="button";full.setAttribute("aria-label","Повноекранна таблиця");full.title="Повноекранна таблиця";full.onclick=async()=>{try{if(document.fullscreenElement===wrap)await document.exitFullscreen();else await wrap.requestFullscreen();}catch(_error){full.title="Повноекранний режим недоступний";}};csv.onclick=()=>A.downloadCSV("rakurs-energy-"+value,A.energyCSV(buckets));csv.title="Повний CSV усіх інтервалів, незалежно від прокрутки";add(actions,full,csv);showTable.appendChild(actions);}
    if(isOverview){
      const exit=element("button","rv7-range overview-table-exit","Вийти з повноекранної таблиці");exit.type="button";exit.onclick=()=>{if(document.fullscreenElement===wrap)document.exitFullscreen().catch(()=>{});};wrap.prepend(exit);
      showTable.ontoggle=()=>{if(showTable.open)requestAnimationFrame(revealRecord);};
      wrap.addEventListener("fullscreenchange",()=>requestAnimationFrame(revealRecord));
    }
    showTable.appendChild(wrap);
    if(countersGroup)countersGroup.replaceChildren(...[counterSummaryRow,showTable,qualityDetails].filter(Boolean));
    else{body.appendChild(showTable);if(isOverview)body.appendChild(qualityDetails);}
  }
  for(const control of [periodSelect,date,compare])control.addEventListener("change",()=>{if(control!==compare){operatorInterval=null;if(isOverview)window.RakursV7?.highlightEnergyInterval(main.querySelector(".v7-host"),null);}stopLazy();refresh();});
  if(isOverview){
    // The balance card asks for the selected-period data before the lazy section scrolls into view.
    const loadRequest=()=>{
      if(!host.isConnected||!current(cycle)){window.removeEventListener("rakurs:energy-load-request",loadRequest);return;}
      if(!started){stopLazy();refresh();}
    };
    window.addEventListener("rakurs:energy-load-request",loadRequest);
  }
  if(lazy&&typeof IntersectionObserver==="function"){
    body.appendChild(element("p","subtle","Профіль енергії завантажується при перегляді."));
    energyProfileObserver?.disconnect();
    const owned=new IntersectionObserver(entries=>{
      if(lazyObserver!==owned||energyProfileObserver!==owned||!current(cycle)||!host.isConnected)return;
      if(entries.some(e=>e.isIntersecting)&&!started){stopLazy();refresh();}
    },{rootMargin:"80px"});
    lazyObserver=owned;energyProfileObserver=owned;owned.observe(host);
  }else refresh();
  return (day,stamp,latest=false)=>{if(!current(cycle)||!host.isConnected||!/^\d{4}-\d{2}-\d{2}$/.test(day))return;if(isOverview&&latest&&operatorInterval)return;if(isOverview&&!latest)operatorInterval=null;focusStamp=stamp;followLatest=latest;const size=periodSelect.value==="year"?4:periodSelect.value==="month"?7:10;const changed=date.value.slice(0,size)!==day.slice(0,size);if(date.value!==day)date.value=day;if(changed&&started){refresh();return;}
    const now=Date.now(),hour=Math.floor((now-90000)/3600000);
    const liveDay=isOverview&&started&&latest&&periodSelect.value==="day"&&day===localValue(new Date(now)).slice(0,10)&&!refreshing;
    if(liveDay&&(hour!==lastHourRead||lastClosedMissing&&!hourRetry&&now-lastHourReadAt>=120000)){
      if(hour===lastHourRead)hourRetry=true;
      refresh();return;
    }
    focusGraph?.();};
}
function multiDeviceChart(lines,unit,first,last,onSelect=null,chartOptions={}){
  if(!productCharts()?.available())return legacyMultiDeviceChart(lines,unit,first,last,onSelect);
  const host=element("div","product-chart-interactive product-overlay-chart"),plot=element("div","product-zoom-plot"),legend=element("div","product-chart-legend"),controls=element("div","product-zoom-controls");
  const A=productCharts();
  const numeric=p=>p.value_decimal!=null&&String(p.value_decimal).trim()!==""&&Number.isFinite(Number(p.value_decimal));
  const measured=lines.some(l=>!l.forecast&&l.points.some(numeric)),all=lines.filter(l=>!measured||!l.forecast).flatMap(l=>l.points.filter(numeric).map(p=>A.canonical(p.observed_at_utc))).filter(Boolean).sort();
  if(!all.length)return legacyMultiDeviceChart(lines,unit,first,last,onSelect);
  let selected=(measured?A.getCursor():null)||all.at(-1);
  let from=first,to=last;
  const archiveButtons=[];
  for(const l of lines){
    const count=l.points.filter(p=>p.value_decimal!=null&&p.value_decimal!==""&&Number.isFinite(Number(p.value_decimal))).length;
    if(l.failed||count!==l.points.length||!count){const item=element("span","");item.textContent=l.label+" · "+(l.failed?"недоступно":count+" / "+l.points.length+" значень");legend.appendChild(item);}
    if(l.archive&&!l.forecast){const b=element("button","","Архів · "+l.label);b.type="button";b.onclick=()=>{const p=archivePoint(l);if(p)openArchivePoint(l.archive.key,p.observed_at_utc,l.archive.device);};archiveButtons.push([l,b]);controls.appendChild(b);}
  }
  function archivePoint(line){return A.cursorInRange(selected,from,to)?A.archivePointAt(line.points,selected):null;}
  function refreshButtons(){for(const [line,b] of archiveButtons)b.disabled=!archivePoint(line);}
  function pick(stamp){selected=A.canonical(stamp);refreshButtons();onSelect?.(A.cursorInRange(selected,first,last)?selected:null);}
  function draw(){
    const visible=lines.map(l=>({...l,points:l.points.filter(p=>Date.parse(p.observed_at_utc)>=from&&Date.parse(p.observed_at_utc)<=to)}));
    const graph=makeProductChart({lines:visible,unit,start:from,end:to,initialStamp:selected,preserveEmptySelection:true,zoom:true,zoomButtons:false,onSelect:pick,onLinkedSelect:pick,sync:measured,...chartOptions,fallback:()=>legacyMultiDeviceChart(visible,unit,from,to,onSelect)});
    plot.replaceChildren(graph||createEmpty("Немає точок","За вибраний період немає числових записів."));refreshButtons();
  }
  function zoom(f){const width=Math.min(last-first,Math.max(Math.min(last-first,60000),(to-from)*f)),middle=(to+from)/2;from=Math.max(first,Math.min(last-width,middle-width/2));to=from+width;draw();}
  for(const [label,name,action] of [["+","Збільшити масштаб порівняння",()=>zoom(.5)],["−","Зменшити масштаб порівняння",()=>zoom(2)],["Увесь","Скинути масштаб порівняння",()=>{from=first;to=last;draw();}]]){
    const b=element("button","",label);b.type="button";b.setAttribute("aria-label",name);b.onclick=action;controls.appendChild(b);
  }
  if(legend.childNodes.length){legend.className="product-chart-coverage";host.appendChild(legend);}add(host,plot,controls);draw();pick(selected);return host;
}
function legacyMultiDeviceChart(lines,unit,first,last,onSelect=null){
  const host=element("div","product-chart-interactive product-overlay-chart"),plot=element("div","product-zoom-plot");
  const legend=element("div","product-chart-legend"),controls=element("div","product-zoom-controls");
  const colors=["#2e9b83","#4788e6","#ba7b26"];
  const series=lines.map((line,i)=>({...line,color:line.color||colors[i%colors.length],data:line.points.map(p=>({stamp:p.observed_at_utc,t:Date.parse(p.observed_at_utc),v:p.value_decimal==null||p.value_decimal===""?NaN:Number(p.value_decimal),breakBefore:!!p.breakBefore})).filter(p=>Number.isFinite(p.t)).sort((a,b)=>a.t-b.t).map((p,i,all)=>({...p,breakBefore:p.breakBefore||i>0&&!Number.isFinite(all[i-1].v)})).filter(p=>Number.isFinite(p.v))}));
  for(const l of series){const item=element("span","");add(item,element("strong","",l.label),element("small","",l.failed?"Недоступно":l.data.length+" точок"));item.setAttribute("data-series",String(series.indexOf(l)));legend.appendChild(item);}
  let from=first,to=last,selectedStamp=null;
  for(const line of lines.filter(l=>l.archive)){
    const button=element("button","","Архів · "+line.label);
    button.type="button";button.onclick=()=>{
      const point=line.points.find(p=>Date.parse(p.observed_at_utc)===selectedStamp);
      if(point)openArchivePoint(line.archive.key,point.observed_at_utc,line.archive.device);
    };
    line.archive.button=button;controls.appendChild(button);
  }
  function draw(){
    const visible=series.map(l=>({...l,data:l.data.filter(p=>p.t>=from&&p.t<=to)}));
    const values=visible.flatMap(l=>l.data.map(p=>p.v)),times=[...new Set(visible.flatMap(l=>l.data.map(p=>p.t)))].sort((a,b)=>a-b);
    if(!times.length){plot.replaceChildren(createEmpty("Немає точок","За вибраний період немає числових записів."));return;}
    const ns="http://www.w3.org/2000/svg",node=(tag,attrs={},txt)=>{const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,String(v));if(txt!==undefined)n.textContent=txt;return n;};
    const svg=node("svg",{class:"chart product-timeseries product-multiseries",viewBox:"0 0 640 245",tabindex:0,role:"group","aria-label":"Порівняльний графік Deye. Стрілки вибирають час."});
    const left=55,right=620,top=44,bottom=207,lo=Math.min(...values),hi=Math.max(...values),padding=Math.max((hi-lo)*.08,.01),min=lo-padding,max=hi+padding;
    const x=t=>from===to?(left+right)/2:left+(t-from)/(to-from)*(right-left),y=v=>bottom-(v-min)/(max-min)*(bottom-top);
    for(let n=0;n<4;n++){const yy=top+(bottom-top)*n/3;add(svg,node("line",{x1:left,x2:right,y1:yy,y2:yy,class:"product-gridline"}),node("text",{x:left-6,y:yy+4,"text-anchor":"end",class:"product-axis"},pretty(max-(max-min)*n/3,2)));}
    for(let n=0;n<4;n++){const stamp=from+(to-from)*n/3;svg.appendChild(node("text",{x:x(stamp),y:232,"text-anchor":n===0?"start":n===3?"end":"middle",class:"product-axis"},new Date(stamp).toLocaleString("uk-UA",{timeZone:"Europe/Kyiv",...(to-from>86400000?{day:"2-digit",month:"2-digit"}:{hour:"2-digit",minute:"2-digit"})})));}
    for(const l of visible){const steps=l.data.slice(1).map((p,i)=>p.t-l.data[i].t).filter(n=>n>0).sort((a,b)=>a-b),gap=Math.max(1200000,(steps[Math.floor(steps.length/2)]||0)*3);let d="";
      for(const [i,p] of l.data.entries()){d+=(i&&!p.breakBefore&&p.t-l.data[i-1].t<=gap?" L":" M")+x(p.t)+" "+y(p.v);}
      if(d)svg.appendChild(node("path",{d,fill:"none",stroke:l.color,"stroke-width":2.6,"stroke-dasharray":l.forecast||l.dashed?"6 4":"none",class:"product-overlay-line","data-device":l.label}));
      for(const [i,p] of l.data.entries()){
        const before=i===0||p.breakBefore||p.t-l.data[i-1].t>gap;
        const after=i===l.data.length-1||l.data[i+1].breakBefore||l.data[i+1].t-p.t>gap;
        if(before&&after)svg.appendChild(node("circle",{cx:x(p.t),cy:y(p.v),r:3.5,fill:l.color}));
      }
    }
    const cursor=node("line",{y1:top,y2:bottom,class:"product-cursor"}),label=node("text",{x:left,y:15,class:"product-chart-label"}),tip=node("text",{x:left,y:31,class:"product-axis"});add(svg,cursor,label,tip);
    let index=times.length-1;
    function select(i){
      index=Math.max(0,Math.min(times.length-1,i));
      const t=times[index];
      if(onSelect && selectedStamp!==t){
        const sample=visible.flatMap(l=>l.data).find(p=>p.t===t);
        if(sample)onSelect(sample.stamp);
      }
      selectedStamp=t;for(const l of visible)if(l.archive?.button)l.archive.button.disabled=!l.data.some(p=>p.t===t);cursor.setAttribute("x1",x(t));cursor.setAttribute("x2",x(t));label.textContent=time(new Date(t).toISOString());tip.textContent=visible.map(l=>{const p=l.data.find(p=>p.t===t);return l.label+": "+(p?number(p.v)+" "+unit:"—");}).join(" · ");}
    select(index);
    const choose=e=>{if(!svg.getScreenCTM||!svg.createSVGPoint)return;const matrix=svg.getScreenCTM();if(!matrix)return;const p=svg.createSVGPoint();p.x=e.clientX;p.y=e.clientY;const target=from+Math.max(0,Math.min(1,(p.matrixTransform(matrix.inverse()).x-left)/(right-left)))*(to-from);let i=0;for(let n=1;n<times.length;n++)if(Math.abs(times[n]-target)<Math.abs(times[i]-target))i=n;select(i);};
    svg.addEventListener("click",choose);svg.addEventListener("pointermove",e=>{if(e.pointerType==="mouse")choose(e);});
    svg.addEventListener("keydown",e=>{if(["Home","End","ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();select(e.key==="Home"?0:e.key==="End"?times.length-1:index+(e.key==="ArrowLeft"?-1:1));}});
    window.RakursV7?.fitChart?.(svg);
    plot.replaceChildren(svg);
  }
  function zoom(f){const width=Math.min(last-first,Math.max(Math.min(last-first,60000),(to-from)*f)),middle=(to+from)/2;from=Math.max(first,Math.min(last-width,middle-width/2));to=from+width;draw();}
  for(const [text,name,action] of [["+","Збільшити масштаб порівняння",()=>zoom(.5)],["−","Зменшити масштаб порівняння",()=>zoom(2)],["Увесь","Скинути масштаб порівняння",()=>{from=first;to=last;draw();}]]){
    const b=element("button","",text);b.type="button";b.setAttribute("aria-label",name);b.addEventListener("click",action);controls.appendChild(b);
  }
  add(host,legend,plot,controls);draw();return host;
}
let chartGradientId=0;
function svgChart(points,unit,domain={}){
  return makeProductChart({lines:[{label:domain.label||Object.values(state.catalog?.groups||{}).flat().find(m=>m.key===domain.key)?.label||domain.key||"Показник",key:domain.key,points}],unit,start:domain.start,end:domain.end,bounds:domain.bounds,band:domain.band,guides:domain.guides,highlight:domain.highlight,maxGap:domain.maxGap,area:true,zero:!!domain.batteryFlow,zoom:true,zoomButtons:domain.zoomButtons,onSelect:(stamp,ms)=>domain.onSelect?.(ms,stamp),fallback:()=>legacySvgChart(points,unit,domain)})||legacySvgChart(points,unit,domain);
}
function legacySvgChart(points, unit, domain={}) {
  const ns="http://www.w3.org/2000/svg";
  const node=(tag,attrs={},text)=>{const e=document.createElementNS(ns,tag);
    for(const [k,v] of Object.entries(attrs))e.setAttribute(k,String(v));
    if(text!==undefined)e.textContent=text;return e;};
  const real=(points||[]).map(p=>({stamp:p.observed_at_utc,t:Date.parse(p.observed_at_utc),v:p.value_decimal==null||p.value_decimal===""?NaN:Number(p.value_decimal)}))
    .filter(p=>Number.isFinite(p.t)&&Number.isFinite(p.v)).sort((a,b)=>a.t-b.t);
  if(!real.length)return createEmpty("Графік без точок","За вибраний період числових значень немає.");
  const svg=node("svg",{class:"chart product-timeseries",viewBox:"0 0 640 226",role:"group",tabindex:0,"aria-label":"Інтерактивний графік. Стрілки ліворуч і праворуч вибирають запис."});
  const left=55,right=620,top=27,bottom=181;
  const first=domain.start??real[0].t,last=domain.end??real.at(-1).t;
  const values=real.map(p=>p.v).concat((domain.band||[]).flatMap(b=>[b.low,b.high]),domain.guides||[]),min=domain.bounds?.[0]??Math.min(...values),max=domain.bounds?.[1]??Math.max(...values),span=Math.max(max-min,Math.abs(max)*.08,.1);
  // Choose readable intervals while retaining signed flows and flat signals.
  const rough=span/4, decade=10**Math.floor(Math.log10(rough));
  const step=([1,2,2.5,5,10].find(v=>v*decade>=rough)||10)*decade;
  const low=Math.floor((min===max?min-span*.12:min)/step)*step;
  const high=Math.max(low+step,Math.ceil((min===max?max+span*.12:max)/step)*step);
  const x=t=>first===last?(left+right)/2:left+(t-first)/(last-first)*(right-left);
  const y=v=>bottom-(v-low)/(high-low)*(bottom-top);
  const tickCount=Math.round((high-low)/step);
  for(let i=0;i<=tickCount;i++){
    const tick=i===tickCount?low:high-step*i, yy=y(tick);
    svg.appendChild(node("line",{x1:left,x2:right,y1:yy,y2:yy,class:"product-gridline"}));
    svg.appendChild(node("text",{x:left-7,y:yy+4,"text-anchor":"end",class:"product-axis"},pretty(Math.abs(tick)<step/1000?0:tick,Math.max(0,Math.ceil(-Math.log10(step))+1))));
  }
  if(unit)svg.appendChild(node("text",{x:9,y:13,class:"product-axis"},unit));
  const intervals=real.slice(1).map((p,i)=>p.t-real[i].t).filter(v=>v>0).sort((a,b)=>a-b);
  const cadence=intervals.length?intervals[Math.floor((intervals.length-1)/2)]:0;
  const gap=domain.maxGap??Math.max(1200000,cadence*3);
  const breaks=new Set();
  if(domain.highlight){
    let missing=false;
    for(const p of points){
      if(p.value_decimal==null){missing=true;continue;}
      if(missing)breaks.add(p.observed_at_utc);
      missing=false;
    }
  }
  const segments=[];let segment=[];
  for(const p of real){if(segment.length&&(p.t-segment.at(-1).t>gap||breaks.has(p.stamp))){segments.push(segment);segment=[];}segment.push(p);}
  if(segment.length)segments.push(segment);
  const fillId="rakurs-area-"+(++chartGradientId);
  const defs=node("defs"),gradient=node("linearGradient",{id:fillId,x1:0,x2:0,y1:0,y2:1,gradientUnits:"objectBoundingBox"});
  gradient.appendChild(node("stop",{offset:"0%","stop-color":"currentColor","stop-opacity":".20"}));
  gradient.appendChild(node("stop",{offset:"100%","stop-color":"currentColor","stop-opacity":".025"}));
  defs.appendChild(gradient);svg.appendChild(defs);
  if(domain.batteryFlow){
    const split=100*y(0)/(bottom-top)-100*top/(bottom-top);
    gradient.replaceChildren();
    gradient.setAttribute("gradientUnits","userSpaceOnUse");gradient.setAttribute("y1",top);gradient.setAttribute("y2",bottom);
    for(const [offset,color] of [[0,"#39ad92"],[split,"#39ad92"],[split,"#4185d7"],[100,"#4185d7"]])
      gradient.appendChild(node("stop",{offset:offset+"%","stop-color":color,"stop-opacity":".48"}));
    svg.appendChild(node("line",{x1:left,x2:right,y1:y(0),y2:y(0),stroke:"currentColor",opacity:".65"}));
  }
  if(domain.highlight){
    const [a,b]=domain.highlight;
    svg.appendChild(node("rect",{x:x(a),y:top,width:Math.max(1,x(b)-x(a)),height:bottom-top,fill:"#7d87ac",opacity:".13"}));
  }
  for(const [i,value] of (domain.guides||[]).entries()){
    svg.appendChild(node("line",{x1:left,x2:right,y1:y(value),y2:y(value),stroke:i?"#159288":"#b57219","stroke-width":1.6,"stroke-dasharray":i?"2 3":"8 4"}));
  }
  for(const b of domain.band||[]){
    const upper=y(b.high),lower=y(b.low);
    svg.appendChild(node("rect",{x:x(Date.parse(b.start)),y:upper,width:x(Date.parse(b.end))-x(Date.parse(b.start)),height:Math.max(1,lower-upper),fill:"#8794a3",opacity:".32"}));
  }
  for(const s of segments){
    if(s.length===1)svg.appendChild(node("circle",{cx:x(s[0].t),cy:y(s[0].v),r:3.5,class:"product-sample-dot"}));
    else {
      const vertices=s.map(p=>x(p.t).toFixed(2)+","+y(p.v).toFixed(2)).join(" ");
      const baseline=y(Math.min(high,Math.max(low,0)));
      svg.appendChild(node("polygon",{points:vertices+" "+x(s.at(-1).t)+","+baseline+" "+x(s[0].t)+","+baseline,fill:"url(#"+fillId+")","aria-hidden":"true"}));
      svg.appendChild(node("polyline",{points:vertices,class:"product-series-line"}));
    }
  }
  const timeFormat=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",...(last-first>86400000?{day:"2-digit",month:"2-digit"}:{hour:"2-digit",minute:"2-digit"})});
  const fractions=first===last?[.5]:[0,1/3,2/3,1];
  for(const f of fractions)svg.appendChild(node("text",{x:left+(right-left)*f,y:205,"text-anchor":f===0?"start":f===1?"end":"middle",class:"product-axis"},timeFormat.format(new Date(first+(last-first)*f))));
  const cursor=node("line",{y1:top,y2:bottom,class:"product-cursor"});
  const dot=node("circle",{r:4,class:"product-cursor-dot"});
  const label=node("text",{x:right,y:14,"text-anchor":"end",class:"product-chart-label"});
  const tip=node("title");
  svg.appendChild(cursor);svg.appendChild(dot);svg.appendChild(label);svg.appendChild(tip);
  let selected=real.length-1;
  function choose(i,notify=true){selected=Math.max(0,Math.min(real.length-1,i));const p=real[selected],xx=x(p.t),yy=y(p.v);
    svg.dataset.stamp=p.stamp;
    if(notify)domain.onSelect?.(p.t,p.stamp);
    cursor.setAttribute("x1",xx);cursor.setAttribute("x2",xx);dot.setAttribute("cx",xx);dot.setAttribute("cy",yy);
    label.textContent=pretty(p.v,2)+(unit?" "+unit:"")+" · "+time(new Date(p.t).toISOString()).slice(0,-3);
    tip.textContent=time(new Date(p.t).toISOString())+" — "+pretty(p.v,3)+" "+(unit||"");
  }
  svg.showStamp=(stamp,active,exact)=>{
    const idx=real.findIndex(p=>exact?p.stamp===exact:p.t===stamp);
    svg.style.opacity=active===domain.key?"1":".78";
    dot.style.visibility=idx>=0?"visible":"hidden";
    if(idx>=0)choose(idx,false);
    else {cursor.setAttribute("x1",x(stamp));cursor.setAttribute("x2",x(stamp));label.textContent="—";svg.dataset.stamp=new Date(stamp).toISOString();}
  };
  choose(selected,false);
  const interact=e=>{if(!svg.getScreenCTM||!svg.createSVGPoint)return;const matrix=svg.getScreenCTM();if(!matrix)return;
    const p=svg.createSVGPoint();p.x=e.clientX;p.y=e.clientY;
    const xx=p.matrixTransform(matrix.inverse()).x;
    const target=first+Math.max(0,Math.min(1,(xx-left)/(right-left)))*(last-first);
    let lowIndex=0,highIndex=real.length-1;
    while(lowIndex<highIndex){const mid=(lowIndex+highIndex)>>1;if(real[mid].t<target)lowIndex=mid+1;else highIndex=mid;}
    const i=lowIndex>0&&Math.abs(real[lowIndex-1].t-target)<Math.abs(real[lowIndex].t-target)?lowIndex-1:lowIndex;choose(i);
  };
  svg.addEventListener("click",interact);svg.addEventListener("pointermove",e=>{if(e.pointerType==="mouse")interact(e);});
  svg.addEventListener("keydown",e=>{if(["ArrowLeft","ArrowRight","Home","End"].includes(e.key)){e.preventDefault();choose(e.key==="Home"?0:e.key==="End"?real.length-1:selected+(e.key==="ArrowLeft"?-1:1));}});
  window.RakursV7?.fitChart?.(svg);
  return svg;
}
function interactiveChart(points,unit,domain={}){
  const host=element("div","product-chart-interactive"),plot=element("div","product-zoom-plot"),controls=element("div","product-zoom-controls");
  const valid=(points||[]).filter(p=>Number.isFinite(Date.parse(p.observed_at_utc))&&p.value_decimal!=null&&p.value_decimal!==""&&Number.isFinite(Number(p.value_decimal)));
  if(!valid.length)return svgChart(points,unit,domain);
  const times=valid.map(p=>Date.parse(p.observed_at_utc)),first=domain.start??Math.min(...times),last=domain.end??Math.max(...times);
  let start=first,end=last,pinch=null;
  const status=element("span","subtle");
  controls.appendChild(element("span","chart-window-label","Вікно архіву · масштаб і зміщення вибірки"));
  function redraw(){
    const subset=(points||[]).filter(p=>{const t=Date.parse(p.observed_at_utc);return Number.isFinite(t)&&t>=start&&t<=end;});
    const chart=svgChart(subset,unit,{...domain,start,end,zoomButtons:false});
    // Retain the same window-control nodes and handlers when the chart is rebuilt.
    host.appendChild(controls);
    plot.replaceChildren(chart);
    const actions=chart.querySelector?.(".rakurs-chart-actions");
    if(actions)actions.prepend(controls);
    status.textContent=time(new Date(start).toISOString())+" — "+time(new Date(end).toISOString());
  }
  function windowAt(center,width){const extent=last-first;const w=Math.min(extent,Math.max(Math.min(60000,extent),width));start=Math.max(first,Math.min(last-w,center-w/2));end=start+w;redraw();}
  function zoom(f){windowAt((start+end)/2,(end-start)*f);}
  for(const [label,name,action] of [["−","Зменшити масштаб",()=>zoom(2)],["+","Збільшити масштаб",()=>zoom(.5)],["‹","Попередній проміжок",()=>windowAt((start+end)/2-(end-start)*.5,end-start)],["›","Наступний проміжок",()=>windowAt((start+end)/2+(end-start)*.5,end-start)],["Весь інтервал","Відновити весь часовий проміжок",()=>{start=first;end=last;redraw();}]]){
    const btn=element("button","rv7-range rakurs-chart-action",label);btn.type="button";btn.setAttribute("aria-label",name);btn.addEventListener("click",action);controls.appendChild(btn);
  }
  const distance=e=>Math.hypot(e.touches[0].clientX-e.touches[1].clientX,e.touches[0].clientY-e.touches[1].clientY);
  plot.addEventListener("touchstart",e=>{if(e.touches.length===2){pinch={initial:distance(e),last:distance(e)};}},{passive:true});
  plot.addEventListener("touchmove",e=>{if(pinch&&e.touches.length===2){if(e.cancelable)e.preventDefault();pinch.last=distance(e);}},{passive:false});
  plot.addEventListener("touchend",()=>{if(pinch){const f=pinch.initial/Math.max(1,pinch.last);pinch=null;if(Math.abs(f-1)>.08)zoom(f);}});
  plot.addEventListener("touchcancel",()=>{pinch=null;});
  add(host,plot,controls,status);redraw();return host;
}
function displayDeviceKey(value) {
  const key = String(value || "");
  if (key === "deye_inverter_1" || key.endsWith("_parallel_1")) return "Deye №1";
  if (key === "deye_inverter_2" || key.endsWith("_parallel_2")) return "Deye №2";
  return key || "—";
}
function normalizedTwinDevices(raw) {
  // Legacy API versions omitted slot_no; never label both choices Deye №1.
  const devices = Array.isArray(raw) ? raw : [];
  const assigned = new Set();
  return devices.map((device, index) => {
    const reported = Number(device.slot_no);
    let slot = Number.isInteger(reported) && reported > 0 &&
      !assigned.has(reported) ? reported : null;
    if (slot === null) {
      slot = [1, 2].find(candidate => !assigned.has(candidate)) || index + 1;
    }
    assigned.add(slot);
    return {...device, slot_no: slot};
  });
}
function deviceLabel(device, index = 0) {
  const slot = Number(device.slot_no || index + 1);
  return "Deye №" + (Number.isInteger(slot) && slot > 0 ? slot : index + 1);
}
function deviceReading(values, key) {
  const item = values?.[key];
  return item && item.value_decimal !== null && item.value_decimal !== undefined && item.value_decimal !== "" ?
    pretty(Number(item.value_decimal), 2) + " " + (item.unit || "") : "—";
}
function storedDeviceNote(reading) {
  return reading?.observed_at_utc ?
    "Останній запис: " + time(reading.observed_at_utc) : "Записів немає";
}
async function fetchInitialStatus() {
  const initial=bootStatus;
  bootStatus=null;
  return initial||await api("/status");
}
async function fetchRegisteredProfile() {
  // Reuse initial registration metadata once; later navigations read afresh.
  // No persistent cache of registration or telemetry.
  const initial=bootPair;
  bootPair=null;
  return initial||await api("/parallel");
}
async function fetchParallelDevices(cycle,pairedRequested=state.route==="overview",siteRequested=false) {
  // A failed boot registration must not permanently disable the paired API.
  let profile=null;
  if(!snapshotSupported){
    profile=await fetchRegisteredProfile();
    if(!current(cycle))return null;
    snapshotSupported=profile?.snapshot_api===1;
  }
  // A snapshot is a single fresh read, not a client-side telemetry cache.
  if(snapshotSupported){
    try{
      const snap=await api("/parallel/snapshot"+(pairedRequested?"?paired=1&mppt=1&generator=1&diagnostics=1"+(siteRequested?"&site=1":""):""));
      if(!current(cycle))return null;
      if(snap.snapshot_api!==1||!Array.isArray(snap.devices))throw Error("Invalid snapshot");
      return normalizedTwinDevices(snap.devices).map(d=>({...d,values:d.values||{},
        ...(pairedRequested?{paired_snapshot:snap.paired_snapshot??null}:{}),
        ...(siteRequested?{site_measurement:snap.paired_snapshot?.state==="available"&&snap.paired_snapshot?.wire_verified===true&&snap.site_measurement?.batch_id===snap.paired_snapshot.batch_id?snap.site_measurement:null}:{}),
        telemetry_error:!!d.telemetry_error}));
    }catch(error){
      if(!current(cycle))return null;
      // Preserve per-device isolation if the batch endpoint fails.
    }
  }
  profile=profile||await fetchRegisteredProfile();
  if (!current(cycle)) return null;
  const devices = normalizedTwinDevices(profile.devices);
  const responses = await Promise.allSettled(devices.map(d =>
    api("/parallel/latest?device=" + encodeURIComponent(d.device_key)+(pairedRequested?"&mppt=1&generator=1":""))));
  if (!current(cycle)) return null;
  return devices.map((d, i) => ({
    ...d, slot_no: d.slot_no,
    ...(pairedRequested?{paired_snapshot:null}:{}),
    values: responses[i].status === "fulfilled" ? (responses[i].value.values || {}) : {},
    telemetry_error: responses[i].status !== "fulfilled",
  }));
}
async function renderTwinSummary(cycle,preloadedDevices=null) {
  let devices=preloadedDevices;
  if (!Array.isArray(devices)) {
    try {devices=await fetchParallelDevices(cycle);} catch(_error){return;}
  }
  if (!current(cycle) || !devices?.length) return;
  if (state.selectedDeviceKey) {
    const selected = devices.find(d => d.device_key === state.selectedDeviceKey);
    if (selected) state.selectedSlotNo = selected.slot_no;
  }
  section("Два інвертори Deye", "Показники кожного інвертора з MySQL");
  const grid = element("div", "parallel-home-grid");
  main.appendChild(grid);
  for (const [i, device] of devices.entries()) {
    const card = element("article", "parallel-device parallel-home-device");
    const head = element("div", "parallel-device-head");
    add(head, element("strong", "parallel-device-name", deviceLabel(device, i)),
      element("span", "parallel-state", device.telemetry_error?"Недоступно":"Архів"));
    card.appendChild(head);
    card.appendChild(element("p", "parallel-device-model",
      device.model || "SUN-20K-SG05LP3-EU-SM2"));
    const metrics = element("div", "parallel-metric-list");
    for (const [key, label] of [
      ["pv_power", "PV"], ["battery_power", "АКБ"], ["battery_soc", "SOC"]
    ]) {
      const tile = element("div", "parallel-reading");
      add(tile, element("small", "", label),
        element("strong", "", deviceReading(device.values, key)),
        element("span", "", storedDeviceNote(device.values[key])));
      metrics.appendChild(tile);
    }
    card.appendChild(metrics);
    const select = element("button", "parallel-open-link",
      "Показати Deye №" + device.slot_no + " на головній");
    select.type = "button";
    select.setAttribute("aria-pressed", String(
      state.selectedDeviceKey === device.device_key ||
      (!state.selectedDeviceKey && device.slot_no === 1)));
    select.addEventListener("click", () => {
      if (state.selectedDeviceKey === device.device_key) return;
      state.selectedDeviceKey = device.device_key;
      state.selectedSlotNo = device.slot_no;
      try { if (typeof localStorage !== "undefined")
        localStorage.setItem("rakurs.selectedDeye",device.device_key);
      } catch (_error) {}
      render();
    });
    card.appendChild(select);
    const link = element("a", "parallel-open-link", "Усі показники інверторів");
    link.href = "#/parallel";
    card.appendChild(link);
    grid.appendChild(card);
  }
}
// Fixed, same-origin chunks. One in-flight promise per module, retriable on failure.
const routeModules=new Map();
const archiveRanges=Object.freeze({get analysis(){return analysisRange;},get overview(){return overviewRange;},takeFocus(){const focus=archiveFocus;archiveFocus=null;return focus;}});
const routeModuleSpecs=Object.freeze({
  trends:{file:"rakurs-trend-routes.js",global:"RakursTrendRoutes",dependencies:()=>({main,state,api,current,addStatusMessage,section,element,add,clear,time,number,pretty,createEmpty,settingsField,localValue,parseKyiv,setRange,rangeQuery,rangeEditor,openArchivePoint,renderTrendDeck,renderEnergyProfile,multiDeviceChart,deviceLabel,fetchParallelDevices,render,ranges:archiveRanges,readSiteHistory,readTrendAligned})},
  parallel:{file:"rakurs-parallel-routes.js",global:"RakursParallelRoutes",dependencies:()=>({main,state,api,current,addStatusMessage,section,element,add,time,number,pretty,createEmpty,localValue,productCharts,sharedCursor,makeProductChart,openArchivePoint,deviceLabel,deviceReading,storedDeviceNote,fetchParallelDevices,ranges:archiveRanges})},
  equipment:{file:"rakurs-equipment-routes.js",global:"RakursEquipmentRoutes",dependencies:()=>({main,state,api,current,addStatusMessage,section,panel,element,add,clear,pretty,time,number,createEmpty,message,groupItems,verifiedKeys,reading,fetchParallelDevices,settingsField,localValue,parseKyiv,setRange,rangeQuery,sharedCursor,sharedDay,chooseDay,openArchivePoint,productCharts,makeProductChart,multiDeviceChart,svgChart,interactiveChart,ranges:archiveRanges,readSystemHistory})},
  archive:{file:"rakurs-archive-routes.js",global:"RakursArchiveRoutes",dependencies:()=>({main,state,api,current,addStatusMessage,section,panel,element,add,clear,pretty,time,createEmpty,fetchParallelDevices,deviceLabel,settingsField,localValue,parseKyiv,setRange,rangeQuery,rangeEditor,sharedCursor,productCharts,makeProductChart,interactiveChart,ranges:archiveRanges})},
  registers:{file:"rakurs-register-routes.js",global:"RakursRegisterRoutes",dependencies:()=>({main,state,api,current,addStatusMessage,section,panel,element,add,clear,pretty,time,createEmpty})},
  events:{file:"rakurs-event-routes.js",global:"RakursEventRoutes",dependencies:()=>({main,state,api,current,section,panel,element,add,clear,pretty,time,createEmpty,fetchParallelDevices,deviceLabel,settingsField,openArchivePoint,svgChart,displayDeviceKey,normalizedTwinDevices,fetchRegisteredProfile})},
  system:{file:"rakurs-system-routes.js",global:"RakursSystemRoutes",dependencies:()=>({main,state,api,current,addStatusMessage,section,panel,element,add,time,createEmpty,displayDeviceKey,deviceLabel,settingsField,message,fetchInitialStatus})}
});
function loadRouteModule(key){
  if(routeModules.has(key))return routeModules.get(key);
  const spec=routeModuleSpecs[key];
  if(!spec)return Promise.reject(Error("Unknown route module"));
  const promise=new Promise((resolve,reject)=>{
    const ready=()=>{
      try{
        if(typeof window[spec.global]?.create!=="function")throw Error("Route module unavailable");
        resolve(window[spec.global].create(spec.dependencies()));
      }catch(error){reject(error);}
    };
    if(window[spec.global]){ready();return;}
    const script=document.createElement("script");
    const version=key==="registers"?"git-aa84ce8dbf56b5c4":key==="trends"?"git-20648186b56a91e6":key==="events"?"git-106b499edf25adf5":key==="system"?"git-c4c1468dc671ff53":key==="archive"?"git-a8c79122a4738976":key==="equipment"?"git-f2fed7dfd10a867d":key==="parallel"?"git-0ccc140518934faa":"rakurs-energy-monitor-20261129-54"+(key==="equipment"?"-r25":key==="parallel"?"-r14":"");
    script.src="/static/"+spec.file+"?v="+version;
    script.onload=()=>{script.remove();ready();};
    script.onerror=()=>{script.remove();reject(Error("Route module load failed"));};
    document.head.appendChild(script);
  }).catch(error=>{routeModules.delete(key);throw error;});
  routeModules.set(key,promise);return promise;
}
async function renderLazyRoute(cycle,key,name,...args){
  const loading=element("p","subtle","Завантаження розділу…");
  loading.setAttribute("role","status");main.appendChild(loading);
  try{
    let routes;
    try{routes=await loadRouteModule(key);}
    catch(error){if(!current(cycle))return;routes=await loadRouteModule(key);}
    if(!current(cycle))return;
    clear(main);
    await routes[name](cycle,...args);
  }catch(_error){
    if(!current(cycle))return;
    clear(main);
    main.appendChild(createEmpty("Розділ недоступний","Не вдалося завантажити або відобразити модуль. Повторіть оновлення."));
  }
}
async function renderModbus(cycle){return renderLazyRoute(cycle,"registers","renderModbus");}
async function renderRegisterReference(cycle){return renderLazyRoute(cycle,"registers","renderRegisterReference");}
async function renderEvents(cycle){return renderLazyRoute(cycle,"events","renderEvents");}
async function renderSystem(cycle){return renderLazyRoute(cycle,"system","renderSystem");}
async function renderSettings(cycle){return renderLazyRoute(cycle,"system","renderSettings");}
async function renderHistory(cycle,archived){return renderLazyRoute(cycle,"archive","renderHistory",archived);}
async function renderArchive(cycle){return renderLazyRoute(cycle,"archive","renderArchive");}
async function renderTrends(cycle){return renderLazyRoute(cycle,"trends","renderTrends");}
async function renderParallel(cycle){return renderLazyRoute(cycle,"parallel","renderParallel");}
async function renderGroup(groups,title,cycle){return renderLazyRoute(cycle,"equipment","renderGroup",groups,title);}
// Second block on the same page: the lazy wrapper would clear the first one.
async function renderGroupAppended(groups,title,cycle){const routes=await loadRouteModule("equipment");if(!current(cycle))return;await routes.renderGroup(cycle,groups,title);}

function settingsField(form, label, value, kind = "text", choices = []) {
  const wrap=element("label","settings-field");
  wrap.appendChild(element("span","",label));
  let control;
  if(kind==="select") {
    control=element("select","");
    for(const [v,title] of choices) {
      const item=element("option","",title);
      item.value=String(v);
      if(String(v)===String(value??"")) item.selected=true;
      control.appendChild(item);
    }
    control.value=String(value??"");
  } else {
    control=element("input","");
    control.type=kind;
    if(kind==="checkbox") control.checked=Boolean(value);
    else control.value=value==null?"":String(value);
  }
  wrap.appendChild(control);
  form.appendChild(wrap);
  return control;
}

async function render() {
  const cycle = ++state.cycle;
  state.renderBusyCycle=cycle;
  try { await renderRoute(cycle); }
  finally { if(state.renderBusyCycle===cycle)state.renderBusyCycle=null; }
}
function disposeRouteViews(){
  window.RakursV7?.disposeAll?.();
  energyProfileObserver?.disconnect();energyProfileObserver=null;
  overviewWeatherObserver?.disconnect();overviewWeatherObserver=null;
  if(overviewWeatherExpiry!==null){clearTimeout(overviewWeatherExpiry);overviewWeatherExpiry=null;}
  productCharts()?.disposeAll?.();
}
async function renderRoute(cycle) {
  abortObsoleteReads(cycle);
  const previousRoute=state.route;
  state.route = activeRoute();
  // Release the previous view before awaiting the next route's preflight.
  // Otherwise its chart/playback callbacks can create requests in the new cycle.
  disposeRouteViews();
  if(previousRoute!==state.route){
    clear(main);
    const pending=element("p","subtle","Завантаження розділу…");
    pending.setAttribute("role","status");main.appendChild(pending);
  }
  const minuteForm=document.getElementById("archive-minute-form"),minuteInput=minuteForm?.querySelector?.("input");
  if(minuteInput){minuteForm.hidden=true;minuteForm.onsubmit=null;minuteInput.oninput=null;minuteInput.setCustomValidity("");const result=minuteForm.querySelector("output");if(result)result.textContent="";}
  if(document.body?.setAttribute)document.body.setAttribute("data-route",state.route);
  buildNav();
  const picker=document.getElementById("device-select");
  const deviceContext=document.getElementById("device-context");
  if(deviceContext)deviceContext.hidden=!localDeviceRoute(state.route)||state.route==="inverter"||!picker||picker.hidden;
  if(picker && picker.childNodes && picker.childNodes.length){
    picker.value=state.selectedDeviceKey || picker.childNodes[0].value;
  }
  document.getElementById("view-title").textContent = views.find(v => v[0] === state.route)[1];
  let primedValues = null;
  let preparedV7Devices = null, preparedTopology = null;
  let v7PreflightFailed = false;
  const v7Overview = state.route === "overview" &&
    Boolean(window.RakursV7 && window.RakursV7.enabled());
  if(state.route==="overview"&&!v7Overview&&document.body?.getAttribute?.("data-interface")==="rakurs"){
    restoreServerReadings();
    message("Огляд тимчасово недоступний","Збережені серверні показники залишено. Оновіть сторінку.",true);
    return;
  }
  // Full application toolbar becomes compact only for the V7 overview.
  // Other routes and V6 retain their original presentation.
  if (typeof document.body?.classList?.toggle === "function")
    document.body.classList.toggle("rakurs-v7-overview",v7Overview);
  // Recover missing boot metadata on internal navigation, not only on F5.
  if(!state.catalog||!state.signalsRead){
    const reads=await Promise.allSettled([
      state.catalog?Promise.resolve(state.catalog):api("/catalog"),
      state.signalsRead?Promise.resolve({signals:state.verified}):api("/signals")
    ]);
    if(!current(cycle))return;
    if(reads[0].status==="fulfilled")state.catalog=reads[0].value;
    if(reads[1].status==="fulfilled"){state.verified=reads[1].value.signals||[];state.signalsRead=true;}
  }
  if (v7Overview) {
    // Topology is required for the installed MPPT inventory but independent
    // of the telemetry/status read. Start all three before awaiting any.
    preparedTopology=readOverviewTopology();
    const statusRead=bootStatus?Promise.resolve(bootStatus):api("/status").catch(()=>null);
    try { preparedV7Devices = await fetchParallelDevices(cycle); }
    catch (_error) { v7PreflightFailed = true; }
    const routeStatus=await statusRead;
    if (!current(cycle)) return;
    if(routeStatus)state.status=routeStatus;
    updateConnection(routeStatus!==null);
    if (!preparedV7Devices || preparedV7Devices.length === 0 ||
        preparedV7Devices.every(device => device.telemetry_error === true)) {
      v7PreflightFailed = true;
    }
    if (v7PreflightFailed && SSR_PRESENT && !state.selectedDeviceKey) {
      // The server-rendered MySQL readings are trusted more than a failed
      // twin API. Never wipe them or misattribute a single-inverter reading.
      if (window.RakursV7?.disposeAll) window.RakursV7.disposeAll();
      if (typeof document.body?.classList?.remove === "function")
        document.body.classList.remove("rakurs-v7-overview");
      restoreServerReadings();
      message("Огляд тимчасово недоступний",
        "Не вдалося підтвердити читання двох Deye. Збережено серверні показники MySQL.", true);
      return;
    }
    preparedV7Devices = preparedV7Devices || [];
    state.overviewSignature=overviewSignature(preparedV7Devices,state.status);
    // V7 consumes only device-scoped parallel endpoints, not legacy /latest.
    primedValues = {};
  }
  if (state.route === "overview" && SSR_PRESENT && !state.selectedDeviceKey &&
      !(window.RakursV7 && window.RakursV7.enabled())) {
    // This is the key guard: a failed/stale client API must not replace the
    // successful server-rendered database values with placeholders.
    const keys = ["pv_power", "load_power", "grid_power", "battery_soc",
      "battery_power", "inverter_temperature", "pv_energy_today", "load_energy_today"];
    try {
      const latest = await api("/latest?keys=" + encodeURIComponent(keys.join(",")));
      if (!current(cycle)) return;
      const values = latest.values || {};
      const critical = ["pv_power", "load_power", "battery_soc"];
      if (!critical.every(key => values[key] && values[key].value_decimal !== null)) {
        // Preserve server-rendered readings, and do not switch the page to —.
        restoreServerReadings();
        console.warn("Rakurs: keeping original MySQL readings; client API incomplete");
        // The independent twin archive is not dependent on the legacy single
        // inverter SSR values. Keep existing SSR and append twin cards only
        // when the two inverter data endpoints respond.
        if (!state.twinFallbackCycle || state.twinFallbackCycle !== cycle) {
          state.twinFallbackCycle = cycle;
          await renderTwinSummary(cycle);
        }
        return;
      }
      primedValues = values;
      // Database quality labels do not suppress existing values.
    } catch (_error) {
      if (current(cycle)) {
        restoreServerReadings();
        console.warn("Rakurs: keeping original MySQL readings; client API failed");
        state.twinFallbackCycle = cycle;
        await renderTwinSummary(cycle);
      }
      return;
    }
  }
  if (!current(cycle)) return;
  state.twinFallbackCycle = null;
  clear(main);
  switch (state.route) {
    case "overview":
      await renderOverview(cycle, primedValues, preparedV7Devices, preparedTopology);
      if (v7Overview && v7PreflightFailed && current(cycle))
        message("Дані двох Deye недоступні",
          "Не вдалося прочитати MySQL через API. Показники не підмінено.", true);
      break;
    case "pv": await renderGroup(["pv"], "Сонячна генерація", cycle); break;
    case "battery": await renderGroup(
      ["battery", "bms"].concat(Array.from({length: 20}, (_, i) => "bms_module_" + (i + 1))),
      "Акумулятор і BMS", cycle); break;
    case "grid": await renderGroup(["grid"], "Електромережа", cycle); break;
    case "load": await renderGroup(["load"], "Навантаження", cycle); break;
    case "inverter": {
      // Both inverters on one page: one block per Deye, each pinned to its own device. The generator is a system-wide sum, shown once.
      const keep={key:state.selectedDeviceKey,slot:state.selectedSlotNo};
      const devices=await fetchParallelDevices(cycle).catch(()=>[]);
      if(!current(cycle))break;
      const keys=new Map(devices.filter(d=>[1,2].includes(Number(d.slot_no))&&d.device_key).map(d=>[Number(d.slot_no),d.device_key]));
      if(!keys.size){await renderGroup(["inverter","output","generator"],"Інвертор і генератор",cycle);break;}
      try{
        let first=true;
        for(const [slot,key] of [...keys].sort((x,y)=>x[0]-y[0])){
          if(!current(cycle))break;
          state.selectedDeviceKey=key;state.selectedSlotNo=slot;
          await (first?renderGroup:renderGroupAppended)(first?["inverter","output","generator"]:["inverter","output"],"Інвертор і генератор",cycle);first=false;
        }
      }finally{state.selectedDeviceKey=keep.key;state.selectedSlotNo=keep.slot;}
      break;
    }
    case "parallel": await renderParallel(cycle); break;
    case "trends": await renderTrends(cycle); break;
    case "history": await renderHistory(cycle, false); break;
    case "events": await renderEvents(cycle); break;
    case "archive": await renderArchive(cycle); break;
    case "modbus": await renderModbus(cycle); break;
    case "registers": await renderRegisterReference(cycle); break;
    case "system": await renderSystem(cycle); break;
    case "settings": await renderSettings(cycle); break;
    case "jsonl-review": await renderLazyRoute(cycle,"system","renderJsonlReview"); break;
  }
}
function overviewSignature(devices,status){
  const model=window.RakursV7Model;
  const snap=model?.snapshot?.({devices:devices||[],status});
  const dataState=snap?.data_state??null;
  const paired=snap?.paired_mode?model.pairedBalance(snap):null;
  return JSON.stringify([dataState,paired,status?.collector?.enabled,status?.collector_active,status?.physical_topology_verified,status?.register_semantics_verified,(devices||[]).map(d=>[d.device_key,d.slot_no,d.telemetry_error,Object.entries(d.values||{}).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>[k,v.value_decimal,v.unit,v.observed_at_utc,v.quality,v.sign_verified,v.register_verified])])]);
}
async function refreshOverviewInPlace(){
  const cycle=state.cycle;
  if(state.renderBusyCycle===cycle||state.autoBusyCycle===cycle||state.route!=="overview"||document.hidden||!window.RakursV7?.canAutoRefresh?.())return;
  state.autoBusyCycle=cycle;
  try{
    const results=await Promise.allSettled([fetchParallelDevices(cycle),api("/status")]);
    if(!current(cycle))return;
    const devices=results[0].status==="fulfilled"?results[0].value:null;
    const nextStatus=results[1].status==="fulfilled"?results[1].value:null;
    if(nextStatus)state.status=nextStatus;
    updateConnection(nextStatus!==null);
    if(!nextStatus||!devices?.length||devices.some(d=>d.telemetry_error)||!window.RakursV7.canAutoRefresh())return;
    const signature=overviewSignature(devices,nextStatus);
    if(signature!==state.overviewSignature){
      // Commit the signature only after the view has actually accepted the update.
      // Freshness can change even when counter values and timestamps have not.
      const host=main.querySelector(".v7-host");
      if(host&&window.RakursV7.updateDevices(host,devices,nextStatus))state.overviewSignature=signature;
    }
  }catch(_error){/* Keep last successfully displayed readings. */}
  finally{if(state.autoBusyCycle===cycle)state.autoBusyCycle=null;}
}
async function refreshSystemMetadata(){
  const cycle=state.cycle;
  const results=await Promise.allSettled([api("/status"),api("/signals"),api("/catalog")]);
  if(!current(cycle))return false;
  if(results[0].status==="fulfilled")state.status=results[0].value;
  if(results[1].status==="fulfilled"){state.verified=results[1].value.signals||[];state.signalsRead=true;}
  if(results[2].status==="fulfilled")state.catalog=results[2].value;
  updateConnection(results[0].status==="fulfilled");
  return true;
}
async function boot() {
  // Start fetching the selected chart module alongside boot metadata.
  if(activeRoute()==="trends")loadRouteModule("trends").catch(()=>{});
  // Load the database status before rendering all views.
  const results = await Promise.allSettled([
    api("/catalog"), api("/status"), api("/signals"), api("/auth"), api("/parallel")
  ]);
  state.catalog = results[0].status === "fulfilled" ? results[0].value : null;
  state.status = results[1].status === "fulfilled" ? results[1].value : null;
  state.signalsRead=results[2].status==="fulfilled";
  state.verified = state.signalsRead ? results[2].value.signals||[] : [];
  // One operational MySQL view; show every stored measurement.

  // Styling and data selection use the same operational mode.
  updateConnection(state.status !== null);
  if (results[3].status === "fulfilled") {
    const auth=results[3].value;
    state.role=auth.role || "viewer";state.csrf=auth.csrf || null;
    createLogout(auth);
  }
  const profile=results[4].status==="fulfilled"?results[4].value:null;
  snapshotSupported=profile?.snapshot_api===1;
  // Only the first render can reuse the registration metadata already read by boot.
  bootPair=profile;
  bootStatus=state.status;
  const pair=normalizedTwinDevices(profile?.devices||[]);
  try {
    const stored=typeof localStorage !== "undefined" ?
      localStorage.getItem("rakurs.selectedDeye") : null;
    const found=(pair||[]).find(x=>x.device_key===stored);
    if(found){state.selectedDeviceKey=stored;state.selectedSlotNo=found.slot_no;}
  }catch(_error){}
  const choice=document.getElementById("device-select");
  if(choice && (pair||[]).length) {
    clear(choice);
    for(const d of pair) {
      const option=element("option","",deviceLabel(d));
      option.value=d.device_key;
      choice.appendChild(option);
    }
    choice.value=state.selectedDeviceKey || pair[0].device_key;
    choice.hidden=(pair||[]).length<2;
    choice.addEventListener("change",()=>{
      const picked=pair.find(d=>d.device_key===choice.value);
      if(!picked)return;
      state.selectedDeviceKey=picked.device_key;
      state.selectedSlotNo=picked.slot_no;
      try {if(typeof localStorage!=="undefined")
        localStorage.setItem("rakurs.selectedDeye",picked.device_key);
      } catch(_error) {}
      if(state.route==="overview" && main.querySelector(".v7-host"))return;
      render();
    });
  }
  const refresh=document.getElementById("refresh-data");
  if(refresh){
    refresh.addEventListener("click",async()=>{
      if(refresh.disabled)return;
      refresh.disabled=true;
      refresh.textContent="◌ Оновлення…";
      try{if(await refreshSystemMetadata())await render();}
      finally{
        refresh.disabled=false;
        refresh.textContent="↻ Оновити";
      }
    });
  }
  // A fragment navigation can arrive while login metadata is in flight.
  // Only start a route cycle once boot has installed its results. render()
  // reads the latest hash, so no intermediate route needs to be replayed.
  metadataReady=true;
  await render();
  bootPair=null;
  bootStatus=null;
  async function refreshConnectionStatus(){
    const cycle=state.cycle;
    if(state.renderBusyCycle===cycle||state.autoBusyCycle===cycle||state.route==="overview"||document.hidden)return;
    state.autoBusyCycle=cycle;
    try{const nextStatus=await api("/status");if(!current(cycle))return;if(nextStatus)state.status=nextStatus;updateConnection(nextStatus!==null);}
    catch(_error){if(current(cycle))updateConnection(false);}
    finally{if(state.autoBusyCycle===cycle)state.autoBusyCycle=null;}
  }
  if(typeof window.setInterval==="function")window.setInterval(()=>{refreshOverviewInPlace();refreshConnectionStatus();},30000);
}
window.addEventListener("hashchange", () => { window.scrollTo?.(0,0); if(metadataReady)return render(); });
// Restoring browser visibility refreshes live Overview without resetting the
// selected archive cursor, range, open controls or any other route's form.
document.addEventListener?.("visibilitychange",()=>{if(metadataReady&&!document.hidden)refreshOverviewInPlace();});
// Name the requested page while metadata loads, instead of the static
// "Огляд" heading from the template.
{const requested=String(window.location?.hash||"").match(/^#\/([\w-]+)/)?.[1],known=views.find(v=>v[0]===requested),heading=document.getElementById?.("view-title");if(known&&heading)heading.textContent=known[1];}
boot();
// An installable, network-only shell; never store authenticated telemetry.
if(typeof navigator!=="undefined"&&navigator.serviceWorker&&window.isSecureContext){navigator.serviceWorker.register("/static/rakurs-sw.js",{scope:"/"}).catch(()=>{});}


