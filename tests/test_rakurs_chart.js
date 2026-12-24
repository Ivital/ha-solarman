"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs"),crypto=require("node:crypto"),path=require("node:path");
const dir=path.join(__dirname,"../deploy/rakurs/standalone/static");
const A=require(path.join(dir,"rakurs-chart.js"));
const vendor=path.join(dir,"vendor/echarts-6.1.0.common.min.js"),bytes=fs.readFileSync(vendor);
assert.equal(crypto.createHash("sha1").update("blob "+bytes.length+"\0").update(bytes).digest("hex"),"437885e997c61f2e037651c7294cf1997347f6c4");
assert.equal(require(vendor).version,"6.1.0");
const t="2026-11-25T00:16:18.000001Z",t2="2026-11-25T00:16:18.000002Z";
assert.equal(A.micros(t2)-A.micros(t),1);
assert.equal(A.micros("2026-11-25T00:16:18Z"),A.micros(t)-1);
assert(Number.isNaN(A.micros("invalid")));
assert.equal(A.nearest([0,1,10],1),1);
assert.equal(A.nearest([0,1,10],6),2);
assert.equal(A.nearest([0,1,10],.5),0);
assert.equal(A.nearest([],1),-1);
assert.equal(A.displayNumber({number:2500,unit:"Вт"},"pv1"),2.5);
assert.equal(A.displayNumber({number:0,unit:"кВт"},"grid"),0);
assert.equal(A.displayNumber({number:-4,unit:"кВт"},"battery"),-4);
assert.equal(A.displayNumber({number:50,unit:"%"},"soc"),50);
assert.equal(A.displayNumber({number:101,unit:"%"},"soc"),null);
assert.equal(A.displayNumber({number:2,unit:"A"},"load"),null);
assert.equal(A.displayNumber(null,"pv1"),null);
const origin=A.micros(t),point=(timestamp,number,unit="кВт")=>({timestamp,number,unit});
const micro=A.lineData([point(t,3),point(t2,4)],origin,"pv1");
assert.deepEqual(micro.data,[[0,3],[1,4]]);
const lone=A.lineData([point(t,0)],origin,"grid");
assert.deepEqual(lone.isolated,[[0,0]]);
const gap=A.lineData([point(t,1),point("2026-11-25T00:16:19.000001Z",2),point("2026-11-25T03:16:18.000001Z",3)],origin,"pv1");
assert.equal(gap.data.filter(p=>p[1]===null).length,1);
assert.deepEqual(gap.isolated,[[10800000000,3]]);
console.log("RAKURS_ECHARTS_VENDOR_MICROSECONDS_GAPS_UNITS=PASS");
// A short run of missing minutes is bridged by a dashed connector; the measured line still breaks.
const base=Date.parse("2026-11-25T00:00:00Z"),minute=n=>new Date(base+n*60000).toISOString(),mo=A.micros(minute(0));
const minutes=values=>values.map((v,n)=>point(minute(n),v));
const bridged=A.lineData(minutes([0,1,2,null,null,null,6,7]),mo,"load",300000000,300000000);
assert.deepEqual(bridged.bridges,[[[120000000,2],[360000000,6]]]);
assert.equal(bridged.data.filter(p=>p[1]===null).length,3);
assert.deepEqual(A.lineData(minutes([0,1,2,null,null,null,6,7]),mo,"load",300000000).bridges,[]);
assert.deepEqual(A.lineData(minutes([0,1,2,null,null,null,null,null,8,9]),mo,"load",300000000,300000000).bridges,[]);
assert.deepEqual(A.lineData(minutes([null,1,2,3,null]),mo,"load",300000000,300000000).bridges,[]);
assert.deepEqual(A.lineData(minutes([1,null,3,null,null,6]),mo,"load",300000000,300000000).bridges,[[[0,1],[120000000,3]],[[120000000,3],[300000000,6]]]);
console.log("RAKURS_CHART_SHORT_GAP_BRIDGE=PASS");

const cursor="2026-11-25T00:17:48.000001Z";
assert.equal(A.priorPoint([point(t,0),point(t2,4)],t).number,0);
assert.equal(A.priorPoint([point(t2,4)],t),null);
assert.equal(A.priorPoint([point(t,0)],cursor).number,0);
assert.equal(A.priorPoint([point(t,0)],"2026-11-25T00:17:48.000002Z"),null);
assert.equal(A.priorPoint([point(t,0),point(t2,4)],cursor).number,4);
assert.equal(A.lagLabel(point(t,0),t2)," · −<1 с");
assert.equal(A.lagLabel(point(t,0),cursor)," · −90 с");
assert.equal(A.lagLabel(point(t,0),t),"");
console.log("RAKURS_CURSOR_CAUSAL_MICROSECOND_BOUNDARY=PASS");
{
 // Preliminary tail: only the last two minutes of a one-minute series are split off and drawn dashed.
 const base=A.micros("2026-12-24T00:00:00.000000Z"),min=60000000;
 const stamp=n=>new Date(Date.parse("2026-12-24T00:00:00.000Z")+n*60000).toISOString().replace("Z","000Z");
 const minutes=Array.from({length:6},(_,n)=>point(stamp(n),n));
 const split=A.lineData(minutes,base,"pv1",300000000,300000000,3*min);
 assert.deepEqual(split.data.map(p=>p[0]),[0,min,2*min]);
 assert.deepEqual(split.tail.map(p=>p[0]),[2*min,3*min,4*min,5*min],"the tail starts at the last solid point so the line stays connected");
 // A five-minute grid is never split, and an absent threshold keeps the old behaviour.
 const coarse=Array.from({length:6},(_,n)=>point(stamp(n*5),n));
 assert.equal(A.lineData(coarse,base,"pv1",300000000,300000000,20*min).tail.length,0);
 assert.equal(A.lineData(minutes,base,"pv1",300000000,300000000).tail.length,0);
 assert.equal(A.lineData(minutes,base,"pv1",300000000,300000000,0).tail.length,0,"a window that starts inside the tail has nothing to split");
 console.log("RAKURS_CHART_PRELIMINARY_TAIL=PASS");
}
