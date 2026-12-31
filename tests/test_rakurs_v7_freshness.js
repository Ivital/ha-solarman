"use strict";
// Header freshness strip on «Огляд»: the page refreshes every 30 s, so data that was fresh
// when fetched must not flip to «Дані застаріли» before the next refresh arrives.
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm"),assert=require("node:assert/strict");
const win={localStorage:{getItem:()=>null,setItem(){}},matchMedia:()=>({matches:false,addEventListener(){},addListener(){}})};
const context={window:win,document:{},navigator:{},console};vm.createContext(context);
const read=f=>fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static",f),"utf8");
vm.runInContext(read("rakurs-v7-model.js"),context);
vm.runInContext(read("rakurs-v7.js"),context);
const verdict=win.RakursV7.freshnessVerdict;
assert.equal(typeof verdict,"function","freshnessVerdict is exported");
const at=text=>Date.parse(text);
// Observed 31.12.2026: collector 13:26:01, live frame 13:26:10, page looked at 13:26:34 / 13:26:39.
const collector={last_success_utc:"2026-12-31 11:26:01.000000",interval_seconds:30};
const live={data_state:"live",updated_at_utc:"2026-12-31T11:26:10.558166Z"};
let v=verdict({collector,snapshot:live,nowMs:at("2026-12-31T11:26:39Z")});
assert.equal(v.stampMs,at("2026-12-31T11:26:10.558Z"),"newest stamp wins (live frame)");
assert.equal(Math.round(v.ageMs/1000),28);
assert.equal(v.limitMs,60000,"30 s data limit plus one 30 s page refresh");
assert.equal(v.fresh,true);
// Just before the next page refresh the data is still fresh.
v=verdict({collector,snapshot:live,nowMs:at("2026-12-31T11:27:05Z")});
assert.equal(v.fresh,true,"55 s after the frame, a refresh is still due");
// A missed refresh (more than one cycle late) shows stale.
v=verdict({collector,snapshot:live,nowMs:at("2026-12-31T11:27:20Z")});
assert.equal(v.fresh,false,"70 s old means the page missed a refresh or polling lags");
// Collector newer than the frame: its stamp is used.
v=verdict({collector:{last_success_utc:"2026-12-31T11:26:20Z"},snapshot:live,nowMs:at("2026-12-31T11:26:30Z")});
assert.equal(v.stampMs,at("2026-12-31T11:26:20Z"));
// A slower poll interval widens the limit.
v=verdict({collector:{last_success_utc:"2026-12-31T11:26:00Z",interval_seconds:60},snapshot:null,nowMs:at("2026-12-31T11:27:20Z")});
assert.equal(v.limitMs,90000);assert.equal(v.fresh,true);
// An old frame (the model calls it archive) keeps its age and is judged stale by it.
v=verdict({collector:null,snapshot:{data_state:"archive",updated_at_utc:"2026-12-31T11:20:00Z"},nowMs:at("2026-12-31T11:26:31Z")});
assert.equal(v.stampMs,at("2026-12-31T11:20:00Z"));assert.equal(v.fresh,false);
// No stamp at all: nothing to show.
v=verdict({collector:{},snapshot:{},nowMs:at("2026-12-31T11:26:31Z")});
assert.ok(!Number.isFinite(v.stampMs));assert.equal(v.fresh,false);
// Live frame alone still works when the collector stamp is missing.
v=verdict({collector:{},snapshot:live,nowMs:at("2026-12-31T11:26:20Z")});
assert.equal(v.fresh,true);
// The strip no longer carries its own 30 s threshold.
const source=read("rakurs-v7.js");
assert.ok(!/const FRESH_DATA_MS=30000;\n\s*const freshness=/.test(source),"render() uses freshnessVerdict");
assert.ok(source.includes("freshnessVerdict({collector:config.status?.collector,snapshot:snap"));
console.log("rakurs v7 freshness: ok");
