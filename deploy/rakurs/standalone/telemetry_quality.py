"""Bounded read-only evidence cadence diagnostics, never energy estimation."""
from datetime import timedelta
from time import monotonic
from .energy_integral_audit import query_points
from .paired_snapshot import physical_pair
from .gen_history import FIELDS as GEN_FIELDS, COUNTERS as GEN_COUNTERS

WINDOW_SECONDS=900
MAX_SECONDS=10
BINDING_COLUMNS=("b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,"
                 "b.start_address,b.word_count,b.serial_number,b.function_code,"
                 "b.identity_words_json,b.identity_variants_json")
# Policy thresholds, not guarantees of physical sampling cadence.
CORE={
    "p3_0220":("PV",30),
    "p3_0156":("АКБ · потужність",30),
    "p3_0211":("Будинок",30),
    "p3_0155":("SOC",30),
    "p3_0154":("АКБ · напруга",30),
    "p3_0160":("АКБ · струм",30),
    "p3_0119":("BMS · струм",30),
}
COUNTER_SIGNALS=("pv_energy_total","load_energy_total","battery_charge_total",
                 "battery_discharge_total","grid_import_total","grid_export_total")


def specs(slot):
    result={("field",k):(label,limit,"core") for k,(label,limit) in CORE.items()}
    # V94 commissions the shared BMS current report only on MASTER.
    # SLAVE still has its own inverter battery-current measurement p3_0160.
    if slot==2:
        del result["field","p3_0119"]
    result["signal","grid_power"]=("Мережа · native",30,"core")
    for signal in COUNTER_SIGNALS:
        result["signal",signal]=(signal,90,"counters")
    for key,(field,_,_) in GEN_FIELDS.items():
        # Operational policy is MASTER; slot 2 still monitored as diagnostic.
        group="counters" if key in GEN_COUNTERS else "gen"
        limit=90 if key in GEN_COUNTERS else 120 if key=="generator_status" else 30
        result["field",field]=(key,limit,group)
    return result


def summarize(points,lo,hi,limit):
    stamps=[t for t,v in points if lo<=t<=hi and v.is_finite()]
    if any(b<=a for a,b in zip(stamps,stamps[1:])):
        raise ValueError("Nonunique or unordered cadence samples")
    gaps=[(b-a).total_seconds() for a,b in zip(stamps,stamps[1:])]
    age=(hi-stamps[-1]).total_seconds() if stamps else None
    boundary=(stamps[0]-lo).total_seconds() if stamps else None
    return {"state":"missing" if age is None else "stale" if age>limit else "fresh",
            "samples":len(stamps),"latest_at_utc":stamps[-1].isoformat()+"Z" if stamps else None,
            "latest_age_seconds":round(age,3) if age is not None else None,
            "first_offset_seconds":round(boundary,3) if boundary is not None else None,
            "mean_gap_seconds":round(sum(gaps)/len(gaps),3) if gaps else None,
            "max_gap_seconds":round(max(gaps),3) if gaps else None,
            "gaps_over_limit":sum(g>limit for g in gaps),
            "window_max_unobserved_seconds":round(max([boundary,age]+gaps),3) if stamps else WINDOW_SECONDS,
            "limit_seconds":limit}


def load(open_db,devices,enabled_slots):
    pair=physical_pair(devices)
    if pair is None:
        return {"state":"unavailable","reason":"physical_registration_missing","series":[]}
    started=monotonic()
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,params=()):
            remaining=MAX_SECONDS-(monotonic()-started)
            if remaining<=0 or not sql.startswith("SELECT "):
                raise TimeoutError("Telemetry cadence budget")
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:],params)
                return list(cur.fetchall())
        hi=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        lo=hi-timedelta(seconds=WINDOW_SECONDS)
        fields=tuple(k for typ,k in specs(1) if typ=="field")
        signals=tuple(k for typ,k in specs(1) if typ=="signal")
        marks=lambda seq: ",".join(["%s"]*len(seq))
        # The full identity columns are required: query_points reads samples
        # by approved_mapping_revisions(binding). Without identity_variants_json
        # an approved firmware identity (C060 -> C062) looks like zero samples.
        bindings=query("SELECT "+BINDING_COLUMNS+",f.field_key,f.unit,s.signal_key "
                       "FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id "
                       "AND d.serial_number=b.serial_number JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                       "LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.enabled=1 AND b.function_code=3 "
                       "AND b.device_id IN (1,2) AND (f.field_key IN ("+marks(fields)+") OR s.signal_key IN ("+marks(signals)+"))",
                       fields+signals)
        series=[]
        for slot,d in pair.items():
            for (typ,key),(label,limit,group) in specs(slot).items():
                entry={"slot":slot,"key":key,"label":label,"group":group,"limit_seconds":limit,
                       "source_policy":"diagnostic_only" if slot==2 and group=="gen" else "physical_slot"}
                if slot not in enabled_slots:
                    series.append(dict(entry,state="disabled"))
                    continue
                matches=[b for b in bindings if b["device_id"]==d["id"] and b["field_key" if typ=="field" else "signal_key"]==key]
                if len(matches)!=1:
                    series.append(dict(entry,state="unavailable",reason="missing_or_ambiguous_binding"))
                    continue
                pts=query_points(query,matches[0],lo,hi,max_rows=3000)
                series.append(dict(entry,**summarize(pts,lo,hi,limit)))
        if monotonic()-started>MAX_SECONDS:
            raise TimeoutError("Telemetry cadence budget")
        return {"state":"available","window_seconds":WINDOW_SECONDS,"checked_at_utc":hi.isoformat()+"Z","series":series}
    finally:
        try:
            db.rollback()
        finally:
            db.close()


def group_conditions(report):
    for slot in (1,2):
        for group in ("core","gen","counters"):
            items=[s for s in report.get("series",[]) if s["slot"]==slot and s["group"]==group]
            if not items or all(s["state"]=="disabled" for s in items):
                yield slot,group,None,None
                continue
            known=[s for s in items if s["state"] in ("fresh","stale","missing")]
            unavailable=len(known)!=len(items)
            fresh_bad=any(s["state"] in ("stale","missing") for s in known)
            cadence_bad=any(s["window_max_unobserved_seconds"]>s["limit_seconds"] for s in known)
            yield slot,group,True if fresh_bad else None if unavailable else False,True if cadence_bad else None if unavailable else False
