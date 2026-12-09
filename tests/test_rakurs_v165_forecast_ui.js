const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-equipment-routes.js"),"utf8");
const start=source.indexOf("function renderIndependentPvForecast("),end=source.indexOf("function renderSolarForecast(",start);
assert.ok(start>=0&&end>start);
function element(tag,cls,text=""){return {tag,cls,text,children:[],open:false,appendChild(x){this.children.push(x)},replaceChildren(...x){this.children=x},addEventListener(){}}}
const add=(n,...items)=>items.forEach(x=>n.appendChild(x)),flat=n=>[n,...n.children.flatMap(flat)];
let report,charts=[],exported;
const ctx={element,add,clear:n=>n.replaceChildren(),pretty:(v,d)=>Number(v).toFixed(d),time:t=>t||"—",current:()=>true,
 api:async()=>report,createEmpty:(a,b)=>element("p","",a+" "+b),multiDeviceChart:(lines,unit,first,last)=>{charts.push({lines,unit,first,last});return element("div","chart")},
 solarExportButton:(d,name)=>{exported={d,name};return element("button","","Експорт")}};
vm.createContext(ctx);vm.runInContext(source.slice(start,end),ctx);
async function render(data){report=data;charts=[];const host=element("div","");ctx.renderIndependentPvForecast(1,host);const box=host.children[0];box.open=true;await box.children[1].onclick();return flat(host).map(n=>n.text).join("\n")}
(async()=>{
const readiness={site_state:"configured",profile_state:"configured",forecast_state:"not_configured",ready_to_configure:false,slots:[{slot:2,missing_fields:["kwp"],provider_tilt_supported:false}],physical_topology:{state:"configured",orientation_state:"provisional",requires_provisional_acceptance:true,ready_to_configure:true,total_kwp:23.76,active_mppt:3,inverters:[{slot:1,kwp:10.56,panels:16},{slot:2,kwp:13.2,panels:20}]}};
let t=await render({state:"not_configured",readiness});
for(const label of ["23.760","3 активних MPPT","0–180°","Попередня","Фізична модель готова"])assert.ok(t.includes(label),t);
assert.ok(!t.includes("не підтримується"));
const hours=Array.from({length:3},(_,i)=>({start_utc:new Date(Date.UTC(2026,11,10,9+i)).toISOString(),end_utc:new Date(Date.UTC(2026,11,10,10+i)).toISOString()}));
const data={state:"available",model_basis:"physical_topology",orientation_state:"provisional",common_hours:2,complete:false,updated_at_utc:hours[0].start_utc,estimated_kwh:6,arrays:[1,2].map(slot=>({slot,kwp:slot===1?10.56:13.2,tilt:null,azimuth:null,specific_kwh_kwp:0.3,estimated_kwh:3,coverage_hours:2,hours:hours.map((h,i)=>({...h,kw:i===2?null:i===1?0:3,gti_w_m2:i===2?null:500,specific_kwh_kwp:i===2?null:0.3}))})),
hours:hours.map((h,i)=>({...h,trackers:[[1,1,5.28],[1,2,5.28],[2,1,13.2]].map(([slot,mppt,kwp])=>({slot,mppt,kwp,estimated_kwh:i===2?null:i===1?0:2})),planes:[1,2].map(plane=>({plane,poa_wh_m2:i===2?null:i===1?0:500}))}))};
t=await render(data);
assert.ok(!t.includes("null°"));
for(const label of ["10.560 кВтₚ","13.200 кВтₚ","Потенційна DC-генерація","Прогноз кожного активного MPPT","Опромінення за геометричними площинами"])assert.ok(t.includes(label),t);
assert.equal(charts.length,5);
const mppt=charts[3].lines;
assert.equal(mppt.length,3);
assert.ok(mppt.every(l=>l.forecast&&l.points[1].value_decimal===0&&l.points[2].value_decimal===null));
assert.ok(!mppt.some(l=>l.slot===2&&l.key==="pv2_power"));
assert.equal(charts[4].lines.length,2);
assert.equal(exported.d,data);assert.equal(exported.name,"pv-forecast");
console.log("RAKURS_V165_5_FORECAST_UI=PASS");
})().catch(e=>{console.error(e);process.exitCode=1});
