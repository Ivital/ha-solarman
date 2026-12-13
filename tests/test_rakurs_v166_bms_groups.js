"use strict";
const assert=require("node:assert/strict");
global.window={};
require("../deploy/rakurs/standalone/static/rakurs-equipment-routes.js");
const {moduleArchive,cellMillivolts,stampOrder}=window.RakursEquipmentRoutes;
const base={scope:"modules-v1",device_key:"master",source_slot:1,module_identity_verified:false,
  groups:[],values:{},observed:0,excluded:{}};
assert.equal(moduleArchive(base,"master"),base);
const row={signal_key:"bms_20_cycles",quality:"good",unit:"",value_decimal:"0.000000000",observed_at_utc:"2026-12-05T00:00:01Z"};
const group={...base,groups:[20],observed:2,excluded:{unit:1},values:{[row.signal_key]:row}};
assert.equal(moduleArchive(group,"master"),group);
assert.equal(moduleArchive(group,"other"),null);
for(const change of [{source_slot:2},{module_identity_verified:true},{observed:1},{groups:[1]},{groups:[20,20]},{excluded:{unit:-1}}])
  assert.equal(moduleArchive({...group,...change},"master"),null);
for(const change of [{quality:"generated"},{value_decimal:""},{value_decimal:null},{observed_at_utc:null},{signal_key:"bms_21_cycles"},{signal_key:"bms_20_cell_65_voltage"}]){
  const r={...row,...change};
  assert.equal(moduleArchive({...group,values:{[r.signal_key]:r}},"master"),null);
}
assert.equal(cellMillivolts({unit:"mV",value_decimal:"3350"})-cellMillivolts({unit:"В",value_decimal:"3.31"}),40);
assert.equal(cellMillivolts({unit:"A",value_decimal:"100"}),null);
assert.ok(stampOrder("2026-12-05T00:00:01Z")<stampOrder("2026-12-05T00:00:01.000001Z"));
console.log("V166_BMS_ARCHIVE_GROUPS=PASS");

const {moduleCatalogState}=window.RakursEquipmentRoutes;
const exact={...group,catalog_count:3,without_sample:1,inventory:{bms_20_cycles:{state:"observed"},bms_2_voltage:{state:"excluded",reason:"unit"},bms_3_voltage:{state:"missing"}}};
assert.equal(moduleArchive(exact,"master"),exact);
assert.equal(moduleCatalogState(exact,"bms_3_voltage",null),"missing");
assert.equal(moduleCatalogState(exact,"bms_2_voltage",null),"excluded");
assert.equal(moduleCatalogState(exact,"bms_4_voltage",null),"not_checked");
assert.equal(moduleCatalogState(exact,"bms_20_cycles",row,Date.parse(row.observed_at_utc)),"recorded");
assert.equal(moduleArchive({...exact,without_sample:2},"master"),null);
console.log("BMS_EXACT_MODULE_INVENTORY=PASS");
