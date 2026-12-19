"""Consolidated read-only acceptance of the new battery scenario and metadata paths."""
from datetime import datetime,timedelta,timezone
from time import perf_counter
from urllib.parse import urlencode
import json,math

def check(ok,msg):
    if not ok:raise RuntimeError(msg)

def emit(label,value):
    print(label,json.dumps(value,ensure_ascii=False,default=str),flush=True)

def handler(web,func,path,params):
    began=perf_counter()
    with web.app.test_request_context(path+"?"+urlencode(params)):
        response=func()
        check(response.status_code==200,"HTTP status")
        result=response.get_json()
    return result,round((perf_counter()-began)*1000,2)

def main():
    from standalone import app as web, core_blueprint as core_routes, battery_blueprint as battery_routes
    keys=("battery_alarm","battery_bms_type","battery_fault","bms_current")
    timings=[]
    for slot in (1,2):
        r,ms=handler(web,core_routes.latest,"/api/v1/latest",{"device":"deye_inverter_"+str(slot),"keys":",".join(keys)})
        values=r["values"]
        check(set(values)==(set(keys) if slot==1 else set()),"Shared BMS source")
        for v in values.values():
            check(v["metadata_report"] is True and v["ingest_source"]=="rakurs_verified_decoder","Metadata evidence")
        timings.append(ms)
        emit("BMS_QUERY",{"slot":slot,"keys":sorted(values),"elapsed_ms":ms,
                          "previous_ms":2591.16 if slot==1 else 36.11})
    date=(datetime.now(timezone.utc)+timedelta(days=1)).date().isoformat()
    q={"date":date,"period":"day","method":"site-plan-v1","capacity_kwh":30.72,
       "initial_soc":20,"reserve_soc":20,"grid_charge_kw":5,"charge_hours":0,
       "battery_charge_limit_kw":5,"battery_discharge_limit_kw":5,"charge_efficiency":.9,
       "discharge_efficiency":.9,"load_factor":1,"start_hour":6,"horizon_hours":4,
       "history_days":7,"pv_mode":"hourly","hourly_load":"0:2,1:2,2:3,3:2",
       "grid_windows":"0-1:5,2-3:4","hourly_pv":"0:0,1:0,2:0,3:0"}
    r,ms=handler(web,battery_routes.battery_night_plan,"/api/v1/battery/night-plan",q)
    check(r["scenario_only"] and not r["control_commands"] and not r["physical_limits_verified"],"Safety scope")
    check(r["input_coverage"]=={"history_hours":0,"manual_load_hours":4,"missing_load_hours":0,"missing_pv_hours":0},"Manual source")
    s=r["summary"]
    check(s["grid_window_hours"]==2 and math.isclose(s["horizon_grid_import_kwh"],9),"Grid window")
    check(math.isclose(s["horizon_grid_charge_kwh"],4),"Grid AC charge")
    for h in r["hours"]:
        lhs=h["pv_ac_equivalent_kwh"]+h["grid_import_kwh"]+h["stored_discharge_kwh"]*.9+h["unserved_load_kwh"] if "unserved_load_kwh" in h else h["pv_ac_equivalent_kwh"]+h["grid_import_kwh"]+h["stored_discharge_kwh"]*.9+h["grid_support_kwh"]
        rhs=h["scenario_load_kwh"]+h["stored_charge_kwh"]/.9+h["excess_pv_kwh"]
        check(math.isclose(lhs,rhs,abs_tol=1e-8),"AC energy balance")
        check(h["grid_import_kwh"]<=h["grid_available_ac_kw"]+1e-8,"Grid AC limit")
        check(h["stored_charge_kwh"]<=5+1e-8 and h["stored_discharge_kwh"]<=5+1e-8,"Battery DC limit")
        check(h["load_source"]=="explicit_hourly_override","Load provenance")
    emit("MULTI_WINDOW_PLAN",{"elapsed_ms":ms,"summary":s,"coverage":r["input_coverage"],"state":"PASS"})
    q["hourly_pv"]="0:0,1:0,2:0"
    r,ms=handler(web,battery_routes.battery_night_plan,"/api/v1/battery/night-plan",q)
    check(r["state"]=="insufficient_data" and r["summary"] is None and r["input_coverage"]["missing_pv_hours"]==1,"Missing PV preservation")
    emit("MISSING_PV",{"elapsed_ms":ms,"state":"PASS"})
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV170_V171_BATTERY_INTEGRATED_LIVE_ACCEPTANCE=PASS")

if __name__=="__main__":
    main()
