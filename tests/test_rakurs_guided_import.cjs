// Run with node --test tests/test_rakurs_guided_import.cjs
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-system-routes.js"),"utf8"),{window});
const {archiveReplayCandidate,importJobLabel}=window.RakursSystemRoutes;
const record=(frame_id=1)=>JSON.stringify({frame_id,device:1,policy:"bracket_good_vacant",proof:{policy:"historical_bracket_600_v1"}});
test("archive UI candidate only for bounded proven packet",()=>{
 assert.equal(archiveReplayCandidate(record()+"\n"+record(2)+"\n"),true);
 assert.equal(archiveReplayCandidate("\uFEFF"+record()+"\r\n"),true);
 for(const raw of ["","{","{}","{\"format\":\"rakurs.signal-audit.v1\"}",record()+"\n\n"+record(),Array.from({length:65},(_,i)=>record(i+1)).join("\n"),Array(1001).fill(record()).join("\n"),record(0)])assert.equal(archiveReplayCandidate(raw),false);
});
test("completed job label is not duplicated",()=>{
 assert.equal(importJobLabel({phase:"complete",state:"done"}),"Завершено");
 assert.equal(importJobLabel({phase:"audit",state:"queued"}),"Перевірка архіву · У черзі");
});

const {webcrypto}=require("node:crypto");
const {TextDecoder}=require("node:util");
const source=fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-system-routes.js"),"utf8");
class Element {
 constructor(tag,cls="",text=""){this.tag=tag;this.cls=cls;this._text=text;this.childNodes=[];this.style={};this.events={};this.hidden=false;this.disabled=false;this.isConnected=true;}
 get textContent(){return this._text+this.childNodes.map(c=>c.textContent).join("");}
 set textContent(v){this._text=String(v);this.childNodes=[];}
 appendChild(c){c.parent=this;this.childNodes.push(c);return c;}
 replaceChildren(...nodes){this._text="";this.childNodes=[];nodes.forEach(c=>this.appendChild(c));}
 remove(){if(this.parent)this.parent.childNodes=this.parent.childNodes.filter(c=>c!==this);this.isConnected=false;}
 removeChild(c){c.remove();}
 get lastChild(){return this.childNodes.at(-1);}
 setAttribute(k,v){this[k]=v;}
 addEventListener(k,fn){(this.events[k]??=[]).push(fn);}
 async fire(k){for(const fn of this.events[k]||[])await fn();}
 querySelector(sel){return walk(this).find(x=>sel===".jsonl-history"&&x.cls.split(" ").includes("jsonl-history"))||null;}
}
function walk(root){return [root,...root.childNodes.flatMap(walk)];}
function harness({already=false,receiptFailure=false,partial=false,format="jsonl"}={}){
 const main=new Element("main"),calls=[],receipts=[],jobs=[],fields={};
 const element=(t,c="",v="")=>new Element(t,c,v);
 const add=(el,...children)=>children.forEach(c=>el.appendChild(c));
 const panel=(title,description)=>{const el=element("section");add(el,element("h2","",title),element("p","",description));return el;};
 const buf=Buffer.from(format==="jsonl"?record()+"\n":"time,power\n2026-12-09 12:00:00,123\n");
 const file={name:"QA."+format,size:buf.length,arrayBuffer:async()=>Uint8Array.from(buf).buffer};
 const response=(status,payload)=>({ok:status>=200&&status<300,status,json:async()=>payload});
 const summary={total:1,new:1,duplicates:0,conflicts:0,devices:[1],first:"2026-12-09",last:"2026-12-09",examples:[]};
 const api=async(url,options)=>{
   if(url==="/jsonl-intake/imports")return {batches:[]};
   if(url==="/jsonl-intake")return {receipts:[...receipts]};
   if(url==="/import-jobs")return {jobs:[...jobs]};
   if(url.endsWith("/enqueue")){
     const batch=url.split("/")[2];calls.push(["enqueue",batch]);
     assert.equal(options.body&&Object.keys(options.body).length,0);
     assert.ok(receipts.some(x=>x.sha256===batch));
     jobs.push({batch_sha256:batch,phase:"audit",state:"queued",attempt:0});
     return {job:jobs[0]};
   }
   if(url.startsWith("/import-jobs/"))return {job:jobs[0],steps:[],events:[]};
   throw Error("unexpected API "+url);
 };
 const fetch=async(url,options)=>{
   const h=options.headers;
   assert.equal(h["X-CSRF-Token"],"csrf");
   assert.equal(options.body,file);
   if(url==="/api/v1/jsonl-intake"){
     calls.push(["receipt",h["X-File-SHA256"]]);
     if(receiptFailure)return response(503,{error:"receipt unavailable"});
     const receipt={sha256:h["X-File-SHA256"],rows:1,bytes:file.size,state:"received_only",filename:file.name};
     receipts.push(receipt);return response(201,{receipt});
   }
   assert.equal(url,"/api/v1/jsonl-intake?action=import");
   if(h["X-Import-Confirm"]){
     calls.push(["commit",h["X-File-SHA256"]]);
     assert.equal(h["X-Import-Confirm"],"ticket");
     if(format==="jsonl")assert.equal(receipts.length,1);
     return response(200,{...summary,written:partial?0.5:1});
   }
   calls.push(["preview",h["X-File-SHA256"]]);
   return already?response(422,{error:"Цей файл уже імпортовано"}):response(200,{...summary,token:"ticket"});
 };
 const w={crypto:webcrypto,setTimeout:()=>1,clearTimeout:()=>{}};
 vm.runInNewContext(source,{window:w,TextDecoder,fetch});
 const ui=w.RakursSystemRoutes.create({main,state:{role:"admin",csrf:"csrf"},api,current:()=>true,section:()=>{},panel,element,add,time:x=>x,settingsField:(form,label,value)=>{
   const field=element("input");field.value=value;fields[label]=field;form.appendChild(field);return field;
 }});
 const button=(prefix)=>walk(main.childNodes[0]).find(x=>x.tag==="button"&&x.textContent.startsWith(prefix));
 return {calls,button,async select(){
   await ui.renderJsonlReview(1);
   const picker=walk(main).find(x=>x.type==="file");
   picker.files=[file];await picker.fire("change");
   if(format!=="jsonl"){fields["Інвертор"].value="1";await fields["Інвертор"].fire("input");}
   await Promise.resolve();
 }};
}
test("guided JSONL preview has no writes; confirmation saves receipt then staging; separate action enqueues only audit",async()=>{
 const h=harness();await h.select();
 await h.button("Перевірити перед імпортом").onclick();
 assert.deepEqual(h.calls.map(x=>x[0]),["preview"]);
 const commit=h.button("Зберегти та імпортувати");
 assert.ok(commit&&!commit.hidden);
 await commit.onclick();
 assert.deepEqual(h.calls.map(x=>x[0]),["preview","receipt","commit"]);
 const audit=h.button("Перевірити для відновлення архіву");assert.equal(audit.hidden,false);
 await audit.onclick();
 assert.deepEqual(h.calls.map(x=>x[0]),["preview","receipt","commit","enqueue"]);
 assert.equal(audit.hidden,true);
 assert.ok(h.calls.every(x=>x[1]===h.calls[0][1]));
});
test("receipt failure blocks staging commit",async()=>{
 const h=harness({receiptFailure:true});await h.select();
 await h.button("Перевірити перед імпортом").onclick();
 await h.button("Зберегти та імпортувати").onclick();
 assert.deepEqual(h.calls.map(x=>x[0]),["preview","receipt"]);
 assert.equal(h.button("Перевірити для відновлення архіву").hidden,true);
});
test("already imported JSONL can store receipt and enqueue without another commit",async()=>{
 const h=harness({already:true});await h.select();
 await h.button("Перевірити перед імпортом").onclick();
 assert.equal(h.button("Перевірити для відновлення архіву").hidden,false);
 await h.button("Перевірити для відновлення архіву").onclick();
 assert.deepEqual(h.calls.map(x=>x[0]),["preview","receipt","enqueue"]);
});
test("CSV and XLSX confirmation never offers archive restoration",async()=>{
 for(const format of ["csv","xlsx"]){
   const h=harness({format});await h.select();
   await h.button("Перевірити перед імпортом").onclick();
   await h.button("Імпортувати в MySQL").onclick();
   assert.deepEqual(h.calls.map(x=>x[0]),["preview","commit"]);
   assert.equal(h.button("Перевірити для відновлення архіву").hidden,true);
 }
});
