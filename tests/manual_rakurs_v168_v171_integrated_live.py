"""Integrated V168–V171 production acceptance; read-only, no duplicate old audits."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from time import perf_counter
from urllib.parse import urlencode
import json

def check(ok,message):
    if not ok:raise RuntimeError(message)

def utc(t):
    return t.isoformat().replace("+00:00","Z")

def stamp(v):
    return datetime.fromisoformat(v.replace("Z","+00:00"))

def emit(label,payload):
    print(label,json.dumps(payload,default=str,ensure_ascii=False),flush=True)

def handler(web,func,path,params):
    began=perf_counter()
    with web.app.test_request_context(path+"?"+urlencode(params)):
        r=func()
        check(r.status_code==200,"HTTP "+str(r.status_code))
        data=r.get_json()
    return data,round((perf_counter()-began)*1000,2)

def phase_window(web,lo,hi):
    from standalone import grid_load_blueprint as grid_load_routes
    r,ms=handler(web,grid_load_routes.load_phase_history,"/api/v1/load/phase-history",{"start":utc(lo),"end":utc(hi)})
    emit("PHASE_HISTORY",{"start":utc(lo),"end":utc(hi),"state":r.get("state"),"reason":r.get("reason"),
                          "complete":r.get("complete_buckets"),"expected":r.get("expected_completed_buckets"),
                          "valid_pairs":r.get("valid_pairs"),"rejected_times":r.get("rejected_times"),
                          "performance":r.get("archive_performance"),"handler_ms":ms,
                          "covered_seconds":r.get("covered_seconds"),"diagnostics":r.get("diagnostics")})
    check(r.get("method")=="paired_load_phase_utc5_v1","Phase method")
    check(r.get("estimated") is True and r.get("aggregation_verified") is False and
          r.get("physical_boundary_verified") is False and r.get("wire_crc_replayed") is False,"Phase scope")
    check(stamp(r["start"])==lo and stamp(r["end"])==hi,"Phase bounds")
    check(r["source_fields"]==["p3_0208","p3_0209","p3_0210","p3_0211"],"Load sources")
    check(r["max_pair_skew_seconds"]==2 and r["max_gap_seconds"]==45,"Phase support limits")
    check(len(r["buckets"])==12 and r["expected_completed_buckets"]==12,"Closed hourly coverage")
    full=[]
    for i,b in enumerate(r["buckets"]):
        start=lo+timedelta(minutes=i*5)
        check(stamp(b["start"])==start and stamp(b["end"])==start+timedelta(minutes=5),"UTC5 axis")
        coverage=D(str(b["covered_seconds"]))
        check(0<=coverage<=300,"Coverage bounds")
        if b["state"]!="full":
            check(coverage<300 and b["branch_sum_mean_w"] is None and b["slot_means_w"]==[None,None],"Missing phase data substituted")
            continue
        check(coverage==300 and b["pair_segments"]>0,"Full common support")
        slots=[[D(str(x)) for x in v] for v in b["slot_means_w"]]
        combined=[D(str(x)) for x in b["branch_sum_mean_w"]]
        check(len(slots)==2 and all(len(v)==4 and sum(v[:3])==v[3] for v in [*slots,combined]),"Phase sum")
        check(combined==[a+b for a,b in zip(*slots)],"Branch sum")
        for item in (b["first_support"],b["last_support"]):
            a,z=map(stamp,item["slot_times"])
            check(a<=z and z-a<=timedelta(seconds=2) and stamp(item["logical_at"])==z,"Local source stamps")
        mags=list(map(abs,combined[:3]));mean=sum(mags)/3
        expected=max(abs(v-mean) for v in mags)*100/mean if mean else None
        actual=b["phase_magnitude_deviation_pct"]
        check((expected is None and actual is None) or (expected is not None and abs(expected-D(str(actual)))<D("0.000001")),"Magnitude deviation")
        full.append(start)
    check(len(full)==r["complete_buckets"],"Full count")
    check(sum(D(str(b["covered_seconds"])) for b in r["buckets"])==D(str(r["covered_seconds"])),"Coverage sum")
    check(r["archive_performance"]["select_calls"]==11,"Bounded indexed read count")
    emit("PHASE_WINDOW_ACCEPTED",{"start":utc(lo),"end":utc(hi),"complete_buckets":len(full),
                                  "coverage_pct":str(D(str(r["covered_seconds"]))*100/D(3600)),
                                  "partial_buckets":[{"start":b["start"],"covered_seconds":b["covered_seconds"]} for b in r["buckets"] if b["state"]!="full"],
                                  "state":"PASS"})
    return full

def catalog(web,slot):
    from standalone import archive_modbus_blueprint as archive_modbus_routes, parallel_blueprint as parallel_routes
    params={"device":"deye_inverter_"+str(slot)}
    legacy,ms=handler(web,archive_modbus_routes.modbus_fields,"/api/v1/modbus-fields",params)
    parallel,ms2=handler(web,parallel_routes.parallel_device_modbus,"/api/v1/parallel/modbus-fields",params)
    def check_payload(r):
        check(r["coverage"]["catalog"]==r["count"]==len(r["fields"]),"Catalog count")
        check(sum(r["missing_reasons"].values())==r["coverage"]["missing"],"Missing reason partition")
        check(len({f["field_key"] for f in r["fields"]})==r["count"],"Unique field key")
    check_payload(legacy);check_payload(parallel)
    left={f["field_key"]:f for f in legacy["fields"]}
    right={f["field_key"]:f for f in parallel["fields"]}
    check(set(left)==set(right),"Catalog parity")
    for k,a in left.items():
        b=right[k]
        for prop in ("field_name_uk","group_name_uk","registers_json"):
            check(a.get(prop)==b.get(prop),"Catalog metadata parity "+k)
        if a.get("coverage_state")==b.get("coverage_state")=="missing":
            check(a.get("missing_reason")==b.get("missing_reason"),"Missing reason parity "+k)
    emit("CATALOG_PARITY",{"slot":slot,"catalog":legacy["count"],"legacy_coverage":legacy["coverage"],
                          "parallel_coverage":parallel["coverage"],"missing_reasons":legacy["missing_reasons"],
                          "legacy_ms":ms,"parallel_ms":ms2,"state":"PASS"})

def main():
    from standalone import app as web, grid_load_blueprint as grid_load_routes, core_blueprint as core_routes, parallel_blueprint as parallel_routes, archive_modbus_blueprint as archive_modbus_routes
    now=datetime.now(timezone.utc)
    edge=now.replace(minute=0,second=0,microsecond=0)
    full=[]
    for offset in (1,5):
        lo=edge-timedelta(hours=offset)
        full.extend(phase_window(web,lo,lo+timedelta(hours=1)))
    for slot in (1,2):catalog(web,slot)
    bms_keys=["bms_current","battery_alarm","battery_fault","battery_bms_type"]
    for slot in (1,2):
        r,ms=handler(web,core_routes.latest,"/api/v1/latest",{"keys":",".join(bms_keys),"device":"deye_inverter_"+str(slot)})
        vals=r["values"]
        if slot==2:check(not vals,"Shared BMS fallback on secondary")
        else:
            for k,v in vals.items():
                check(v.get("metadata_report") is True and v.get("ingest_source")=="rakurs_verified_decoder","BMS provenance")
        emit("BMS_PROJECTION",{"slot":slot,"keys":sorted(vals),"elapsed_ms":ms,"state":"PASS"})
    check(bool(full),"No fully supported phase interval")
    lo=max(full)
    r,ms=handler(web,grid_load_routes.load_phase_frame,"/api/v1/load/phase-frame",{"start":utc(lo),"end":utc(lo+timedelta(minutes=5))})
    check(r.get("state")=="available" and r.get("wire_verified") is True,"AC primary frame")
    available=0
    for d in r["devices"]:
        check(d.get("office_phase_current_verified") is False,"Inferred office current")
        reports=d.get("ac_reports",{})
        check(set(reports)=={"output_current","output_voltage","ups_voltage","internal_ct_current","external_ct_current"},"AC inventory")
        for k,v in reports.items():
            if v["state"]=="available":
                available+=1
                check(len(v["values"])==3 and v["frame_id"]==d["groups"]["load_consumption"]["frame_id"],"AC same frame")
            else:check(v["values"] is None,"Missing AC converted to zero")
        emit("AC_REPORTS",{"slot":d["slot"],"reports":reports})
    emit("INTEGRATED_SUMMARY",{"phase_hours":2,"complete_5min_buckets":len(full),"catalog_slots":2,
                               "available_ac_groups":available,"expected_ac_groups":10,"ac_handler_ms":ms,
                               "physical_boundary_verified":False})
    check(available>0,"No native phase U/I evidence")
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV168_V171_INTEGRATED_LIVE_ACCEPTANCE=PASS")

if __name__=="__main__":
    main()
