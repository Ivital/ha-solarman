"use strict";
// Run the actual clarity JavaScript with a small DOM simulator; no MySQL/network.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const root = path.join(__dirname, "../deploy/rakurs/standalone");
const js = fs.readFileSync(path.join(root, "static/app-parallel-twin-20261125.js"), "utf8");
// Derive the expected cache key independently from the actual route module bytes.
function routeVersion(name) {
  const bytes = fs.readFileSync(path.join(root, "static", name));
  return "git-" + crypto.createHash("sha1").update("blob " + bytes.length + "\0").update(bytes).digest("hex").slice(0,16);
}
const equipmentVersion = routeVersion("rakurs-equipment-routes.js");
const systemVersion = routeVersion("rakurs-system-routes.js");
const registerVersion = routeVersion("rakurs-register-routes.js");
const css = fs.readFileSync(path.join(root, "static/clarity-ui-20261124.css"), "utf8");
const chartCss = fs.readFileSync(path.join(root, "static/parallel-twin-20261125.css"), "utf8");
const html = fs.readFileSync(path.join(root, "templates/index.html"), "utf8");
const reference = JSON.parse(fs.readFileSync(path.join(root, "static/register-reference-v1053.json"), "utf8"));
const colorCss = fs.readFileSync(path.join(root, "static/rakurs-color-20261125.css"), "utf8");
const pagesCss = fs.readFileSync(path.join(root, "static/rakurs-pages-20261126.css"), "utf8");
const pageTheme = fs.readFileSync(path.join(root, "static/rakurs-page-theme-20261126.js"), "utf8");
const loginHtml = fs.readFileSync(path.join(root, "templates/login.html"), "utf8");
const deyeHtml = fs.readFileSync(path.join(root, "templates/deye_server.html"), "utf8");

class Node {
  constructor(tag) {
    this.tagName = tag;
    this.childNodes = [];
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.value = "";
    this.textContent = "";
    this.hidden = false;
    this.className = "";
    this.ssr = false;
    this.namespaceURI = "http://www.w3.org/2000/svg";
    this.listeners = {};
    this.classList = {add() {}};
  }
  appendChild(child) { this.childNodes.push(child); return child; }
  insertBefore(child, reference) { const i=this.childNodes.indexOf(reference); if(i<0)throw new Error('Reference is not a child'); this.childNodes.splice(i,0,child); return child; }
  append(...children) { this.childNodes.push(...children); }
  prepend(...children) { this.childNodes.unshift(...children); }
  replaceChildren(...children) { this.childNodes = children; }
  cloneNode(deep) {
    const n = new Node(this.tagName);
    n.textContent = this.textContent;
    n.ssr = this.ssr;
    n.className = this.className;
    n.attributes = {...this.attributes};
    if (deep) n.childNodes = this.childNodes.map(x => x.cloneNode(true));
    return n;
  }
  setAttribute(key, val) { this.attributes[key] = String(val); }
  addEventListener(key, fn) { this.listeners[key] = fn; }
  querySelector(selector) {
    if (selector.includes('Показники Deye з бази даних')) {
      return descendants(this).find(x => x.ssr) || null;
    }
    return null;
  }
}
function descendants(node) {
  return [node, ...node.childNodes.flatMap(child => descendants(child))];
}
function byClass(node, className) {
  return descendants(node).filter(x => (x.className || "").split(/\s+/).includes(className));
}
const measurements = {
  pv_power: [5.1, "кВт"], load_power: [6.4, "кВт"],
  battery_soc: [72, "%"], grid_power: [0, "кВт"],
  battery_power: [1.3, "кВт"], inverter_temperature: [37.6, "°C"],
  pv_energy_today: [21.4, "кВт·год"], load_energy_today: [34.3, "кВт·год"]
};
const latest = Object.fromEntries(Object.entries(measurements).map(([k, [v, unit]]) => [
  k, {value_decimal: String(v), unit, quality: "simulated",
    observed_at_utc: "2026-11-24T17:53:54Z"}
]));
const history = Array.from({length: 30}, (_, i) => ({
  value_decimal: String(i % 10 + 1),
  observed_at_utc: "2026-11-23T" + String(i % 24).padStart(2, "0") + ":00:00Z",
  quality: "simulated"
}));
const fields = Array.from({length: 160}, (_, i) => ({
  field_key: "reg_" + i, field_name: "Input " + i, group_name: "Power",
  registers_json: JSON.stringify([i]), value_decimal: String(i + 1),
  value_text: null, unit: "W", quality: "generated"
}));
function prepare(mode = "seeded", options = {}) {
  const main = new Node("main");
  main.dataset.initialMode = "real";
  const ssr = new Node("div");
  ssr.ssr = true;
  ssr.textContent = "5.1 6.4 72";
  main.childNodes = [ssr];
  const nav = new Node("nav");
  const elements = {
    content: main, nav, connection: new Node("span"),
    updated: new Node("span"), "view-title": new Node("h1"),
    "mode-indicator": new Node("span"),
    "device-select": new Node("select"),
    "theme-toggle": new Node("button"),
    "refresh-data": new Node("button")
  };
  const body = new Node("body");
  const storage = new Map();
  const localStorage = {
    getItem: key => storage.has(key) ? storage.get(key) : null,
    setItem: (key, value) => storage.set(key, String(value))
  };
  const actions = new Node("div");
  const doc = {
    getElementById: key => elements[key] || null,
    querySelector: selector => selector === ".top-actions" ? actions : null,
    createElement: tag => new Node(tag),
    createElementNS: (_uri, tag) => new Node(tag),
    createTextNode: value => {
      const n = new Node("text"); n.textContent = value; return n;
    },
    body,
  };
  const loc = {pathname: "/", search: "", hash: "#/overview"};
  const events = {};
  const fetchCalls = [];
  const slotKeys = mode === "two" ?
    ["inverter_1", "inverter_2"] :
    ["sim_deye20k_parallel_1", "sim_deye20k_parallel_2"];
  const active = ["two", "seeded", "partial-seeded", "single", "admin"].includes(mode);
  const stored = active ? slotKeys.map((device_key, i) =>
    (mode === "seeded"
      ? {device_key, model:"SUN-20K-SG05LP3-EU-SM2"}
      : {device_key, slot_no:i + 1, model:"SUN-20K-SG05LP3-EU-SM2"})) : [];
  async function fetch(url, options = {}) {
    fetchCalls.push(url);
    if (url.includes("/static/register-reference-v1053.json")) return {ok:true,json:async()=>reference};
    if (mode === "fail") throw Error("Unreachable");
    if ((mode === "partial" || mode === "partial-seeded") &&
        url.includes("/latest?") && !url.includes("/parallel/"))
      return {ok:true, json:async () => ({values: {pv_power:latest.pv_power}})};
    const query=new URLSearchParams(url.split("?")[1]);
    if(url.includes("/history/range?")&&query.get("net")==="1"){
      assert(!query.has("device"),"Common history must not use a device selector");
      const lo=Date.parse(query.get("start")),hi=Date.parse(query.get("end"));
      assert(Number.isFinite(lo)&&hi>lo&&hi-lo<86400000+300000,"Bounded common history window");
      const buckets=[];
      const missing=mode==="no-recent-history";
      assert.equal(query.get("grid"),"utc5");
      for(let t=lo;t<hi;){
        const end=Math.min((Math.floor(t/300000)+1)*300000,hi),seconds=(end-t)/1000;
        buckets.push({start:new Date(t).toISOString(),end:new Date(end).toISOString(),
          state:missing?"missing":"full",covered_seconds:missing?0:seconds,expected_seconds:seconds,
          channels:Object.fromEntries(Object.entries({pv:5.1,load:6.4,battery:1.3,grid:0})
            .map(([k,v])=>[k,{mean_kw:missing?null:v}])),aligned_values:{pv1:missing?null:2.5,pv2:missing?null:2.6,soc:missing?null:72,"soc-other":missing?null:73}});
        t=end;
      }
      return {ok:true,json:async()=>({scope:"common_eight_stream_history",history_grid:"utc5_clipped_v1",
        method:"common_covered_linear_segments_signed_sum_before_direction_split_bracket_v2",
        estimated:true,aggregation_verified:false,physical_loss_verified:false,
        resolution:"common_bucket_mean",bucket_seconds:300,source_signature:"a".repeat(64),aligned_axis:"interval_midpoint_utc_v1",soc_method:"bounded_interval_mean",aligned_channels:["pv1","pv2","pv","load","battery","grid","soc","soc-other"],
        state:missing?"unavailable":"estimated",first:new Date(lo).toISOString(),
        last:new Date(hi).toISOString(),buckets})};
    }
    const data =
      url.includes("/catalog") ?
        {groups:{pv:[{key:"pv_power",label:"PV power"}]},all_metric_count:316}
      : url.includes("/status") ?
        {mode:"real",displayed_signals:316,registered_devices:2,
         has_real_samples:true,has_stored_samples:true,stored_signal_count:316,
         stored_samples_provenance_verified:false,live_telemetry_ready:false,collector_active:false}
      : url.includes("/signals") ?
        {signals:[{signal_key:"pv_power",label_uk:"PV power",unit:"кВт"}]}
      : url.includes("/auth") ? mode === "admin" ? {authenticated:true,username:"admin",role:"admin",csrf:"token"} : {authenticated:false}
      : url.includes("/parallel/latest?") ?
        {device_key:slotKeys[0],values:latest}
      : url.includes("/parallel/history?") ? {points:mode==="single"?history.slice(0,1):history}
      : url.includes("/parallel/modbus-fields?") ?
        {device_key:slotKeys[0],fields:[
          {field_key:"p3_0001",field_name:"PV one",unit:"кВт",
           value_decimal:"5.1",value_text:null},
          {field_key:"p3_0002",field_name:"Temperature",unit:"°C",
           value_decimal:"32",value_text:null}
        ],count:2}
      : url.includes("/parallel/raw?") ?
        {total:815,poll:{poll_uid:"poll_20261125"},raw_registers:[
          {function_code:3,register_address:100,raw_uint16:65535},
          {function_code:3,register_address:101,raw_uint16:0}
        ]}
      : url.includes("/parallel/events?") ? {events:[]}
      : url.includes("/parallel") ?
        {model:"SUN-20K-SG05LP3-EU-SM2",expected_inverters:2,
         registered_inverters:stored.length,devices:stored,aggregate_verified:false}
      : url.includes("/latest?") ? {values:latest}
      : (url.includes("/history?") || url.includes("/history/range?")) ? {signal:{unit:"кВт"},points:mode==="no-recent-history"?[]:mode==="single"?history.slice(0,1):history}
      : url.includes("/config") ? {available:true,enabled:false,interval_seconds:60,worker_online:false,
          devices:stored.map((d,i)=>({...d,id:i+2,display_name:"Deye №"+(i+1),enabled:false,
            transport:"unconfigured",function_code:3,register_count:1,timeout_ms:1500}))}
      : url.includes("/modbus-fields") ?
        {count:fields.length,register_count:815,fields}
      : url.includes("/batches") ? {batches:[
          {started_at_utc:"2026-11-24T19:00:00Z",
           finished_at_utc:"2026-11-24T19:00:00Z",
           received_count:135936,accepted_count:135936,rejected_count:0,
           status:"generated",error_code:"DEYE_HISTORY_72H_V1"},
          {started_at_utc:"2026-11-24T17:53:54Z",
           finished_at_utc:"2026-11-24T17:53:54Z",
           received_count:624,accepted_count:624,rejected_count:0,
           status:"generated",error_code:null}
        ]}
      : url.includes("/devices") ?
        {devices:[
          {device_key:"sim_deye20k_parallel_1",kind:"inverter",model:"Deye"},
          {device_key:"sim_deye20k_parallel_2",kind:"inverter",model:"Deye"}
        ]}
      : {events:[],devices:[],batches:[]};
    return {ok:true,json:async () => data};
  }
  const v7Calls=[];
  const sandbox = {
    window:{location:loc,addEventListener:(name,fn)=>{events[name]=fn;},
      ...(options.v7?{RakursV7:{enabled:()=>true,render(host,opts){v7Calls.push({host,opts});}}}:{})},
    location:loc,document:doc,fetch,localStorage,
    URLSearchParams,Number,Date,String,Array,Set,Math,
    encodeURIComponent,console:{warn(){}},setTimeout:()=>0
  };
  vm.runInNewContext(fs.readFileSync(path.join(root,"static/rakurs-v7-model.js"),"utf8"),sandbox,{filename:"rakurs-v7-model.js"});
  const requestedModules=[];
  doc.head={appendChild(script){
    requestedModules.push(script.src);
    const match=script.src.match(/^\/static\/(rakurs-(?:register|event|system|archive|equipment|trend|parallel)-routes\.js)\?v=([^&]+)$/);
    if(match)assert.equal(match[2],routeVersion(match[1]),"Lazy route cache key must match its actual Git blob");
    assert(match,"Unexpected route module URL: "+script.src);
    script.remove=()=>{};
    vm.runInNewContext(fs.readFileSync(path.join(root,"static",match[1]),"utf8"),sandbox,{filename:match[1]});
    script.onload();
  }};
  vm.runInNewContext(js,sandbox,{filename:"app-parallel-twin-20261125.js"});
  return {main,nav,events,loc,fetchCalls,ssr,elements,body,storage,requestedModules,v7Calls};
}
async function settle() {
  await new Promise(resolve => setTimeout(resolve,60));
}
async function run() {
  assert(html.includes("/static/app-parallel-twin-20261125.js"));
  assert(html.includes("/static/rakurs-overview.bundle.css"));
  assert(!html.includes("/static/events-ui-20261124.css"));
  assert(!html.includes("/static/rakurs-color-20261125.css"));
  assert(html.includes('id="theme-toggle"'));
  assert(html.includes('data-theme="light"'));
  assert(colorCss.includes(".kpi-solar") && colorCss.includes(".kpi-battery"));
  for(const selector of [".sidebar",".parallel-fact",".parallel-reading",".parallel-raw-row",
    ".parallel-field-row",".event-row",".event-count-card",".settings-field",
    ".shared-bus-inverter",".shared-bus-result",".trend-card",".history-workspace",
    ".data-table",".register-lead",".quick-link",".insight-strip",".energy-node"]) {
    assert(colorCss.includes(selector), "Themed surface missing: "+selector);
  }
  assert(colorCss.includes("body[data-theme=light]") && colorCss.includes("body[data-theme=dark]"));
  assert(pagesCss.includes(".auth-card") && pagesCss.includes(".bar"));
  assert(pageTheme.includes("rakurs_theme"));
  const externalBody=new Node("body");
  const externalButton=new Node("button");
  const externalStore=new Map();
  vm.runInNewContext(pageTheme,{
    document:{body:externalBody,readyState:"complete",getElementById:key=>key==="page-theme-toggle"?externalButton:null},
    localStorage:{getItem:key=>externalStore.get(key)||null,setItem:(key,value)=>externalStore.set(key,String(value))}
  });
  assert.equal(externalBody.attributes["data-theme"],"light");
  externalButton.listeners.click();
  assert.equal(externalBody.attributes["data-theme"],"dark");
  assert.equal(externalStore.get("rakurs_theme"),"dark");
  console.log("CLARITY_THEME_ALL_PAGES_TOGGLE=PASS");
  assert(loginHtml.includes("/static/rakurs-pages-20261126.css"));
  assert(deyeHtml.includes("/static/rakurs-pages-20261126.css"));
  assert(loginHtml.includes('id="page-theme-toggle"'));
  assert(deyeHtml.includes('id="page-theme-toggle"'));
  assert(html.includes("rakurs-server-fallback") && !html.includes("insight-strip"));
  assert(!html.includes("Як рухається енергія"));
  assert(!html.includes("ЕНЕРГІЯ НА ОДНОМУ ЕКРАНІ"));
  assert(!html.includes("energy-board-disclaimer"));
  assert(html.includes("rakurs-server-fallback"));
  assert(!html.includes("/static/rakurs-energy-board-20261126.js"));
  assert(!html.includes("/static/rakurs-energy-board-20261126.css"));
  assert(html.indexOf("rakurs-v7.js")<html.indexOf("app-parallel-twin-20261125.js"));
  assert(html.includes('id="refresh-data"'));
  assert(!html.includes("dashboard-toolbar-ssr"));
  assert(colorCss.includes(".dashboard-options") && !colorCss.includes(".nav-search") &&
    colorCss.includes(".refresh-data"));
  assert(colorCss.includes("@keyframes rakurs-ui-reveal"));
  assert(colorCss.includes(".card.kpi,.parallel-home-device,.insight-item"));
  assert(colorCss.includes("@media(prefers-reduced-motion:reduce)"));
  console.log("CLARITY_INTERACTIVE_CARDS_AND_RESPECT_REDUCED_MOTION=PASS");
  console.log("CLARITY_PERSONAL_DASHBOARD_ASSETS=PASS");
  console.log("CLARITY_LIGHT_ALL_COMPONENTS_AND_EXTRA_PAGES=PASS");
  assert(colorCss.includes("prefers-reduced-motion"));
  assert(colorCss.includes(".trend-grid[hidden]") &&
         colorCss.includes(".mode-indicator.mode-archive"));
  assert(html.includes('mode-indicator mode-pending'));
  console.log("CLARITY_ARCHIVE_STATUS_CSS=PASS");
  assert.equal(reference.counts.document_addresses,755);
  assert.equal(reference.counts.profile_addresses,815);
  assert.equal(reference.counts.shared_addresses,290);
  assert.equal(reference.entries.length,1280);
  assert.equal(reference.compatibility,"NOT_VERIFIED_FOR_SUN20K_SG05LP3_EU_SM2");
  console.log("CLARITY_COLORFUL_THEME_AND_REFERENCE_COUNTS=PASS");
  assert(!html.includes("/static/clarity-ui-20261124.css"));
  assert(css.includes(".energy-diagram"));
  assert(css.includes("@media(max-width:760px)"));
  assert(css.includes("prefers-reduced-motion"));
  assert(/href="\/static\/rakurs-overview\.bundle\.css\?v=git-[0-9a-f]{16}"/.test(html));
  assert(/src="\/static\/app-parallel-twin-20261125\.js\?v=git-[0-9a-f]{16}"/.test(html));
  assert(/src="\/static\/rakurs-product-charts\.js\?v=git-[0-9a-f]{16}"/.test(html));
  assert(html.indexOf('src="/static/rakurs-product-charts.js')<html.indexOf('src="/static/app-parallel-twin-20261125.js'));
  assert(/\.trend-section\.full-trends \.trend-grid\s*\{\s*grid-template-columns:\s*repeat\(2,minmax\(0,1fr\)\)/.test(chartCss),
    "The dedicated charts route must have two compact columns");
  assert(/@media\(max-width:760px\)/.test(chartCss),
    "Charts should stack on small screens");
  assert(chartCss.includes(".trend-card.trend-network") &&
         chartCss.includes(".trend-network .chart polyline"),
    "Network chart must not inherit nested trend-grid layout");
  assert(chartCss.includes(".history-chart .chart") &&
         chartCss.includes(".parallel-device-chart .chart") &&
         chartCss.includes("width:100%") &&
         chartCss.includes("max-width:none"),
    "All SVG chart surfaces must occupy available card width");
  console.log("CLARITY_CORRECT_CHART_LAYOUT=PASS");
  assert(!/Тестові дані|СИМУЛЯЦІЯ|ДЕМО/i.test(html));
  for(const scenario of ["fail","partial"]) {
    const app=prepare(scenario);
    await settle();
    assert.equal(app.main.childNodes[0].textContent,app.ssr.textContent);
    console.log("CLARITY_SSR_GUARD_"+scenario.toUpperCase()+"=PASS");
  }
  const app=prepare("seeded");
  await settle();
  assert.equal(app.body.attributes["data-theme"],"light");
  const themeButton=app.elements["theme-toggle"];
  themeButton.listeners.click();
  assert.equal(app.body.attributes["data-theme"],"dark");
  assert.equal(app.storage.get("rakurs_theme"),"dark");
  themeButton.listeners.click();
  assert.equal(app.body.attributes["data-theme"],"light");
  assert.equal(app.storage.get("rakurs_theme"),"light");
  console.log("CLARITY_THEME_SWITCH_BOTH_WAYS=PASS");
  assert.equal(byClass(app.main,"kpi").length,4);
  assert.equal(byClass(app.main,"insight-item").length,3);
  assert.equal(byClass(app.main,"quick-link").length,3);
  console.log("CLARITY_NEW_HOME_HIERARCHY=PASS");
  assert.equal(byClass(app.main,"dashboard-preferences").length,1);
  const customButton=byClass(app.main,"dashboard-config-button")[0];
  assert.equal(customButton.attributes["aria-expanded"],"false");
  customButton.listeners.click();
  assert.equal(customButton.attributes["aria-expanded"],"true");
  assert.equal(byClass(app.main,"dashboard-options")[0].hidden,false);
  const allMetrics=byClass(app.main,"dashboard-preset").find(x=>x.textContent==="Усі 8");
  allMetrics.listeners.click();
  assert.equal(byClass(app.main,"kpi").length,8);
  assert.equal(app.storage.get("rakurs.dashboard.metrics.v1").split(",").length,8);
  const dashboardCheckboxes=byClass(app.main,"dashboard-check");
  assert.equal(dashboardCheckboxes.length,8);
  dashboardCheckboxes[7].checked=false;
  dashboardCheckboxes[7].listeners.change();
  assert.equal(byClass(app.main,"kpi").length,7);
  assert(!app.storage.get("rakurs.dashboard.metrics.v1").includes("load_energy_today"));
  const moveDown=byClass(app.main,"dashboard-option-row")[0];
  const reorder=byClass(moveDown,"dashboard-order-button")[1];
  reorder.listeners.click();
  assert.equal(app.storage.get("rakurs.dashboard.metrics.v1").split(",")[0],"load_power");
  const defaults=byClass(app.main,"dashboard-preset").find(x=>x.textContent==="Основні 4");
  defaults.listeners.click();
  assert.equal(byClass(app.main,"kpi").length,4);
  assert.equal(app.storage.get("rakurs.dashboard.metrics.v1"),"pv_power,load_power,battery_soc,grid_power");
  customButton.listeners.click();
  assert.equal(byClass(app.main,"dashboard-options")[0].hidden,true);
  console.log("CLARITY_KPI_PREFERENCES_PERSIST_AND_REORDER=PASS");
  assert.equal(byClass(app.nav,"nav-search").length,0);
  assert.equal(byClass(app.nav,"nav-search-toggle").length,0);
  assert.equal(byClass(app.nav,"nav-empty").length,0);
  assert.equal(app.nav.childNodes.filter(x=>x.tagName==="a"&&!x.hidden).length,15);
  assert.equal(byClass(app.nav,"nav-group-label").filter(x=>!x.hidden).length,3);
  assert.equal(app.nav.childNodes[0].textContent,"МОНІТОРИНГ");
  console.log("CLARITY_SIDEBAR_15_LINKS_NO_SEARCH=PASS");
  const reloadButton=app.elements["refresh-data"];
  assert(reloadButton.listeners.click);
  const prevRequests=app.fetchCalls.length;
  await reloadButton.listeners.click();
  await settle();
  assert(app.fetchCalls.length>prevRequests);
  assert.equal(reloadButton.disabled,false);
  assert.equal(reloadButton.textContent,"↻ Оновити");
  console.log("CLARITY_READONLY_MANUAL_REFRESH=PASS");
  assert(descendants(app.main).some(x=>String(x.textContent||"").includes("На дату останнього запису")));
  assert(!descendants(app.main).some(x=>String(x.textContent||"").includes("За сьогодні")));
  console.log("CLARITY_ARCHIVED_DAY_AND_ZERO_FLOW=PASS");
  assert.equal(byClass(app.main,"parallel-home-device").length,2);
  assert.equal(byClass(app.main,"trend-card").length,4);
  assert.equal(byClass(app.nav,"nav-group-label").length,3);
  assert.equal(app.elements["mode-indicator"].textContent,"Архів MySQL");
  assert.equal(app.elements["mode-indicator"].className,"mode-indicator mode-archive");
  const compactRequests=app.fetchCalls.slice(prevRequests).filter(x=>x.includes("/history/range?")).map(x=>new URLSearchParams(x.split("?")[1]));
  const compactCommon=compactRequests.filter(q=>q.get("net")==="1"&&q.get("method")==="aligned-v1");
  assert.equal(compactCommon.length,1,"Compact overview reads exactly one shared daily report");
  assert.equal(Date.parse(compactCommon[0].get("end"))-Date.parse(compactCommon[0].get("start")),86400000);
  assert.equal(compactCommon[0].get("grid"),"utc5");
  assert(!compactCommon[0].has("device"));
  assert(!app.fetchCalls.slice(prevRequests).some(x=>x.includes("/api/v1/history?key=")),"No independent compact history");
  assert.equal(byClass(app.main,"trend-grid")[0].hidden,false,"Shared history must render");
  assert.equal(byClass(app.main,"trend-latest").length,4,"All compact series contain data");
  const selectors = byClass(app.main, "parallel-open-link")
    .filter(item => item.tagName === "button");
  assert.equal(selectors.length, 2);
  assert.equal(selectors[0].attributes["aria-pressed"], "true");
  selectors[1].listeners.click();
  await settle();
  assert(app.fetchCalls.some(x =>
    x.includes("/latest?keys=") &&
    x.includes("&device=sim_deye20k_parallel_2")));
  assert(descendants(app.main).some(x =>
    String(x.textContent || "").includes("Ключові показники · Deye №2")));
  console.log("CLARITY_SWITCH_DEYE_1_2=PASS");
  const globalPicker=app.elements["device-select"];
  assert.equal(globalPicker.childNodes.length,2);
  assert.equal(globalPicker.childNodes[0].textContent,"Deye №1");
  assert.equal(globalPicker.childNodes[1].textContent,"Deye №2",
    "The missing server slot_no must not make both labels Deye №1");
  assert.equal(globalPicker.value,"sim_deye20k_parallel_2",
    "Global selector follows Deye 2 selected on the home card");
  // Home-card selector chooses Deye 2, while global control can switch back.
  globalPicker.value="sim_deye20k_parallel_1";
  await globalPicker.listeners.change();
  await settle();
  assert(descendants(app.main).some(x =>
    String(x.textContent||"").includes("Ключові показники · Deye №1")));
  console.log("CLARITY_GLOBAL_DEYE_PICKER=PASS");
  console.log("CLARITY_UNIFIED_MYSQL_OVERVIEW=PASS");

  app.loc.hash="#/trends";
  await app.events.hashchange();
  assert.equal(byClass(app.main,"trend-card").length,6,"GEN has a dedicated chart card even when the archive contract is absent");
  assert.equal(byClass(app.main,"full-trends").length,1,"Charts route remains a compact analytics layout");
  const sections=["full-trends","product-device-comparison","hourly-balance","rakurs-energy-section","product-counter-report"].map(cls=>app.main.childNodes.findIndex(n=>(n.className||"").split(/\s+/).includes(cls)));
  assert(sections.every((index,i)=>index>=0&&(i===0||index>sections[i-1])),"V75 chart section hierarchy");
  const chartTiles = byClass(app.main,"trend-card");
  const trendPicker=byClass(app.main,"trend-series-filter")[0];
  trendPicker.value="battery";trendPicker.listeners.change();
  assert.equal(chartTiles.filter(t=>!t.hidden).length,2);
  trendPicker.value="solar";trendPicker.listeners.change();
  assert.equal(chartTiles.filter(t=>!t.hidden).length,1);
  trendPicker.value="all";trendPicker.listeners.change();
  assert.equal(chartTiles.filter(t=>!t.hidden).length,5,"Legacy fixture has no GEN contract");
  const genTile=chartTiles.find(t=>t.className.split(/\s+/).includes("trend-generator"));
  assert(genTile&&genTile.hidden,"Unverified GEN is hidden in all-series mode");
  trendPicker.value="generator";trendPicker.listeners.change();
  assert.equal(chartTiles.filter(t=>!t.hidden).length,1);
  assert.equal(genTile.hidden,false,"Explicit GEN selection exposes unavailable state");
  assert.equal(byClass(genTile,"product-timeseries").length,0,"No invented GEN series");
  trendPicker.value="all";trendPicker.listeners.change();
  assert.equal(chartTiles.filter(t=>!t.hidden).length,5);
  assert.equal(chartTiles.filter(tile => tile.className.split(/\s+/).includes("trend-grid")).length,0,
    "No chart tile may reuse the trend-grid layout class");
  const networkTile=chartTiles.find(tile => tile.className.split(/\s+/).includes("trend-network"));
  assert(networkTile, "Network chart needs its own style class");
  assert.equal(byClass(networkTile,"trend-content").length,1,
    "Network plot content must occupy its own full-width tile");
  const ranges=byClass(app.main,"range-control")[0].childNodes;
  assert.equal(ranges.length,3);
  const from=app.fetchCalls.length;
  ranges[2].listeners.click();
  await settle();
  const requests=app.fetchCalls.slice(from).filter(x=>x.includes("/history/range?")).map(x=>new URLSearchParams(x.split("?")[1]));
  const common=requests.filter(q=>q.get("net")==="1");
  assert.equal(common.length,7,"Seven daily chunks for seven-day common history");
  for(const [i,q] of common.entries()){
    const from=Date.parse(common[0].get("start"));
    const expectedEnd=i===6?from+7*86400000:Math.ceil(from/300000)*300000+(i+1)*86400000;
    assert.equal(Date.parse(q.get("end")),expectedEnd);
    assert(!q.has("device"));
    if(i)assert.equal(q.get("start"),common[i-1].get("end"));
  }
  assert(common.every(q=>q.get("method")==="aligned-v1"));
  assert(!requests.some(q=>q.get("key")==="battery_soc"&&q.get("net")!=="1"),"No independent SOC query on the system trend");
  console.log("CLARITY_TRENDS_24_72_168=PASS");

  app.loc.hash="#/modbus";
  await app.events.hashchange();
  const tbody=descendants(app.main).find(x=>x.tagName==="tbody");
  assert.equal(tbody.childNodes.length,100);
  assert(descendants(tbody.childNodes[0]).some(n=>n.textContent==="Запис не з обладнання"));
  assert(descendants(tbody.childNodes[0]).some(n=>n.textContent==="0x0000 (0)"));
  const [prevPage,nextPage]=byClass(app.main,"engineering-pagination")[0].childNodes.filter(n=>n.tagName==="button");
  assert.equal(prevPage.disabled,true);
  assert.equal(nextPage.disabled,false);
  nextPage.listeners.click();
  assert.equal(tbody.childNodes.length,60);
  assert.equal(nextPage.disabled,true);
  assert.equal(prevPage.disabled,false);
  prevPage.listeners.click();
  assert.equal(tbody.childNodes.length,100);
  nextPage.listeners.click();
  // The engineering UID input is a separate control; select the catalog
  // search by its accessible name, not the first styling-class match.
  const search=descendants(app.main).find(n=>n.attributes["aria-label"]==="Пошук Modbus");
  assert(search && search.type==="search");
  const uid=descendants(app.main).find(n=>n.attributes["aria-label"]==="UID архівного циклу");
  assert(uid && uid!==search && uid.type==="text");
  assert.equal(byClass(app.main,"wide-cycle-review").length,1);
  assert(!app.fetchCalls.some(u=>u.includes("/parallel/wide-review")),"Engineering review must be opt-in");
  search.value="Input 149";
  search.listeners.input();
  assert.equal(tbody.childNodes.length,1);
  console.log("CLARITY_MODBUS_SEARCH_AND_PAGING=PASS");

  app.loc.hash="#/registers";
  await app.events.hashchange();
  assert.equal(byClass(app.main,"register-workspace").length,1);
  assert.equal(app.requestedModules.filter(u=>u.includes("rakurs-register-routes.js")).length,1,"Engineering module loaded only once");
  assert.equal(byClass(app.main,"register-row").length,100);
  const regSearch=byClass(app.main,"search-field")[0];
  regSearch.value="0x0001";regSearch.listeners.input();
  assert.equal(byClass(app.main,"register-row").length,1);
  console.log("CLARITY_ALL_SOURCE_REGISTER_AUDIT=PASS");

  app.loc.hash="#/pv";
  await app.events.hashchange();
  assert.equal(byClass(app.main,"metric").length,1);
  assert.equal(byClass(app.main,"solar-tab").length,5);
  assert.equal(byClass(app.main,"solar-array-geometry-card").length,2);
  assert.equal(byClass(app.main,"solar-pane").filter(p=>!p.hidden).length,1);
  byClass(app.main,"solar-tab")[4].listeners.click();
  assert.equal(byClass(app.main,"solar-pane-technical")[0].hidden,false);
  assert.equal(byClass(app.main,"solar-pane-overview")[0].hidden,true);
  assert.equal(app.requestedModules.filter(u=>u.endsWith("rakurs-equipment-routes.js?v="+equipmentVersion)).length,1,"Equipment module loaded exactly once with its content-derived cache key");
  console.log("CLARITY_SIGNAL_FILTER=PASS");

  app.loc.hash="#/history";
  await app.events.hashchange();
  assert.equal(byClass(app.main,"history-workspace").length,1);
  assert.equal(byClass(app.main,"history-summary").length,1);
  assert(descendants(app.main).some(x=>String(x.textContent).includes("отриманих записів")));
  console.log("CLARITY_HISTORY=PASS");

  app.loc.hash="#/events";
  await app.events.hashchange();
  assert.equal(byClass(app.main,"event-row").length,2);
  const eventCopy=descendants(app.main).map(x=>x.textContent||"").join("|");
  assert(eventCopy.includes("Додано історію вимірювань за 72 години"));
  assert(eventCopy.includes("Завантажено записи MySQL"));
  assert(!/симуляц|тестов|демо/i.test(eventCopy));
  console.log("CLARITY_MYSQL_EVENT_LOG=PASS");

  app.loc.hash="#/system";
  await app.events.hashchange();
  const systemText=descendants(app.main).map(x=>x.textContent||"").join("|");
  assert(systemText.includes("Пристрої у базі"));
  assert(systemText.includes("Показники у базі"));
  assert(systemText.includes("Архів вимірювань"));
  const liveCard=byClass(app.main,"product-phase-card").find(card=>descendants(card).some(n=>n.textContent==="Телеметрія в реальному часі"));
  assert(liveCard,"Dedicated live telemetry card must be present");
  assert(descendants(liveCard).some(n=>n.tagName==="strong"&&n.textContent==="Очікування вимірювань"),"Stored data cannot imply live telemetry readiness");
  assert.equal(app.requestedModules.filter(u=>u.endsWith("rakurs-system-routes.js?v="+systemVersion)).length,1);
  assert(systemText.includes("2"), "Only two Deye devices remain after cleanup");
  assert(!systemText.includes("sim_deye20k"));
  assert(!systemText.includes("simulated"));
  console.log("CLARITY_MYSQL_SYSTEM=PASS");

  app.loc.hash="#/parallel";
  await app.events.hashchange();
  assert.equal(byClass(app.main,"parallel-device").length,2,
    "Exactly two real-mode stored Deye cards");
  assert.equal(byClass(app.main,"parallel-reading").length,6,
    "Three device-specific readings per Deye");
  assert(app.fetchCalls.some(x=>x.includes("/parallel/latest?device=sim_deye20k_parallel_1")));
  assert(app.fetchCalls.some(x=>x.includes("/parallel/latest?device=sim_deye20k_parallel_2")));
  assert.equal(byClass(app.main,"pair-shared").length,4);
  assert(app.fetchCalls.some(x=>x.includes("/parallel/modbus-fields?device=sim_deye20k_parallel_2")));
  assert.equal(byClass(app.main,"pair-report").length,4);
  assert(!app.fetchCalls.some(x=>x.includes("/parallel/raw?")&&x.includes("limit=200")),"Raw rows are deferred");
  const parallelText=descendants(app.main).map(x=>x.textContent||"").join("|");
  assert(parallelText.includes("5,1"));
  assert(parallelText.includes("815"));
  assert(parallelText.includes("Поля Modbus"));
  assert(!parallelText.includes("Містить демонстраційні дані"));
  const rawButton=byClass(app.main,"parallel-raw-viewer")[0].childNodes
    .find(x=>x.tagName==="button");
  await rawButton.listeners.click();
  assert.equal(byClass(app.main,"parallel-raw-row").length,2);
  const fieldButton=byClass(app.main,"parallel-field-viewer")[0].childNodes
    .find(x=>x.tagName==="button");
  fieldButton.listeners.click();
  assert.equal(byClass(app.main,"parallel-field-row").length,2);
  console.log("PARALLEL_TWO_DEYE_ALL_MYSQL_VALUES=PASS");

  const partial=prepare("partial-seeded");
  await settle();
  assert(partial.main.childNodes.some(x=>x.ssr&&x.textContent===partial.ssr.textContent));
  assert.equal(byClass(partial.main,"parallel-home-device").length,2);
  console.log("PARALLEL_SURVIVES_INCOMPLETE_LEGACY_API=PASS");

  const emptyTrends=prepare("no-recent-history");
  await settle();
  const summary=byClass(emptyTrends.main,"trend-empty-summary")[0];
  assert(summary && !summary.hidden);
  assert.equal(byClass(emptyTrends.main,"trend-grid")[0].hidden,true);
  const next=byClass(summary,"trend-empty-button")[0];
  assert(next && next.textContent==="Показати 3 доби");
  const emptyFrom=emptyTrends.fetchCalls.length;
  next.listeners.click();
  await settle();
  const extended=emptyTrends.fetchCalls.slice(emptyFrom).filter(x=>x.includes("/history/range?")).map(x=>new URLSearchParams(x.split("?")[1]));
  assert.equal(extended.length,3,"Three daily chunks for 72-hour compact history");
  for(const [i,q] of extended.entries()){
    assert.equal(q.get("method"),"aligned-v1");
    assert.equal(q.get("net"),"1");
    assert(!q.has("device"));
    const from=Date.parse(extended[0].get("start"));
    const expectedEnd=i===2?from+3*86400000:Math.ceil(from/300000)*300000+(i+1)*86400000;
    assert.equal(Date.parse(q.get("end")),expectedEnd);
    if(i)assert.equal(q.get("start"),extended[i-1].get("end"));
  }
  assert(!emptyTrends.fetchCalls.slice(emptyFrom).some(x=>x.includes("/api/v1/history?key=")));
  console.log("CLARITY_EMPTY_TRENDS_COMPACT_AND_72H=PASS");

  const onePoint=prepare("single");
  await settle();
  onePoint.loc.hash="#/history";
  await onePoint.events.hashchange();
  assert(descendants(onePoint.main).some(x => x.tagName==="circle"),
    "A single archived point must be visible on the SVG");
  console.log("CLARITY_SINGLE_POINT_CHART=PASS");

  const admin=prepare("admin");
  await settle();
  admin.loc.hash="#/settings";
  await admin.events.hashchange();
  assert(byClass(admin.main,"settings-save").length>=3,
    "Admin can manage polling and at least two inverters");
  assert(byClass(admin.main,"settings-field").length>=20);
  const startControl=byClass(admin.main,"settings-save").find(n=>n.textContent==="Увімкнути автоопитування");
  assert(startControl && startControl.disabled===true,"Offline agent blocks start");
  assert(startControl.title.includes("сигнал готовності"),"Disabled start explains its reason");
  assert.equal(startControl.attributes["aria-busy"],"false");
  console.log("CLARITY_ADMIN_SETTINGS_UI=PASS");

  const empty=prepare("empty");
  await settle();
  empty.loc.hash="#/parallel";
  await empty.events.hashchange();
  assert.equal(byClass(empty.main,"parallel-device").length,0);
  console.log("PARALLEL_EMPTY_MYSQL_NO_FAKE_DEVICES=PASS");

  const v7=prepare("seeded",{v7:true});
  await settle();
  assert(v7.v7Calls.length>=1,"Overview must hand the board to RakursV7");
  assert.equal(byClass(v7.main,"v7-host").length,1);
  assert.equal(byClass(v7.main,"overview-unavailable-host").length,0,
    "Legacy fallback host must not appear when RakursV7 renders");
  assert.equal(v7.main.childNodes[0].className,"v7-host");
  assert.equal(v7.v7Calls[0].host,v7.main.childNodes[0]);
  const v7Options=v7.v7Calls[v7.v7Calls.length-1].opts;
  assert(Array.isArray(v7Options.devices));
  for(const loader of ["historyLoader","frameLoader","commonHistoryLoader","historyRangeLoader","pairedHistoryLoader"]){
    assert.equal(typeof v7Options[loader],"function","RakursV7 option "+loader+" must be a function");
  }
  assert.equal(typeof v7Options.onArchiveDay,"function");
  assert.equal(v7Options.loading,false,"Final RakursV7 render must not be a loading frame");
  assert(!("onMode" in v7Options) && !("mode" in v7Options),"Energy-board mode options must not be passed to RakursV7");
  console.log("CLARITY_OVERVIEW_USES_RAKURS_V7_HOST_AND_OPTIONS=PASS");
}
run().catch(e=>{console.error(e.stack);process.exitCode=1;});
