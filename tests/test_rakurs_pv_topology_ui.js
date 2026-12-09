const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-equipment-routes.js"),"utf8");
const start=source.indexOf("function renderPvTopology("),end=source.indexOf("function renderPoaScenario(",start);
assert.ok(start>=0&&end>start);
function element(tag,cls,text=""){const node={tag,cls,text,children:[],dataset:{},appendChild(x){this.children.push(x);},prepend(x){this.children.unshift(x);}};node.classList={add(x){node.cls=[node.cls,x].filter(Boolean).join(" ");}};return node;}
const add=(n,...items)=>items.forEach(x=>n.appendChild(x));
const context={element,add,pretty:(n,d)=>Number(n).toFixed(d),createEmpty:(a,b)=>element("p","",a+" "+b)};
vm.createContext(context);vm.runInContext(source.slice(start,end),context);
const raw=JSON.parse(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/pv_topology.example.json"),"utf8"));
const trackers=raw.trackers.map(t=>({...t,panels:t.strings*t.panels_per_string,kwp:t.strings*t.panels_per_string*.66,vmpp_v:t.panels_per_string*44.9,voc_v:t.panels_per_string*55.1,impp_a:t.strings*14.68,isc_a:t.strings*15.39}));
const physical_strings=trackers.flatMap(t=>Array.from({length:t.strings},(_,i)=>({id:"d"+t.slot+"-mppt"+t.mppt+"-s"+(i+1),slot:t.slot,mppt:t.mppt,number:i+1,panels:t.panels_per_string,kwp:t.panels_per_string*.66})));
const topology={state:"configured",module:raw.module,orientation_state:"provisional",trackers,physical_strings,total_kwp:23.76,total_panels:36,total_strings:4,inverters:[{slot:1,panels:16,kwp:10.56,strings:2},{slot:2,panels:20,kwp:13.2,strings:2}],planes:[{plane:1,kwp:18.48,panels:28,azimuth:220,tilt:60,trackers:[{slot:1,mppt:1},{slot:2,mppt:1}]},{plane:2,kwp:5.28,panels:8,azimuth:130,tilt:95,trackers:[{slot:1,mppt:2}]}]};
const host=element("div","");
context.renderPvTopology(host,{topology});
function flat(n){return [n,...n.children.flatMap(flat)];}
const nodes=flat(host),all=nodes.map(n=>n.text).join("\n");
assert.equal(nodes.filter(n=>n.dataset.pvString).length,4);
assert.equal(nodes.filter(n=>n.dataset.pvTracker).length,4);
assert.equal(nodes.filter(n=>n.cls==="pv-module-icon").length,36);
assert.deepEqual(nodes.filter(n=>n.dataset.pvString).map(n=>n.dataset.pvString),["d1-mppt1-s1","d1-mppt2-s1","d2-mppt1-s1","d2-mppt1-s2"]);
for(const text of ["23.76","10.56","13.20","18.48","5.28","Не підключено (штатний стан)","Струм MPPT сумарний","гіпотеза V151.1"])assert.ok(all.includes(text),text);
for(const [profile,expected] of [[null,"Паспорт PV недоступний"],[{},"Паспорт PV не опубліковано"],[{state:"configuration_error"},"Паспорт PV недоступний"],[{topology:{state:"configuration_error"}},"Паспорт PV недоступний"]]){
 const empty=element("div","");context.renderPvTopology(empty,profile);
 assert.equal(empty.children.length,1);
 assert.ok(empty.children[0].cls.split(" ").includes("pv-topology-notice"));
 assert.ok(empty.children[0].text.includes(expected));
 assert.equal(flat(empty).filter(n=>n.dataset.pvString).length,0);
}
console.log("PV topology DOM contract PASS");
