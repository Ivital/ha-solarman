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
function assertLabels(expected){
  const labels=find(host,n=>n.attrs["data-phasor-label"]!==undefined);
  assert.equal(labels.length,expected);
  const boxes=labels.map(n=>n.attrs["data-label-box"].split(",").map(Number));
  for(const [l,t,r,b] of boxes){
    for(const x of [l,r])for(const y of [t,b])assert(Math.hypot(x-170,y-170)<=125);
    assert(!(l<184&&r>156&&t<184&&b>156),"annotation overlaps origin");
  }
  for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++){
    const [l,t,r,b]=boxes[i],[x,y,z,w]=boxes[j];
    assert(!(l<z&&r>x&&t<w&&b>y),"overlapping annotation boxes");
  }
}
assertLabels(6);
assert.equal(find(host,n=>n.className==="grid-phasor-metrics").length,3);
assert.equal(find(find(host,n=>n.className==="grid-phasor-phases")[0],n=>n.className==="grid-phasor-total").length,5);

report.phases[0].direction="ambiguous";
report.phases[0].angle_deg=null;
report.phases[1].direction="unavailable";
report.phases[1].angle_deg=null;
report.phases[1].angle_abs_deg=null;
report.phases[2].i_a=0;
sandbox.render(host,report);
assert.equal(vectors("I").length,0);
assert.equal(vectors("I?").length,2);
assertLabels(5);
// A compact current-vector cluster with two ambiguous directions per phase.
// Keep the exact geometry, even where the labels need to move away from a tip.
for(const [k,i,angle] of [[0,.2,80],[1,1.45,144],[2,.17,132]]){
  const r=report.phases[k];
  r.i_a=i;r.angle_abs_deg=angle;r.angle_deg=null;r.direction="ambiguous";
  r.s_va=r.u_v*i;r.p_w=r.s_va*Math.cos(angle*Math.PI/180);
}
sandbox.render(host,report);
assert.equal(vectors("I?").length,6);
assertLabels(9);
const before=vectors("I?").map(n=>Number(n.attrs["data-angle"]));
assert.deepEqual(before,[80,-80,264,-24,372,108]);
// Reject an unavailable phase angle without suppressing its measured U/I/P.
// The diagnostic is explanatory only, not a replacement value.
report.phases[2].i_a=.02;report.phases[2].s_va=4.4;report.phases[2].p_w=-10;
report.phases[2].direction="unavailable";report.phases[2].angle_abs_deg=null;
sandbox.render(host,report);
assert.equal(vectors("I?").length,4);
assertLabels(7);
assert.equal(find(host,n=>n.className==="subtle grid-phasor-inconsistent").length,1);
report.power_source="paired_external_ct_sum";
report.p_pair={frame_id:12,at:"2026-12-22T15:04:42Z",skew_seconds:0.555,slots:[1,2]};
report.phases[2].i_a=10;report.phases[2].s_va=2200;report.phases[2].p_w=2240;
report.phases[2].direction="unavailable";
sandbox.render(host,report);
assert.equal(find(host,n=>n.className==="subtle grid-phasor-inconsistent").length,0);
assert(find(host,n=>n.tag==="p"&&n.textContent.includes("Deye №1 + Deye №2")).length>=1);
sandbox.render(host,null);
assert.equal(host.dataset.state,"unavailable");
assert.equal(find(host,n=>n.tag==="svg").length,0);
console.log("RAKURS_PHASE_VECTOR_DOM=PASS");
