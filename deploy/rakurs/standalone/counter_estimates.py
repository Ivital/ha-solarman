"""Opt-in V99 counter analytics. Do not replace exact counter reports.

Read each registered stream in an indexed, capped range under a consistent
snapshot. Full estimates require uninterrupted, valid, nondecreasing
segments with maximum 120s gap. No interpolation over resets or bad samples.
"""
from datetime import timedelta
from decimal import Decimal
from time import monotonic
import re
from .verified_decode import approved_mapping_revisions

from .temporal_alignment import counter_intervals, counter_value, MAX_COUNTER_GAP_SECONDS

METHOD="bounded_linear_counter_boundary_v1"
MAX_STREAM_POINTS=120000
MAX_STREAMS=12
BUDGET_SECONDS=8
COUNTERS=("pv_energy_total","load_energy_total","grid_import_total","grid_export_total",
          "battery_charge_total","battery_discharge_total")
BALANCE_KEYS=("pv1","pv2",*COUNTERS[1:])
SITE_COUNTERS=(*COUNTERS,"generator_energy_total")


def missing_intervals(buckets,cutoff,reason):
    return [{**r,"reasons":[reason] if r["state"]!="future" else []}
            for r in counter_intervals([],buckets,cutoff)]


def joined_counter_rows_sql():
    """Reuse the evidence row already joined to each counter sample.

    The related tables have unique matching keys. No sample is filtered.
    Multiple evidence rows at a timestamp remain duplicate barriers in
    counter_intervals, irrespective of which of those rows passes evidence.
    """
    return (
        "SELECT m.observed_at_utc,m.value_decimal,s.unit,m.quality,e.mapping_revision,"
        "CASE WHEN m.ingest_source='rakurs_verified_decoder' THEN "
        "CASE WHEN m.quality='good' AND m.value_decimal IS NOT NULL "
        "AND e.mapping_revision IS NOT NULL AND fs.device_id IS NOT NULL "
        "AND fp.poll_id IS NOT NULL THEN 'recorded' ELSE 'missing_or_mismatched' END "
        "ELSE 'legacy_or_other' END AS archive_evidence_state "
        "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
        "ON m.device_id=%s AND m.signal_id=s.id AND m.observed_at_utc BETWEEN %s AND %s "
        "LEFT JOIN rakurs_decoded_evidence e FORCE INDEX (ix_decoder_evidence_signal) "
        "ON e.device_id=m.device_id AND e.signal_id=m.signal_id AND e.observed_at_utc=m.observed_at_utc "
        "LEFT JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id "
        "AND fs.field_id=e.field_id AND fs.observed_at_utc=e.observed_at_utc "
        "AND fs.quality='good' AND fs.ingest_source='rakurs_verified_decoder' AND fs.value_decimal IS NOT NULL "
        "LEFT JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
        "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
        "AND f.status='ok' AND f.function_code IN (3,4) "
        "LEFT JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
        "AND p.quality='good' AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE s.signal_key=%s ORDER BY m.observed_at_utc LIMIT %s")


def _boundary_rows_sql(base,minute_of):
    """Keep minute edges and every sample that touches a continuity barrier.

    One window specification (ORDER BY observed_at_utc) serves every
    neighbour test, so the database sorts the month once. Minute edges and
    duplicate timestamps are derived from the adjacent timestamps; a tied
    timestamp is always kept, so the arbitrary order among ties cannot
    change which rows are marked.
    """
    return (
        "WITH base AS ("+base+"), ordered AS ("
        "SELECT base.*,"
        "LAG(value_decimal) OVER (ORDER BY observed_at_utc) AS prev_value,"
        "LEAD(value_decimal) OVER (ORDER BY observed_at_utc) AS next_value,"
        "LAG(quality) OVER (ORDER BY observed_at_utc) AS prev_quality,"
        "LEAD(quality) OVER (ORDER BY observed_at_utc) AS next_quality,"
        "LAG(archive_evidence_state) OVER (ORDER BY observed_at_utc) AS prev_evidence,"
        "LEAD(archive_evidence_state) OVER (ORDER BY observed_at_utc) AS next_evidence,"
        "LAG(mapping_revision) OVER (ORDER BY observed_at_utc) AS prev_revision,"
        "LEAD(mapping_revision) OVER (ORDER BY observed_at_utc) AS next_revision,"
        "LAG(observed_at_utc) OVER (ORDER BY observed_at_utc) AS prev_at,"
        "LEAD(observed_at_utc) OVER (ORDER BY observed_at_utc) AS next_at FROM base),"
        "marked AS (SELECT ordered.* FROM ordered WHERE "
        "prev_at IS NULL OR next_at IS NULL "
        "OR "+minute_of("prev_at")+"<>"+minute_of("observed_at_utc")+" "
        "OR "+minute_of("next_at")+"<>"+minute_of("observed_at_utc")+" "
        "OR prev_at=observed_at_utc OR next_at=observed_at_utc "
        "OR quality<>'good' OR archive_evidence_state<>'recorded' OR value_decimal IS NULL OR mapping_revision IS NULL "
        "OR prev_quality<>'good' OR prev_evidence<>'recorded' OR prev_value IS NULL OR prev_revision IS NULL "
        "OR next_quality<>'good' OR next_evidence<>'recorded' OR next_value IS NULL OR next_revision IS NULL "
        "OR (prev_revision IS NOT NULL AND mapping_revision<>prev_revision) "
        "OR (next_revision IS NOT NULL AND mapping_revision<>next_revision) "
        "OR (prev_value IS NOT NULL AND value_decimal<prev_value) "
        "OR (next_value IS NOT NULL AND next_value<value_decimal)) "
        "SELECT observed_at_utc,value_decimal,unit,quality,mapping_revision,archive_evidence_state "
        "FROM marked ORDER BY observed_at_utc LIMIT %s"
    )


def joined_counter_boundary_rows_sql():
    """Compact dense counter streams without losing continuity barriers.

    Keep the first and last joined sample in every UTC minute, plus every
    sample around a duplicate, invalid evidence row, mapping change or
    counter reset. The estimator still sees the complete stream whenever a
    boundary could change the result, while ordinary minutes stay bounded.
    """
    base=joined_counter_rows_sql().rsplit(" ORDER BY m.observed_at_utc LIMIT %s",1)[0]
    return _boundary_rows_sql(
        base,lambda column:"TIMESTAMPDIFF(MINUTE,'2000-01-01 00:00:00',"+column+")")


def site_counter_rows_sql(revisions=None):
    """Strict current physical evidence, retaining invalid samples as barriers.

    A GEN energy counter reports nonnegative accumulated input, not reverse
    GEN power. Historical revision changes remain coverage boundaries.
    """
    sql=joined_counter_rows_sql()
    sql=sql.replace("AND fp.poll_id IS NOT NULL THEN 'recorded'",
        "AND fp.poll_id IS NOT NULL AND b.field_id IS NOT NULL "
        "AND e.mapping_revision=b.mapping_revision AND b.signal_id=m.signal_id "
        "AND f.function_code=b.function_code AND f.start_address<=b.start_address "
        "AND f.start_address+f.requested_count>=b.start_address+"
        "COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,b.word_count) "
        "AND fs.value_decimal=m.value_decimal AND cf.unit='kWh' THEN 'recorded'")
    sql=sql.replace("LEFT JOIN rakurs_modbus_frames f",
        "LEFT JOIN rakurs_modbus_fields cf ON cf.id=e.field_id "
        "LEFT JOIN rakurs_devices d ON d.id=m.device_id "
        "LEFT JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id "
        "AND b.enabled=1 AND b.serial_number=d.serial_number "
        "AND (s.signal_key<>'generator_energy_total' OR cf.field_key='p3_0139') "
        "LEFT JOIN rakurs_modbus_frames f")
    sql=sql.replace("AND p.quality='good' AND p.ingest_source",
        "AND p.quality='good' AND p.status='complete' AND p.slave_id=m.device_id "
        "AND p.transport IN ('gateway','modbus-tcp') "
        "AND p.request_count=p.response_count AND p.response_count>0 AND p.exception_count=0 "
        "AND p.ingest_source")
    if revisions is not None:
        revisions=tuple(revisions)
        if not 1<=len(revisions)<=9 or any(not isinstance(r,str) or not re.fullmatch(r"[0-9a-f]{64}",r) for r in revisions):
            raise ValueError("Invalid approved counter revision inventory")
        anchor="AND e.mapping_revision=b.mapping_revision AND b.signal_id=m.signal_id"
        if sql.count(anchor)!=1:
            raise ValueError("Counter evidence predicate changed")
        sql=sql.replace(anchor,"AND e.mapping_revision IN ("+",".join(["%s"]*len(revisions))+") AND b.signal_id=m.signal_id")
    return sql


SITE_COUNTER_BINDING_SQL=("SELECT b.* FROM rakurs_decoder_bindings b "
    "JOIN rakurs_signals s ON s.id=b.signal_id "
    "WHERE b.device_id=%s AND b.enabled=1 AND b.serial_number=%s "
    "AND s.signal_key=%s")


def site_counter_binding_revisions(bindings):
    """One commissioned physical stream; same-rule variants only."""
    if len(bindings)!=1:
        return ()
    return approved_mapping_revisions(bindings[0])


def site_counter_revisions(cur,device,key):
    cur.execute(SITE_COUNTER_BINDING_SQL,(device["id"],device["serial_number"],key))
    return site_counter_binding_revisions(cur.fetchall())


def site_counter_continuity_points(rows,revisions):
    """Canonicalize the comparison key only after strict archive validation."""
    if not revisions:
        raise ValueError("No commissioned counter mapping")
    approved=set(revisions)
    points=[]
    for r in rows:
        valid=(r["quality"]=="good" and r["archive_evidence_state"]=="recorded"
               and r["mapping_revision"] in approved)
        value=counter_value(r["value_decimal"],r["unit"]) if valid else None
        points.append((r["observed_at_utc"],value,revisions[0] if value is not None else None))
    return points


def load_estimates(open_db, evidence_sql, devices, requests, buckets, *, site_counters=False, minute_boundaries=False):
    """None selects the joined production query; an explicit wrapper is the reference path."""
    if not buckets or len(buckets)>8784:raise ValueError("Invalid bucket count")
    slots={int(d["slot_no"]):d for d in devices}
    requests=tuple(dict.fromkeys(requests))
    allowed=SITE_COUNTERS if site_counters else COUNTERS
    limit=14 if site_counters else MAX_STREAMS
    if len(requests)>limit or any(slot not in (1,2) or key not in allowed for slot,key in requests):
        raise ValueError("Invalid counter selection")
    if site_counters:
        from .paired_snapshot import physical_pair
        if physical_pair(devices) is None or evidence_sql is not None:
            raise ValueError("Site counters require verified pair and strict evidence")
    db=open_db()
    started=monotonic()
    budget=24 if minute_boundaries else BUDGET_SECONDS
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME="+("10000" if minute_boundaries else "1500"))
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS cutoff")
            cutoff=cur.fetchone()["cutoff"]
            lo=buckets[0][0]-timedelta(seconds=MAX_COUNTER_GAP_SECONDS)
            hi=min(cutoff,buckets[-1][1]+timedelta(seconds=MAX_COUNTER_GAP_SECONDS))
            results={}
            errors={}
            for slot,key in requests:
                d=slots.get(slot)
                if not d or lo>hi:
                    results[slot,key]=missing_intervals(buckets,cutoff,"device_missing" if not d else "future")
                    continue
                if monotonic()-started>budget:
                    raise TimeoutError("Counter estimate read budget exhausted")
                # Preserve rejected rows as barriers. The outer evidence check
                # uses the archived revision rather than today's mapping.
                sql=("SELECT m.device_id,s.id AS signal_id,s.signal_key,s.unit,m.value_decimal,"
                     "m.quality,m.observed_at_utc,m.ingest_source,e.mapping_revision "
                     "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
                     "ON m.device_id=%s AND m.signal_id=s.id "
                     "AND m.observed_at_utc BETWEEN %s AND %s "
                     "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=m.device_id "
                     "AND e.signal_id=m.signal_id AND e.observed_at_utc=m.observed_at_utc "
                     "WHERE s.signal_key=%s LIMIT %s")
                params=(d["id"],lo,hi,key,MAX_STREAM_POINTS+1)
                if site_counters:
                    revisions=site_counter_revisions(cur,d,key)
                    if not revisions:
                        errors[slot,key]="missing_or_ambiguous_binding"
                        results[slot,key]=missing_intervals(buckets,cutoff,errors[slot,key])
                        continue
                    sql=site_counter_rows_sql(revisions)
                    params=(*revisions,*params)
                elif evidence_sql is None:
                    sql=(joined_counter_boundary_rows_sql() if minute_boundaries else joined_counter_rows_sql())
                else:
                    sql=evidence_sql(sql)+" ORDER BY observed_at_utc"
                cur.execute(sql,params)
                raw=cur.fetchall()
                if len(raw)>MAX_STREAM_POINTS:
                    errors[slot,key]="sample_limit"
                    results[slot,key]=missing_intervals(buckets,cutoff,"sample_limit")
                    continue
                if site_counters:
                    points=site_counter_continuity_points(raw,revisions)
                else:
                    points=[(r["observed_at_utc"],counter_value(r["value_decimal"],r["unit"])
                             if r["quality"]=="good" and r["archive_evidence_state"]=="recorded"
                             and r["mapping_revision"] is not None else None,r["mapping_revision"])
                            for r in raw]
                results[slot,key]=counter_intervals(points,buckets,cutoff)
                del raw,points
                if monotonic()-started>budget:
                    raise TimeoutError("Counter estimate processing budget exhausted")
            return cutoff,results,errors
    finally:
        try:db.rollback()
        finally:db.close()


def profile(devices,buckets,cutoff,results,errors,period,day,compare=False):
    channels={"pv1":(1,"pv_energy_total"),"pv2":(2,"pv_energy_total"),
              **{key:(1,key) for key in COUNTERS[1:]}}
    slots={int(d["slot_no"]):d for d in devices}
    missing=missing_intervals(buckets,cutoff,"device_missing")
    output=[]
    for i,(lo,hi,label,local_key) in enumerate(buckets):
        row={"start":lo,"end":hi,"label":label,"local_key":local_key,
             "channels":{k:results.get(source,missing)[i] for k,source in channels.items()}}
        if compare:
            row["secondary_shared"]={k:results.get((2,k),missing)[i] for k in COUNTERS[1:]}
        output.append(row)
    present=any(r["covered_seconds"] for series in results.values() for r in series)
    return {"state":"sample_limit" if errors else "available" if present else "no_data",
            "method":METHOD,"period":period,"date":day,"cutoff_utc":cutoff,
            "aggregation_verified":False,"physical_loss_verified":False,
            "scope":"separate_pv_primary_slot_shared_counter_estimate",
            "max_gap_seconds":MAX_COUNTER_GAP_SECONDS,
            "sources":{k:{"slot":slot,"device":slots[slot]["device_key"] if slot in slots else None,"key":key}
                       for k,(slot,key) in channels.items()},
            "errors":[{"slot":s,"key":k,"reason":v} for (s,k),v in errors.items()],"buckets":output}


def complete(r):
    return r.get("state") in ("exact","estimated") and r.get("value") is not None


def balance(report):
    """Same calendar intervals only. Shared counter reports never summed."""
    totals={k:Decimal(0) for k in BALANCE_KEYS}
    exact_count=estimated_count=0
    seconds=0
    out=[]
    shared={k:{"equal":0,"different":0,"unavailable":0} for k in COUNTERS[1:]}
    for b in report["buckets"]:
        row={**b,"balance":None,"shared_comparison":{}}
        ch=b["channels"]
        for k in COUNTERS[1:]:
            a,c=ch[k],b.get("secondary_shared",{}).get(k,{})
            if complete(a) and complete(c):
                delta=c["value"]-a["value"]
                state="different" if delta else "equal"
                row["shared_comparison"][k]={"state":state,"delta":delta,
                    "estimated":a["state"]=="estimated" or c["state"]=="estimated"}
            else:
                state="unavailable"
                row["shared_comparison"][k]={"state":state,"delta":None}
            shared[k][state]+=1
        if all(complete(ch[k]) for k in BALANCE_KEYS):
            v={k:ch[k]["value"] for k in BALANCE_KEYS}
            incoming=v["pv1"]+v["pv2"]+v["grid_import_total"]+v["battery_discharge_total"]
            outgoing=v["load_energy_total"]+v["grid_export_total"]+v["battery_charge_total"]
            row["state"]="exact" if all(ch[k]["state"]=="exact" for k in BALANCE_KEYS) else "estimated"
            exact_count+=int(row["state"]=="exact")
            estimated_count+=int(row["state"]=="estimated")
            duration=(b["end"]-b["start"]).total_seconds()
            seconds+=duration
            row["balance"]={"incoming_kwh":incoming,"outgoing_kwh":outgoing,
                            "residual_kwh":incoming-outgoing,"seconds":duration}
            for k in totals:totals[k]+=v[k]
        else:
            row["state"]="future" if all(r["state"]=="future" for r in ch.values()) else "incomplete"
        out.append(row)
    count=exact_count+estimated_count
    expected=sum((b["end"]-b["start"]).total_seconds() for b in out)
    incoming=totals["pv1"]+totals["pv2"]+totals["grid_import_total"]+totals["battery_discharge_total"] if count else None
    outgoing=totals["load_energy_total"]+totals["grid_export_total"]+totals["battery_charge_total"] if count else None
    return {**report,"state":"sample_limit" if report["errors"] else "available" if count else "no_matched_intervals",
            "summary":{"exact_intervals":exact_count,"estimated_intervals":estimated_count,
                       "matched_intervals":count,"expected_intervals":len(out),"matched_seconds":seconds,
                       "expected_seconds":expected,"coverage_pct":round(100*seconds/expected,4) if expected else 0,
                       "channels":totals if count else None,"incoming_kwh":incoming,"outgoing_kwh":outgoing,
                       "residual_kwh":incoming-outgoing if count else None},
            "shared_comparison":shared,"buckets":out}


def branch_heatmap_members(metric):
    """Explicit scope for the two-inverter branch-counter heatmap."""
    keys={"pv":"pv_energy_total","pv1":"pv_energy_total","pv2":"pv_energy_total",
          "load":"load_energy_total","import":"grid_import_total","export":"grid_export_total",
          "charge":"battery_charge_total","discharge":"battery_discharge_total"}
    if metric not in keys:raise ValueError("Unsupported heatmap metric")
    slots=(1,) if metric=="pv1" else (2,) if metric=="pv2" else (1,2)
    return tuple((slot,keys[metric]) for slot in slots)


def heatmap(devices,buckets,cutoff,results,errors,metric,members):
    from datetime import timezone
    from zoneinfo import ZoneInfo
    zone=ZoneInfo("Europe/Kyiv")
    missing=missing_intervals(buckets,cutoff,"device_missing")
    slots={int(d["slot_no"]):d for d in devices}
    cells=[]
    counts={}
    totals={"exact":Decimal(0),"estimated":Decimal(0)}
    peak=None
    for i,(lo,hi,*_) in enumerate(buckets):
        local=lo.replace(tzinfo=timezone.utc).astimezone(zone)
        readings=[{"slot":slot,"key":key,"device":slots.get(slot,{}).get("device_key"),
                   **results.get((slot,key),missing)[i]} for slot,key in members]
        if all(complete(r) for r in readings):
            state="exact" if all(r["state"]=="exact" for r in readings) else "estimated"
            value=sum((r["value"] for r in readings),Decimal(0))
            totals[state]+=value
            peak=value if peak is None else max(peak,value)
        else:
            states={r["state"] for r in readings}
            state="future" if states=={"future"} else "invalid" if "invalid" in states else "reset" if "reset" in states else "partial" if any(r["covered_seconds"] for r in readings) else "missing"
            value=None
        counts[state]=counts.get(state,0)+1
        cells.append({"start":lo,"end":hi,"day":local.date().isoformat(),"hour":local.hour,
                      "fold":local.fold,"offset":local.strftime("%z"),"state":state,
                      "value":value,"readings":readings})
    return {"method":METHOD,"metric":metric,"unit":"kWh","aggregation_verified":False,"cutoff_utc":cutoff,
            "state":"sample_limit" if errors else "available" if any(c["value"] is not None or any(r["covered_seconds"] for r in c["readings"]) for c in cells) else "no_data",
            "summary":{"expected_hours":len(cells),"counts":counts,
                       "exact_total_kwh":totals["exact"] if counts.get("exact") else None,
                       "estimated_total_kwh":totals["estimated"] if counts.get("estimated") else None,
                       "complete_total_kwh":sum(totals.values()) if counts.get("exact") or counts.get("estimated") else None,
                       "complete_max_kwh":peak},"cells":cells}
