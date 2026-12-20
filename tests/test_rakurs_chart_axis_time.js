"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const charts=require("../deploy/rakurs/standalone/static/rakurs-product-charts.js");

// A 24-hour range can cross Kyiv midnight, so chart ticks must keep the date
// on both sides of midnight. The overview and parallel charts share this API.
const start=Date.parse("2026-12-20T19:00:00Z");
const end=Date.parse("2026-12-20T22:00:00Z");
const before=charts.formatAxisTime(Date.parse("2026-12-20T21:00:00Z"),start,end);
const after=charts.formatAxisTime(end,start,end);
assert.match(before,/20\.12/);
assert.match(before,/23:00/);
assert.match(after,/21\.12/);
assert.match(after,/00:00/);

// Same-day ranges stay compact while retaining the Kyiv wall clock.
const compact=charts.formatAxisTime(Date.parse("2026-12-20T20:00:00Z"),start,Date.parse("2026-12-20T21:00:00Z"));
assert.match(compact,/22:00/);
assert.doesNotMatch(compact,/20\.12/);
assert.equal(charts.formatAxisTime("invalid",start,end),"—");

const root=path.join(__dirname,"../deploy/rakurs/standalone/static");
const chartSource=fs.readFileSync(path.join(root,"rakurs-product-charts.js"),"utf8");
const parallelSource=fs.readFileSync(path.join(root,"rakurs-parallel-routes.js"),"utf8");
assert.match(chartSource,/formatter:v=>formatAxisTime\(\(origin\+v\)\/1000,origin\/1000,\(origin\+max\)\/1000\)/);
assert.match(parallelSource,/formatAxisTime\?formatAxisTime\(t,from,to\)/);
console.log("RAKURS_CHART_AXIS_KYIV_MIDNIGHT_AND_COMPACT_LABELS=PASS");
