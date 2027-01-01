"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");
const sandbox={window:{}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-equipment-routes.js"),"utf8"),sandbox);
const current=sandbox.window.RakursEquipmentRoutes.currentBatteryReport;
const now=Date.parse("2026-12-06T15:00:00Z");
const reading=(value,unit,age=0)=>({value_decimal:value,unit,quality:"good",ingest_source:"rakurs_verified_decoder",observed_at_utc:new Date(now-age).toISOString()});
const values={battery_soc:reading(82,"%"),battery_soh:reading(0,"%"),
  battery_temperature:reading(18,"°C"),battery_power:reading(3,"кВт"),
  bms_voltage:reading(52.8,"В"),bms_max_charge_current:reading(0,"А"),
  bms_max_discharge_current:reading(165,"А")};
let out=current(values,now);
assert.equal(out.battery_soc.value_decimal,82);
assert.equal(out.battery_soh,undefined);
assert.equal(out.bms_max_charge_current.value_decimal,0);
assert.equal(out.battery_power.report_only,true);
assert.equal(values.battery_power.report_only,undefined);
out=current({...values,bms_voltage:reading(0,"В")},now);
assert.equal(out.bms_voltage,undefined);
assert.equal(out.bms_max_charge_current,undefined);
assert.equal(out.bms_max_discharge_current,undefined);
for(const age of [120001,-1]){
  assert.equal(current({battery_soc:reading(82,"%",age)},now).battery_soc,undefined);
}
assert.equal(current({battery_soc:reading(82,"%",120000)},now).battery_soc.value_decimal,82);
for(const source of ["legacy_import","rakurs_full_scan",undefined]){
  assert.equal(current({battery_soc:{...values.battery_soc,ingest_source:source}},now).battery_soc,undefined);
}
for(const value of [null,"",true,NaN,101,-1]){
  assert.equal(current({battery_soc:reading(value,"%")},now).battery_soc,undefined);
}
assert.equal(current({battery_soc:{...values.battery_soc,observed_at_utc:null}},now).battery_soc,undefined);
assert.equal(current({battery_soc:{...values.battery_soc,quality:"generated"}},now).battery_soc,undefined);
assert.equal(current({battery_soc:reading(0,"%")},now).battery_soc.value_decimal,0);
assert.equal(current({battery_soc:reading(82,"V")},now).battery_soc,undefined);
console.log("BMS_SOURCE_FRESHNESS=PASS");

const {batteryCatalogState,bmsComparison}=sandbox.window.RakursEquipmentRoutes;
assert.equal(batteryCatalogState(null,false,now),"not_checked");
assert.equal(batteryCatalogState(null,true,now),"missing");
assert.equal(batteryCatalogState(reading(0,"А"),true,now),"recorded");
assert.equal(batteryCatalogState(reading(0,"А",120001),true,now),"stale");
for(const row of [reading(null,"А"),reading(0,"А",-1),{...reading(0,"А"),quality:"generated"}])
  assert.equal(batteryCatalogState(row,true,now),"excluded");
const master=(v,u,age=0)=>({...reading(v,u,age),source_slot:1,source_scope:"shared_bms"});
const comparisons={battery_soc:reading(80,"%"),bms_soc:master(81,"%"),battery_voltage:reading(52,"В",6000),bms_voltage:master(52.8,"В"),
  battery_temperature:reading(20,"°C"),bms_temperature:master(20,"°C",120001)};
let c=bmsComparison(comparisons,now);
assert.equal(c[0].state,"aligned");assert.equal(c[0].delta,1);
assert.equal(c[1].state,"different_time");assert.equal(c[1].delta,null);
// Inverter and BMS frames of one poll are 1–2 s apart; up to 5 s counts as one moment.
assert.equal(bmsComparison({...comparisons,battery_voltage:reading(52,"В",1400)},now)[1].state,"aligned");
assert.equal(c[2].state,"missing");assert.equal(c[2].delta,null);
c=bmsComparison({...comparisons,bms_soc:master(80,"%")},now);assert.equal(c[0].delta,0);
console.log("BMS_CATALOG_AND_ALIGNED_COMPARISON=PASS");
