"use strict";
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm"),assert=require("node:assert/strict");
const context={window:{}};vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-equipment-routes.js"),"utf8"),context);
const {inverterDiagnosticCatalog,equipmentFreshness,inverterDiagnosticMessages}=context.window.RakursEquipmentRoutes;
const now=Date.parse("2026-12-20T00:00:00Z"),stamp=new Date(now-10000).toISOString();
const field=(key,kind,addresses,value,over={})=>({key,kind,addresses,value,unit:kind==="power"?"W":null,fc:3,state:"fresh",age_seconds:10,
 age_limit_seconds:key<"p3_0100"?300:120,observed_at_utc:stamp,frame_id:11,poll_id:12,mapping_revision:"a".repeat(64),...over});
const data={method:"device-diagnostics-archive-v1",data_source:"mysql",scope:"inverter",slot:1,device_key:"deye_inverter_1",transport_unit_id:1,
 atomic_snapshot:false,firmware_semantics_verified:false,physical_state_verified:false,control_commands:false,
 fields:{
 p3_0004:field("p3_0004","serial",[3,4,5,6,7],"SERIAL1"),
 p3_0002:field("p3_0002","address",[1],"1"),
 p3_0010:field("p3_0010","power",[20,21],"20000"),
 p3_0011:field("p3_0011","count",[22],"2"),
 p3_0012:field("p3_0012","count",[22],"3"),
 p3_0146:field("p3_0146","state",[500],"99"),
 p3_0151:field("p3_0151","mask",[553,554],"0x00000000",{active_bits:[]}),
 p3_0152:field("p3_0152","mask",[555,556,557,558],"0x8000000000000001",{active_bits:[0,63]})
 }};
const {values,states}=inverterDiagnosticCatalog(data,1);
assert.equal(values.inverter_serial.raw_value,"SERIAL1");
assert.equal(values.inverter_address.raw_value,"Регістр 1: 1 · Unit ID 1");
assert.equal(values.inverter_power_rated.value_decimal,20);
assert.equal(values.inverter_power_rated.unit,"кВт");
assert.equal(values.inverter_mppts.value_decimal,2);
assert.equal(values.inverter_phases.value_decimal,3);
assert.equal(values.inverter_status.raw_value,"Код 99");
assert.equal(values.inverter_status.physical_state_verified,false);
assert.equal(values.inverter_alarm.raw_value,"0x00000000");
assert.equal(values.inverter_fault.raw_value,"0x8000000000000001");
assert.equal(states.inverter_control_fw,"missing");
assert.equal(equipmentFreshness(values.inverter_serial,true,now+180000),"recorded");
assert.equal(equipmentFreshness(values.inverter_serial,true,now+310000),"stale");
assert.equal(equipmentFreshness(values.inverter_status,true,now+130000),"stale");
for(const bad of [{...data,slot:2},{...data,device_key:"deye_inverter_2"},{...data,physical_state_verified:true},{...data,control_commands:true}]){
 assert.equal(Object.keys(inverterDiagnosticCatalog(bad,1).values).length,0);
}
for(const bad of [{fc:4},{addresses:[500]},{active_bits:[0]},{state:"unverified"},{mapping_revision:"bad"}]){
 const altered={...data,fields:{...data.fields,p3_0152:{...data.fields.p3_0152,...bad}}};
 assert.equal(inverterDiagnosticCatalog(altered,1).values.inverter_fault,undefined);
}
const archived={...data,fields:{...data.fields,p3_0146:{...data.fields.p3_0146,state:"archived",age_seconds:121,observed_at_utc:new Date(now-121000).toISOString()}}};
assert.equal(equipmentFreshness(inverterDiagnosticCatalog(archived,1).values.inverter_status,true,now),"stale");
assert.equal(inverterDiagnosticCatalog({...data,fields:{...data.fields,p3_0011:field("p3_0011","count",[22],"0x02")}},1).values.inverter_mppts,undefined);
// A02: the only alarm recorded on the site (2026-12-08) had raw registers [0, 0x8000]: R554 bit 15,
// decoded as mask bit 31 = parallel communication quality (Deye protocol, warning word 2 bit 15).
const alarm=inverterDiagnosticMessages("inverter_alarm",{raw_value:"0x80000000"});
assert.equal(alarm.length,1);
assert.match(alarm[0].title,/паралельн/);
assert.match(alarm[0].detail,/Регістр 554 · біт 15/);
const first=inverterDiagnosticMessages("inverter_alarm",{raw_value:"0x00000006"}).map(m=>m.title+"|"+m.detail);
assert.ok(first[0].includes("вентилятора")&&first[0].includes("Регістр 553 · біт 1"));
assert.ok(first[1].includes("фаз")&&first[1].includes("Регістр 553 · біт 2"));
const battery=inverterDiagnosticMessages("inverter_alarm",{raw_value:"0x40000000"});
assert.ok(battery[0].title.includes("АКБ")&&battery[0].detail.includes("Регістр 554 · біт 14"));
// Fault word 1 is R555 bit 0 (F01), word 4 is R558 (F49..F64).
assert.ok(inverterDiagnosticMessages("inverter_fault",{raw_value:"0x0000000000000001"})[0].detail.includes("Регістр 555 · біт 0"));
assert.ok(inverterDiagnosticMessages("inverter_fault",{raw_value:"0x8000000000000000"})[0].detail.includes("Регістр 558 · біт 15"));
console.log("RAKURS_INVERTER_DIAGNOSTIC_CATALOG_PROVENANCE=PASS");
