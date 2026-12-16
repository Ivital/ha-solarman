"use strict";
// Browser-free regression test for mobile-only navigation. No network or devices.
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");
const root=path.join(__dirname,"../deploy/rakurs/standalone");
const html=fs.readFileSync(path.join(root,"templates/index.html"),"utf8");
const css=fs.readFileSync(path.join(root,"static/rakurs-mobile-nav-20261126.css"),"utf8");
const boardCss=fs.readFileSync(path.join(root,"static/rakurs-energy-board-20261126.css"),"utf8");
const source=fs.readFileSync(path.join(root,"static/rakurs-mobile-nav-20261126.js"),"utf8");
const dashboard=fs.readFileSync(path.join(root,"static/app-parallel-twin-20261125.js"),"utf8");

class E {
  constructor(tag,doc){
    this.tagName=tag;this.doc=doc;this.childNodes=[];this.listeners={};
    this.attributes={};this.dataset={};this.className="";
    this.textContent="";this.hidden=false;this.value="";this.href="";
    const self=this;
    this.classList={
      toggle(cls,force){
        const set=new Set(self.className.split(/\s+/).filter(Boolean));
        if(force===undefined ? !set.has(cls) : force)set.add(cls);
        else set.delete(cls);
        self.className=Array.from(set).join(" ");
      },
      contains(cls){return self.className.split(/\s+/).includes(cls);}
    };
  }
  appendChild(e){this.childNodes.push(e);return e;}
  append(...elements){this.childNodes.push(...elements);}
  setAttribute(name,value){this.attributes[name]=String(value);}
  getAttribute(name){return this.attributes[name]??null;}
  removeAttribute(name){delete this.attributes[name];}
  addEventListener(name,callback){(this.listeners[name]??=[]).push(callback);}
  trigger(name,event={}){for(const cb of this.listeners[name]||[])cb(event);}
  focus(){this.doc.activeElement=this;}
  querySelectorAll(query){
    const descendants=(node)=>node.childNodes.flatMap(child=>[child,...descendants(child)]);
    if(query==="a[data-route]")return descendants(this).filter(
      x=>x.tagName==="a"&&Boolean(x.dataset.route));
    throw Error("Unexpected selector "+query);
  }
}
const document={
  readyState:"complete",activeElement:null,listeners:{},
  elements:new Map(),body:null,
  createElement(tag){return new E(tag,this);},
  getElementById(id){return this.elements.get(id)||null;},
  addEventListener(name,callback){(this.listeners[name]??=[]).push(callback);},
  trigger(name,event){for(const cb of this.listeners[name]||[])cb(event);}
};
document.body=new E("body",document);
const el=id=>{const item=document.createElement(id==="mobile-more"||id==="mobile-pages-close"?"button":"div");document.elements.set(id,item);return item;};
const tabs=el("mobile-tabs"),more=el("mobile-more"),panel=el("mobile-pages");
const back=el("mobile-route-back");
const overlay=el("mobile-pages-backdrop"),close=el("mobile-pages-close");
const list=el("mobile-page-list");
panel.hidden=true;overlay.hidden=true;
for(const route of ["overview","parallel","pv","history"]){
  const a=document.createElement("a");a.dataset.route=route;a.href="#/"+route;tabs.appendChild(a);
}
tabs.appendChild(more);
const events={};let scrolled=0,desktopChange=null;
const win={
  document,location:{hash:"#/overview"},
  addEventListener(name,cb){events[name]=cb;},
  scrollTo(){scrolled++;},
  matchMedia(){return {addEventListener(name,cb){if(name==="change")desktopChange=cb;}}}
};
vm.runInNewContext(source,{window:win},{filename:"rakurs-mobile-nav-20261126.js"});
const nav=win.RakursMobileNavigation;
assert(nav,"Dedicated mobile nav must initialize");
assert.equal(tabs.getAttribute("data-ready"),"true");
assert.equal(nav.routeOf("#/not-a-route"),"overview");
assert.equal(nav.routeOf("#/grid"),"grid");
const menuLinks=list.childNodes.flatMap(group=>group.childNodes.filter(item=>item.tagName==="a"));
const routes=nav.groups.flatMap(g=>g[1].map(item=>item[0]));
assert.equal(menuLinks.length,15,"All 15 existing pages must be accessible on mobile");
assert.equal(new Set(routes).size,15);
const dashboardRoutes=Array.from(
  dashboard.match(/const views = \[([\s\S]*?)\];/)[1].matchAll(/\["([^"]+)",/g),
  m=>m[1]);
// The admin-only intake is reached through Settings, not the public menu.
const nestedAdminRoutes=["jsonl-review"];
for(const route of nestedAdminRoutes){
  assert.equal(nav.routeOf("#/"+route),route,"Nested admin route must resolve");
  assert(!menuLinks.some(a=>a.dataset.route===route),"Admin route must stay out of public menu");
}
assert.deepEqual([...routes,...nestedAdminRoutes].sort(),dashboardRoutes.sort(),
  "Mobile navigation plus nested admin routes must cover exactly the desktop router's routes");
win.location.hash="#/jsonl-review";events.hashchange();
assert(more.getAttribute("aria-label").includes("Приймання JSONL"));
back.trigger("click");events.hashchange();
assert.equal(win.location.hash,"#/overview");
assert(back.hidden&&back.disabled);
assert.equal(tabs.childNodes.filter(e=>e.tagName==="a").length,4);
assert(tabs.childNodes[0].classList.contains("is-active"));
assert.equal(tabs.childNodes[0].getAttribute("aria-current"),"page");
assert(panel.hidden&&overlay.hidden);
assert.equal(back.hidden,true,"Back must be hidden on initial overview");
assert.equal(back.disabled,true);

document.activeElement=more;
more.trigger("click");
assert.equal(panel.hidden,false);
assert.equal(overlay.hidden,false);
assert.equal(more.getAttribute("aria-expanded"),"true");
assert(document.body.classList.contains("mobile-menu-open"));
assert.equal(document.activeElement,close,"Close receives focus without opening a keyboard");
assert.equal(menuLinks.filter(a=>!a.hidden).length,15);
assert(!document.getElementById("mobile-pages-search"));
let prevented=false;
document.trigger("keydown",{key:"Escape",preventDefault(){prevented=true;}});
assert(prevented&&panel.hidden&&overlay.hidden);
assert.equal(more.getAttribute("aria-expanded"),"false");
assert(!document.body.classList.contains("mobile-menu-open"));
assert.equal(document.activeElement,more,"Escape restores focus");

more.trigger("click");
const battery=menuLinks.find(a=>a.dataset.route==="battery");
assert(!battery.hidden);
battery.trigger("click");
assert(panel.hidden,"Navigating from sheet must close it");
assert.equal(document.activeElement,more,"Choosing a route restores focus to visible navigation");
win.location.hash="#/battery";events.hashchange();
assert.equal(back.hidden,false);
assert.equal(back.disabled,false);
assert.equal(back.getAttribute("aria-label"),"Назад: Огляд");
assert(more.classList.contains("is-active"),"Unpinned page activates More tab");
assert(more.getAttribute("aria-label").includes("Акумулятор"));
assert.equal(battery.getAttribute("aria-current"),"page");
assert(tabs.childNodes.slice(0,4).every(a=>a.getAttribute("aria-current")===null));
assert(scrolled>0,"Switching pages moves back to top");
win.location.hash="#/parallel";events.hashchange();
assert(tabs.childNodes[1].classList.contains("is-active"));
assert.equal(tabs.childNodes[1].getAttribute("aria-current"),"page");
assert(!more.classList.contains("is-active"));
assert.equal(battery.getAttribute("aria-current"),null);
assert.equal(back.getAttribute("aria-label"),"Назад: Акумулятор");
back.trigger("click");
assert.equal(win.location.hash,"#/battery");
events.hashchange();
assert.equal(back.getAttribute("aria-label"),"Назад: Огляд",
  "Back to previous mobile route without leaving Rakurs");
assert(more.classList.contains("is-active"));
back.trigger("click");
assert.equal(win.location.hash,"#/overview");
events.hashchange();
assert(back.hidden&&back.disabled,"Returning to overview clears navigation trail");
assert(tabs.childNodes[0].classList.contains("is-active"));
console.log("MOBILE_NAV_IN_APP_BACK_TRAIL_NO_EXTERNAL_EXIT=PASS");
console.log("MOBILE_NAV_15_ROUTES_AND_ACTIVE_TAB=PASS");

more.trigger("click");
overlay.trigger("click");
assert(panel.hidden && overlay.hidden);
more.trigger("click");
close.trigger("click");
assert(panel.hidden && overlay.hidden);
more.trigger("click");
const last=menuLinks.at(-1);
last.focus();let trapped=false;
document.trigger("keydown",{key:"Tab",shiftKey:false,preventDefault(){trapped=true;}});
assert(trapped&&document.activeElement===close,"Tab must wrap inside the open sheet");
close.focus();trapped=false;
document.trigger("keydown",{key:"Tab",shiftKey:true,preventDefault(){trapped=true;}});
assert(trapped&&document.activeElement===last,"Shift-Tab must wrap inside the sheet");
desktopChange({matches:true});
assert(panel.hidden,"Switching to desktop closes the mobile overlay");
console.log("MOBILE_NAV_NO_SEARCH_SHEET_ESCAPE_FOCUS_TRAP=PASS");

nav.init();
assert.equal(menuLinks.length,15);
assert.equal(list.childNodes.filter(e=>e.className==="mobile-menu-group").length,3,
  "Repeated setup must not duplicate groups");
console.log("MOBILE_NAV_IDEMPOTENT=PASS");

for(const fragment of [
  'id="mobile-tabs"','id="mobile-more"','id="mobile-pages"',
  'id="mobile-pages-close"',
  'role="dialog" aria-modal="true"','aria-controls="mobile-pages"',
  'id="mobile-route-back"'
])assert(html.includes(fragment),"Missing HTML mobile navigation element: "+fragment);
assert(/src="\/static\/rakurs-mobile-nav-20261126\.js\?v=git-[0-9a-f]{16}"/.test(html),"Mobile navigation requires a content-derived cache key");
assert(/href="\/static\/rakurs-overview\.bundle\.css\?v=git-[0-9a-f]{16}"/.test(html),"Overview CSS requires a content-derived cache key");
for(const route of ["overview","parallel","pv","history"])
  assert(html.includes('data-route="'+route+'" href="#/'+route+'"'));
assert(html.indexOf("rakurs-mobile-nav-20261126.js")>html.indexOf("app-parallel-twin-20261125.js"),
  "Navigation must initialize after the main dashboard script");
assert(!html.includes("mobile-pages-search")&&!source.includes("mobile-pages-search")&&!css.includes("mobile-pages-search"),"Remove section search markup, behavior and styles");
assert(css.includes("@media(max-width:760px)")&&css.includes(".sidebar{display:none!important}"));
assert(css.includes("env(safe-area-inset-bottom"));
assert(css.includes("max-height:min(72dvh,650px)"));
assert(css.includes(".mobile-route-back:not([hidden])"));
assert(css.includes("body[data-theme] #content>*"));
assert(css.includes("@keyframes rakurs-page-enter"));
assert(css.includes("@keyframes rakurs-mobile-sheet-in"));
assert(css.includes("@media(prefers-reduced-motion:reduce)"));
assert(boardCss.includes("grid-template-rows:min-content!important"));
assert(boardCss.includes("min-height:74px!important"));
assert(boardCss.includes("grid-template-rows:37px!important"));
assert(!html.includes("/static/rakurs-energy-board-20261126.css"));
assert(!html.includes("/static/rakurs-energy-board-20261126.js"));
assert(html.includes("/static/rakurs-v7.js"));
assert(boardCss.includes("/* PREMIUM FLOW V3"));
assert(boardCss.includes("gap:0!important;") && boardCss.includes(".energy-board-output-row::before"));
console.log("MOBILE_NAV_COMPACT_PV_AND_SMOOTH_PAGE_TRANSITIONS=PASS");
assert(css.includes(".workarea")&&css.includes("padding-bottom:calc(76px"));
assert(css.includes(".mobile-tabs a.is-active"));
assert(css.includes("@media(min-width:761px)"));
assert(css.includes("prefers-reduced-motion"));
assert(!/\bfetch\s*\(|\bXMLHttpRequest\b|\bPOST\b/.test(source),
  "Navigation must not issue network writes");
console.log("MOBILE_NAV_RESPONSIVE_SAFE_AREA_READ_ONLY=PASS");
