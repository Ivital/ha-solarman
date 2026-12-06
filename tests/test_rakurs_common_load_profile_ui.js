"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path");
const root=process.argv[2]||path.resolve(__dirname,"../deploy/rakurs/standalone");
const charts=require(path.join(root,"static/rakurs-product-charts.js"));
const first="2026-12-06T00:00:00.000000Z", gap="2026-12-06T00:05:00.000000Z", last="2026-12-06T00:10:00.000000Z", end="2026-12-06T00:15:00.000000Z";
const make=(a,b,mid,v)=>({observed_at_utc:mid,interval_start_utc:a,interval_end_utc:b,source_kind:"common_interval_mean",value_decimal:v});
const rows=[make(first,gap,"2026-12-06T00:02:30Z",0),make(gap,last,"2026-12-06T00:07:30Z",null),make(last,end,"2026-12-06T00:12:30Z","4.25")];
const at=t=>charts.intervalSample(rows,charts.micros(t));
assert.equal(at(first),rows[0]);
assert.equal(at("2026-12-06T00:04:59.999999Z"),rows[0]);
assert.equal(at(gap),null);
assert.equal(at("2026-12-06T00:09:59.999999Z"),null);
assert.equal(at(last),rows[2]);
assert.equal(at(end),null);
assert.equal(charts.intervalSample(rows,NaN),null);
const points=charts.points(rows,charts.micros(first),301000);
assert.deepEqual(points.data.map(p=>p[1]),[0,null,4.25]);
const route=fs.readFileSync(path.join(root,"static/rakurs-equipment-routes.js"),"utf8").split("async function renderLoadProfile(")[1].split("async function renderGridDay(")[0];
assert.ok(route.includes("/load/profile?net=1&day="));
assert.ok(route.includes("intervalSelection:true"));
assert.ok(route.includes("archive.disabled=true"));
assert.ok(!route.includes("openArchivePoint("));
assert.ok(route.includes('f.state==="full"?f.v[0]:null'));
assert.ok(route.includes('const peak=valid.reduce'));
for(const f of ["app.js","app-stable-20261124.js"]){
  assert.equal(fs.readFileSync(path.join(root,"static",f),"utf8"),fs.readFileSync(path.join(root,"static/app-parallel-twin-20261125.js"),"utf8"));
}
console.log("COMMON_LOAD_PROFILE_UI_CONTRACT=PASS");
