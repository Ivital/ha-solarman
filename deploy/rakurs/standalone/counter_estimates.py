"""Opt-in V99 counter analytics. Do not replace exact counter reports.

Read each registered stream in an indexed, capped range under a consistent
snapshot. Full estimates require uninterrupted, valid, nondecreasing
segments with maximum 120s gap. No interpolation over resets or bad samples.
"""
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from time import monotonic
from zoneinfo import ZoneInfo
import re
from .verified_decode import approved_mapping_revisions

from .temporal_alignment import counter_intervals, counter_value, MAX_COUNTER_GAP_SECONDS

METHOD="bounded_linear_counter_boundary_v1"
MAX_STREAM_POINTS=120000
MAX_STREAMS=12
BUDGET_SECONDS=8
# Set only by the background refresh CLI (daily_report_cache.main): cold archive pages may need
# more than the interactive 1.5 s statement limit. Web requests never change it.
CLI_STATEMENT_MS=None
CLI_BUDGET_SECONDS=240
# B24. Highest average power a per-inverter counter can plausibly integrate. Values above it are
# barriers; this is a plausibility bound, not a calibration or an operating limit.
# Grid: the site's permitted power, stated by the owner on 27.12.2026.
GRID_PERMITTED_KW=100.0
# Battery: SUN-20K-SG05LP3-EU-SM2 datasheet, 350 A maximum charge/discharge at 40-60 V. The bank of
# six SE-G5.1 Pro-B (100 A each, 57.6 V) allows more in total, so one inverter's limit is binding.
BATTERY_MAX_KW=350*60/1000
def _rate_limits():
    from .parallel_support import NOMINAL_W_PER_INVERTER
    # PV, load and generator ports: twice the 20 kW AC nominal.
    port=2*NOMINAL_W_PER_INVERTER/1000
    return {"pv_energy_total":port,"load_energy_total":port,"generator_energy_total":port,
            "battery_charge_total":BATTERY_MAX_KW,"battery_discharge_total":BATTERY_MAX_KW,
            "grid_import_total":GRID_PERMITTED_KW,"grid_export_total":GRID_PERMITTED_KW}
RATE_LIMIT_KW=_rate_limits()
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


# Month heatmap reads one counter stream. The database only joins and orders
# it (about 3 s for a month of samples); window functions over the joined
# rows needed more than the 10 s statement limit, so the boundary pass is a
# single linear scan here.
MAX_RAW_POINTS=160000
RAW_CHUNK=timedelta(days=2)
_MINUTE=timedelta(minutes=1)
_EPOCH=datetime(2000,1,1)


def compact_boundary_rows(rows):
    """Keep minute edges and every sample that touches a continuity barrier.

    Keep the first and last joined sample in every UTC minute, plus every
    sample around a duplicate, invalid evidence row, mapping change or
    counter reset. The estimator still sees the complete stream whenever a
    boundary could change the result. A tied timestamp is always kept, so the
    arbitrary order among ties cannot change which rows are marked.
    """
    def barrier(r):
        return (r["quality"]!="good" or r["archive_evidence_state"]!="recorded"
                or r["value_decimal"] is None or r["mapping_revision"] is None)
    last=len(rows)-1
    stamps=[r["observed_at_utc"] for r in rows]
    # A duplicate timestamp turns the whole tie group into one invalid point, so the segments on
    # both sides of it are lost. Their outer neighbours must survive, or compaction would
    # bridge a barrier the full stream does not have.
    tied=[(i>0 and stamps[i-1]==stamps[i]) or (i<last and stamps[i+1]==stamps[i]) for i in range(len(rows))]
    kept=[]
    for i,r in enumerate(rows):
        if i==0 or i==last:
            kept.append(r);continue
        prev,nxt=rows[i-1],rows[i+1]
        t=r["observed_at_utc"]
        minute=(t-_EPOCH)//_MINUTE
        if ((prev["observed_at_utc"]-_EPOCH)//_MINUTE!=minute or (nxt["observed_at_utc"]-_EPOCH)//_MINUTE!=minute
                or tied[i-1] or tied[i] or tied[i+1]
                or barrier(r) or barrier(prev) or barrier(nxt)
                or (r["mapping_revision"]!=prev["mapping_revision"])
                or (r["mapping_revision"]!=nxt["mapping_revision"])
                or r["value_decimal"]<prev["value_decimal"] or nxt["value_decimal"]<r["value_decimal"]):
            kept.append(r)
    return kept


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
    statement_ms=getattr(open_db,"statement_ms",None) or CLI_STATEMENT_MS
    db=open_db()
    started=monotonic()
    budget=CLI_BUDGET_SECONDS if statement_ms else 24 if minute_boundaries else BUDGET_SECONDS
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME="+str(int(statement_ms) if statement_ms else 10000 if minute_boundaries else 1500))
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
                    sql=joined_counter_rows_sql()
                else:
                    sql=evidence_sql(sql)+" ORDER BY observed_at_utc"
                if minute_boundaries and evidence_sql is None and not site_counters:
                    # One statement per chunk, so no single read approaches the 10 s limit
                    # however dense the stream is; the shared budget still bounds the total.
                    raw=[]
                    start=lo
                    while start<=hi and len(raw)<=MAX_RAW_POINTS:
                        stop=min(start+RAW_CHUNK,hi+timedelta(microseconds=1))
                        if monotonic()-started>budget:
                            raise TimeoutError("Counter estimate read budget exhausted")
                        cur.execute(sql,(d["id"],start,stop-timedelta(microseconds=1),key,MAX_RAW_POINTS+1-len(raw)))
                        raw.extend(cur.fetchall())
                        start=stop
                    if len(raw)>MAX_RAW_POINTS:
                        errors[slot,key]="sample_limit"
                        results[slot,key]=missing_intervals(buckets,cutoff,"sample_limit")
                        continue
                    raw=compact_boundary_rows(raw)
                else:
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
                results[slot,key]=counter_intervals(points,buckets,cutoff,max_kw=RATE_LIMIT_KW.get(key))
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
    # Coverage is judged against intervals that have already ended; future and
    # still-running intervals are reported separately, never as missing data.
    cutoff=report.get("cutoff_utc")
    elapsed=[b for b in out if cutoff is None or b["end"]<=cutoff]
    future=[b for b in out if cutoff is not None and b["start"]>=cutoff]
    expected=sum((b["end"]-b["start"]).total_seconds() for b in elapsed)
    incoming=totals["pv1"]+totals["pv2"]+totals["grid_import_total"]+totals["battery_discharge_total"] if count else None
    outgoing=totals["load_energy_total"]+totals["grid_export_total"]+totals["battery_charge_total"] if count else None
    return {**report,"state":"sample_limit" if report["errors"] else "available" if count else "no_matched_intervals",
            "summary":{"exact_intervals":exact_count,"estimated_intervals":estimated_count,
                       "matched_intervals":count,"expected_intervals":len(elapsed),"calendar_intervals":len(out),
                       "future_intervals":len(future),"ongoing_intervals":len(out)-len(elapsed)-len(future),
                       "matched_seconds":seconds,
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


# Deye daily counters (R526 etc.) are cleared by the inverter itself, on slave Deye No.2 about
# every hour since 2026-12-23. A daily figure is therefore the cumulative total now minus the
# total at Kyiv midnight, never the device's own *_today register.
KYIV=ZoneInfo("Europe/Kyiv")
DAY_START_MAX_SPAN=timedelta(hours=6)


def kyiv_day_start(observed_utc):
    """(naive UTC instant of Kyiv midnight, ISO Kyiv date) for a naive UTC sample time."""
    local=observed_utc.replace(tzinfo=timezone.utc).astimezone(KYIV)
    start=datetime(local.year,local.month,local.day,tzinfo=KYIV)
    return start.astimezone(timezone.utc).replace(tzinfo=None),local.date().isoformat()


def day_start_reading(before,after,start,kyiv_day,max_span=DAY_START_MAX_SPAN):
    """Cumulative counter at `start` from the last sample not after it and the first one after it.

    before/after are (naive UTC datetime, Decimal) or None. A gap wider than max_span, a decrease
    (counter reset) or a missing neighbour gives None; a value is never guessed. Inside a gap the
    counter is interpolated linearly, so the error is bounded by the energy of that gap.
    """
    if before is None or after is None:
        return None
    (t0,v0),(t1,v1)=before,after
    if not (t0<=start<t1) or t1-t0>max_span:
        return None
    v0,v1=Decimal(v0),Decimal(v1)
    if not v0.is_finite() or not v1.is_finite() or v0<0 or v1<v0:
        return None
    exact=t0==start
    value=v0 if exact else v0+(v1-v0)*Decimal(str((start-t0).total_seconds()))/Decimal(str((t1-t0).total_seconds()))
    return {"value":str(value.quantize(Decimal("0.001"))),"at_utc":start.isoformat(),
            "method":"sample_at_midnight" if exact else "interpolated_between_samples",
            "before_at_utc":t0.isoformat(),"after_at_utc":t1.isoformat(),"kyiv_day":kyiv_day}


DAY_START_SQL_BEFORE=(
    "SELECT m.observed_at_utc AS at,m.value_decimal AS value FROM rakurs_signals s "
    "STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
    "ON m.device_id=%s AND m.signal_id=s.id AND m.observed_at_utc<=%s AND m.observed_at_utc>%s "
    "WHERE s.signal_key=%s AND m.quality='good' AND m.ingest_source='rakurs_verified_decoder' "
    "AND m.value_decimal IS NOT NULL ORDER BY m.observed_at_utc DESC LIMIT 1")
DAY_START_SQL_AFTER=(
    "SELECT m.observed_at_utc AS at,m.value_decimal AS value FROM rakurs_signals s "
    "STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
    "ON m.device_id=%s AND m.signal_id=s.id AND m.observed_at_utc>%s AND m.observed_at_utc<=%s "
    "WHERE s.signal_key=%s AND m.quality='good' AND m.ingest_source='rakurs_verified_decoder' "
    "AND m.value_decimal IS NOT NULL ORDER BY m.observed_at_utc ASC LIMIT 1")


def day_start_for(one,device_id,signal_key,observed_utc):
    """Counter value at Kyiv midnight of the day of `observed_utc`, read with two indexed lookups."""
    start,day=kyiv_day_start(observed_utc)
    lo,hi=start-DAY_START_MAX_SPAN,start+DAY_START_MAX_SPAN
    b=one(DAY_START_SQL_BEFORE,(device_id,start,lo,signal_key))
    a=one(DAY_START_SQL_AFTER,(device_id,start,hi,signal_key))
    pair=lambda r:None if not r else (r["at"],Decimal(str(r["value"])))
    return day_start_reading(pair(b),pair(a),start,day)


# Daily inverter losses as the change since Kyiv midnight of the cumulative balance
# (PV + import + discharge + generator) - (load + export + charge). Deye's own daily loss
# field is built from the daily registers that slave Deye No.2 clears during the day.
LOSS_TOTALS = {"p3_0141": ("pv_energy_total", 1), "p3_0134": ("grid_import_total", 1),
               "p3_0129": ("battery_discharge_total", 1), "p3_0139": ("generator_energy_total", 1),
               "p3_0137": ("load_energy_total", -1), "p3_0135": ("grid_export_total", -1),
               "p3_0128": ("battery_charge_total", -1)}


def daily_loss_from_totals(one,device_id,components,observed_utc):
    """kWh lost since Kyiv midnight, or None when any total has no midnight value of the same day."""
    if set(components)!=set(LOSS_TOTALS):
        return None
    day=kyiv_day_start(observed_utc)[1]
    loss=Decimal(0)
    starts={}
    for field,(signal,sign) in LOSS_TOTALS.items():
        start=day_start_for(one,device_id,signal,observed_utc)
        if not start or start["kyiv_day"]!=day:
            return None
        delta=Decimal(str(components[field]))-Decimal(start["value"])
        if not delta.is_finite() or delta<0:
            return None
        loss+=sign*delta
        starts[signal]=start["value"]
    return {"value":loss,"kyiv_day":day,"day_start_values":starts}
