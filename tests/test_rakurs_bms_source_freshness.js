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
