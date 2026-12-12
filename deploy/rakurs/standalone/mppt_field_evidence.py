"""Bounded historical operating field evidence, not proof of curtailment.

Only physical master FC3 samples with current enabled binding, matching
serial/decoder evidence, complete fingerprinted poll and frame span.
Keep invalid samples as barriers; do not carry a current setting into history.
"""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import math
from time import monotonic
from .paired_snapshot import physical_pair
from .verified_decode import binding_span

# Catalog identifiers checked against modbus_full_catalog.json. BMS is shared
# and physically attached only to slot 1. Keep charge-current fields distinct.
FIELDS={
    "bms_soc":("p3_0117",214,"%",0,100),
    "bms_charge_limit":("p3_0115",212,"A",0,1000),
    "bms_max_charge_current":("p3_0120",218,"A",0,1000),
    "bms_voltage":("p3_0118",215,"V",0,1000),
    "grid_status":("p3_0149",552,None,0,1),
    "grid_l1_voltage":("p3_0162",598,"V",0,500),
    "grid_l2_voltage":("p3_0163",599,"V",0,500),
    "grid_l3_voltage":("p3_0164",600,"V",0,500),
    "work_mode":("p3_0059",142,None,None,None),
}
MAX_HOURS=5
MAX_ROWS=2000
MAX_GAP=120
BUDGET_SECONDS=9

def bindings(query,devices):
    pair=physical_pair(devices)
    if pair is None:raise ValueError("Unverified physical pair")
    keys=tuple(v[0] for v in FIELDS.values())
    data=query("SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,b.start_address,b.word_count,b.serial_number AS source_serial,f.field_key,f.unit "
               "FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
               "JOIN rakurs_modbus_fields f ON f.id=b.field_id WHERE b.device_id=1 AND b.enabled=1 AND b.function_code=3 "
               "AND f.field_key IN ("+",".join(["%s"]*len(keys))+")",keys)
    result={}
    for name,(key,addr,unit,_,_) in FIELDS.items():
        matches=[b for b in data if b["field_key"]==key and b["start_address"]==addr and b["unit"]==unit
                 and b["source_serial"]==pair[1]["serial_number"] and b["mapping_revision"] and b["device_id"]==1]
        if len(matches)==1:result[name]=matches[0]
    return result

def field_rows(query,b,lo,hi,cutoff):
    # Same strict evidence predicate as energy_integral_audit.query_points.
    # One CASE for each representation, using a derived table to retain bad rows.
    return query(
        "SELECT x.t,CASE WHEN x.ok THEN x.numeric_value ELSE NULL END AS v,CASE WHEN x.ok THEN x.text_value ELSE NULL END AS label "
        "FROM (SELECT s.observed_at_utc AS t,s.value_decimal AS numeric_value,s.value_text AS text_value,"
        "CASE WHEN s.quality='good' AND s.ingest_source='rakurs_verified_decoder' AND EXISTS ("
        "SELECT 1 FROM rakurs_decoded_evidence e "
        "JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
        "JOIN rakurs_modbus_poll_runs p ON p.id=e.poll_id AND p.device_id=e.device_id "
        "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE e.device_id=s.device_id AND e.field_id=s.field_id AND e.observed_at_utc=s.observed_at_utc "
        "AND e.mapping_revision=%s AND e.signal_id <=> %s AND f.function_code=3 AND f.status='ok' "
        "AND p.quality='good' AND p.slave_id=1 AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "AND p.transport IN ('gateway','modbus-tcp') AND p.status='complete' AND p.request_count=p.response_count "
        "AND p.response_count>0 AND p.exception_count=0 AND f.start_address<=%s AND f.start_address+f.requested_count>=%s"
        ") THEN 1 ELSE 0 END AS ok FROM rakurs_modbus_field_samples s "
        "WHERE s.device_id=1 AND s.field_id=%s AND s.observed_at_utc BETWEEN %s AND %s "
        "ORDER BY s.observed_at_utc LIMIT %s) AS x ORDER BY x.t",
        (b["mapping_revision"],b["signal_id"],b["start_address"],b["start_address"]+binding_span(b),
         b["field_id"],lo-timedelta(seconds=MAX_GAP),min(hi+timedelta(seconds=MAX_GAP),cutoff),MAX_ROWS+1))

def summarize(name,rows,lo,hi):
    base={"state":"missing","samples":0,"minimum":None,"maximum":None,"constant_report":None}
    if len(rows)>MAX_ROWS:return {**base,"state":"row_limit"}
    stamps=[r["t"] for r in rows]
    if any(b<=a for a,b in zip(stamps,stamps[1:])):return {**base,"state":"duplicate_or_unordered"}
    before=[i for i,t in enumerate(stamps) if t<=lo]
    after=[i for i,t in enumerate(stamps) if t>=hi]
    if not before or not after:return base
    data=rows[before[-1]:after[0]+1]
    base["samples"]=len(data)
    if any((b["t"]-a["t"]).total_seconds()>MAX_GAP for a,b in zip(data,data[1:])):
        return {**base,"state":"gap"}
    values=[]
    low,high=FIELDS[name][3:]
    for r in data:
        if name=="work_mode":
            label=r["label"]
            if isinstance(label,str) and 0<len(label)<=100:values.append(("text",label))
            elif r["v"] is not None:
                v=D(str(r["v"]))
                if not v.is_finite() or v!=v.to_integral_value():return {**base,"state":"invalid"}
                values.append(("numeric_code",str(v)))
            else:return {**base,"state":"invalid"}
        else:
            if r["v"] is None:return {**base,"state":"invalid"}
            v=D(str(r["v"]))
            if not v.is_finite() or not low<=v<=high:return {**base,"state":"invalid"}
            if name=="grid_status" and v not in (0,1):return {**base,"state":"invalid"}
            values.append(v)
    if name=="work_mode":
        unique=set(values)
        if len(unique)==1:
            kind,value=next(iter(unique))
            return {**base,"state":"complete_report","constant_report":{"representation":kind,"value":value}}
        return {**base,"state":"complete_report_changed"}
    return {**base,"state":"complete_report","minimum":float(min(values)),"maximum":float(max(values)),
            "constant_report":float(values[0]) if min(values)==max(values) else None}

def read_hours(query,devices,starts,cutoff,*,clock=monotonic,budget=BUDGET_SECONDS):
    starts=sorted(set(starts),reverse=True)
    chosen=starts[:MAX_HOURS]
    selected=bindings(query,devices) if chosen else {}
    begin=clock()
    hours=[];timed_out=False
    from pymysql import MySQLError
    for s in chosen:
        if clock()-begin>=budget:timed_out=True;break
        lo=datetime.fromtimestamp(s,timezone.utc).replace(tzinfo=None);hi=lo+timedelta(hours=1)
        fields={}
        for name in FIELDS:
            if name not in selected:
                fields[name]={"state":"binding_unavailable"};continue
            if clock()-begin>=budget:
                fields[name]={"state":"budget_exhausted"};timed_out=True;continue
            b=selected[name]
            try:
                fields[name]={**summarize(name,field_rows(query,b,lo,hi,cutoff),lo,hi),
                              "field_key":b["field_key"],"mapping_revision":b["mapping_revision"]}
            except (MySQLError,ValueError,TypeError,ArithmeticError,KeyError) as exc:
                fields[name]={"state":"query_or_evidence_unavailable","error_type":type(exc).__name__}
        hours.append({"start_utc":lo.isoformat()+"Z","end_utc":hi.isoformat()+"Z","fields":fields})
    full=sum(all(v.get("state") in ("complete_report","complete_report_changed") for v in h["fields"].values()) for h in hours)
    return {"state":"partial_budget" if timed_out else "available" if hours else "no_full_site_hours",
            "candidate_hours":len(starts),"selected_hours":len(chosen),"reported_hours":len(hours),
            "complete_report_hours":full,"max_hours_per_run":MAX_HOURS,"max_gap_seconds":MAX_GAP,
            "source_slot":1,"current_binding_revisions_only":True,"bms_internal_refresh_verified":False,
            "mode_code_interpretation_verified":False,"curtailment_verified":False,
            "physical_calibration_eligible_hours":0,"hours":hours}

def run(open_db,devices,starts):
    if not starts:return read_hours(None,devices,[],None)
    db=open_db()
    try:
        with db.cursor() as c:c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            if not sql.startswith("SELECT "):raise ValueError("Expected SELECT")
            with db.cursor() as c:
                c.execute("SELECT /*+ MAX_EXECUTION_TIME(750) */ "+sql[7:],args)
                return list(c.fetchall())
        cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        return read_hours(query,devices,starts,cutoff)
    finally:
        try:db.rollback()
        finally:db.close()

# Screening thresholds are engineering diagnostics, not electrical protection
# setpoints and not inferred inverter control settings.
HIGH_SOC=98.0
LOW_CHARGE_A=10.0
GRID_ABSENT_V=5.0
GRID_PRESENT_V=180.0

def interval(fields,name):
    r=fields.get(name,{})
    if r.get("state")!="complete_report":return None
    try:
        lo,hi=float(r["minimum"]),float(r["maximum"])
        if not math.isfinite(lo) or not math.isfinite(hi) or lo>hi:return None
        return lo,hi
    except (KeyError,ValueError,TypeError,OverflowError):return None

def risk_screen(fields,flow):
    """Do not infer a simultaneous event from independently reported extrema.

    A full-hour maximum below threshold supports a bound for the observed
    report across the hour. It is not a guarantee of internal BMS freshness
    or the true electrical state. A missing work-mode report is not a
    veto on detecting high-SOC / low-acceptance risk while grid is absent.
    """
    soc=interval(fields,"bms_soc")
    charge=interval(fields,"bms_charge_limit")
    voltage=interval(fields,"bms_voltage")
    phases=[interval(fields,"grid_l"+str(i)+"_voltage") for i in (1,2,3)]
    if any(v is None for v in phases):grid="unknown"
    elif all(v[1]<=GRID_ABSENT_V for v in phases):grid="absent_reported"
    elif all(v[0]>=GRID_PRESENT_V for v in phases):grid="present_reported"
    else:grid="mixed_or_low_voltage_reported"
    high=bool(soc and soc[0]>=HIGH_SOC)
    low_all=bool(charge and charge[1]<=LOW_CHARGE_A)
    low_some=bool(charge and charge[0]<=LOW_CHARGE_A)
    upper=voltage[1]*charge[1]/1000 if voltage and charge else None
    if grid=="absent_reported" and high and low_all:
        state="island_high_soc_low_charge_acceptance"
    elif high and low_some:
        state="high_soc_possible_charge_constraint"
    elif grid=="absent_reported":
        state="island_operation_reported"
    elif grid=="mixed_or_low_voltage_reported":
        state="mixed_or_low_grid_voltage"
    elif not soc or not charge or not voltage or grid=="unknown":
        state="insufficient_field_evidence"
    elif flow=="continuous_grid_import_observed" and grid=="present_reported" and soc[1]<HIGH_SOC and charge[0]>LOW_CHARGE_A:
        state="grid_import_with_charge_headroom_reported"
    else:state="other_or_unknown_constraint"
    return {"state":state,"grid_voltage_state":grid,"high_soc_all_reports":high,
            "low_charge_limit_all_reports":low_all,"low_charge_limit_some_reports":low_some,
            "charge_limit_report_upper_bound_kw":upper,
            "work_mode_report_state":fields.get("work_mode",{}).get("state","unavailable"),
            "curtailment_confirmed":False,"physical_calibration_eligible":False}

def screen_comparison(historical):
    """Join selected daylight comparisons to exact UTC field evidence.

    All daylight hours are represented, even if no field read was attempted.
    Preserve tracker / source-signature separation and never call the residual
    measured lost generation. This is a conservative diagnostic, not a
    fitted or automatically applied coefficient.
    """
    evidence=historical.get("historical_operating_field_evidence",{})
    by_hour={}
    for h in evidence.get("hours",[]):
        stamp=h["start_utc"]
        if stamp in by_hour:raise ValueError("Duplicate field evidence hour")
        by_hour[stamp]=h["fields"]
    counts={};groups=[]
    for group in historical.get("measurement_groups",[]):
        categories={};hours=[]
        for h in group.get("daylight_comparison_hours",[]):
            fields=by_hour.get(h["start_utc"])
            result=risk_screen(fields or {},h["site_flow_state"])
            if fields is None:result["state"]="field_evidence_not_read"
            state=result["state"]
            counts[state]=counts.get(state,0)+1
            hour={**h,**result}
            if fields is not None:hours.append(hour)
            key=(state,h["site_signature"])
            g=categories.setdefault(key,{"state":state,"site_signature":key[1],"hours":0,"trackers":{}})
            g["hours"]+=1
            for t in h["trackers"]:
                k=(t["slot"],t["mppt"])
                v=g["trackers"].setdefault(k,{"slot":k[0],"mppt":k[1],"kwp":t["kwp"],"actual_kwh":0.0,"model_kwh":0.0})
                v["actual_kwh"]+=t["actual_kwh"];v["model_kwh"]+=t["model_kwh"]
        for g in categories.values():
            g["trackers"]=list(g["trackers"].values())
            for t in g["trackers"]:t["model_minus_actual_kwh"]=t["model_kwh"]-t["actual_kwh"]
            g["actual_kwh"]=math.fsum(t["actual_kwh"] for t in g["trackers"])
            g["model_kwh"]=math.fsum(t["model_kwh"] for t in g["trackers"])
            g["model_minus_actual_kwh"]=g["model_kwh"]-g["actual_kwh"]
        groups.append({"mppt_source_signature":group["source_signature"],"categories":list(categories.values()),"field_evaluated_hours":hours})
    return {"state":"available" if counts else "no_daylight_comparison",
            "daylight_hours":sum(counts.values()),"counts":counts,"groups":groups,
            "thresholds":{"high_soc_pct":HIGH_SOC,"low_charge_limit_a":LOW_CHARGE_A,
                          "grid_absent_v":GRID_ABSENT_V,"grid_present_v":GRID_PRESENT_V},
            "physical_calibration_eligible_hours":0,"curtailment_confirmed":False,"calibration_applied":False,
            "reason":"historical_geometry_and_unconstrained_operation_not_verified"}
