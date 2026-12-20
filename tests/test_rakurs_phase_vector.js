"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const src=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-equipment-routes.js"),"utf8");
const begin=src.indexOf("function phaseVectorPanel("),end=src.indexOf("async function renderGridDay(",begin);
assert(begin>=0&&end>begin);
class Node {
  constructor(tag){this.tag=tag;this.children=[];this.attrs={};this.dataset={};this.style={};this.textContent="";}
  appendChild(node){this.children.push(node);return node;}
  replaceChildren(...nodes){this.children=nodes;}
  setAttribute(key,value){this.attrs[key]=String(value);}
}
const sandbox={document:{createElementNS:(_ns,tag)=>new Node(tag)},
  element:(tag,cl,txt)=>{const n=new Node(tag);n.className=cl;if(txt!==undefined)n.textContent=txt;return n;},
  add:(parent,...nodes)=>nodes.forEach(n=>parent.appendChild(n)),
  pretty:(value,d)=>Number(value.toFixed(d)).toString(),time:s=>s,Math,Number,Array,Object,String};
vm.runInNewContext(src.slice(begin,end)+"\nthis.render=phaseVectorPanel;",sandbox);
const host=new Node("div"),find=(node,fn)=>[...(fn(node)?[node]:[]),...node.children.flatMap(n=>find(n,fn))];
const report={state:"available",frame_id:11,scope:"grid",totals:{p_w:900,s_va:1200,q_var:-750,pf:.75,frequency_hz:50},
  phases:[1,2,3].map((phase,k)=>({phase,u_v:230-k*5,i_a:5-k,p_w:400-k*100,s_va:1000-k*200,pf:.8,q_var:-300+k*20,
     angle_abs_deg:36.87,angle_deg:k===1?36.87:-36.87,direction:"native_q_provisional"}))};
sandbox.render(host,report);
const vectors=kind=>find(host,n=>n.attrs["data-vector"]===kind);
assert.equal(host.dataset.state,"available");
assert.equal(host.dataset.frame,"11");
assert.equal(vectors("U").length,3);
assert.equal(vectors("I").length,3);
assert.deepEqual(vectors("U").map(n=>Number(n.attrs["data-angle"])),[0,120,240]);
assert.equal(new Set(vectors("I").map(n=>n.attrs["data-length"])).size,3);
assert.equal(find(host,n=>n.className==="grid-phasor-phase").length,3);
assert.equal(find(host,n=>n.className==="grid-phasor-total").length,5);
assert.equal(find(host,n=>n.tag==="text"&&/^\d+°$/.test(n.textContent)).length,12);
assert.equal(vectors("I?").length,0);
report.phases[0].direction="ambiguous";
report.phases[0].angle_deg=null;
report.phases[1].direction="unavailable";
report.phases[1].angle_deg=null;
report.phases[1].angle_abs_deg=null;
report.phases[2].i_a=0;
sandbox.render(host,report);
assert.equal(vectors("I").length,0);
assert.equal(vectors("I?").length,2);
sandbox.render(host,null);
assert.equal(host.dataset.state,"unavailable");
assert.equal(find(host,n=>n.tag==="svg").length,0);
console.log("RAKURS_PHASE_VECTOR_DOM=PASS");
