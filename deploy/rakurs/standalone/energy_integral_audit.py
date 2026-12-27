"""Bounded read-only archive audit. No commissioning, hardware I/O or live API changes.

Power integrals are estimates under piecewise-linear interpolation. Compare
each counter's own exact window against both branch reports, not a certified
site sum. Only current enabled decoder evidence is eligible.
"""
import argparse
import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

MAX_POWER_GAP = 120
MAX_COUNTER_GAP = 300
MIN_WINDOW = 900
MAX_ROWS = 6000
# 25h observed density peaks at 14,600 rows per stream. Preserve all
# samples and both brackets, with a separate finite common-window cap.
MAX_COMMON_ROWS = 20000
COUNTERS = {
    "pv_energy_total": ("pv", "positive"),
    "load_energy_total": ("load", "positive"),
    "battery_charge_total": ("battery", "negative"),
    "battery_discharge_total": ("battery", "positive"),
    "grid_import_total": ("grid", "positive"),
    "grid_export_total": ("grid", "negative"),
}
POWER_FIELDS = {
    "p3_0220": "pv", "p3_0211": "load", "p3_0156": "battery",
    "p3_0179": "external_ct",
}
D = Decimal


def seconds(delta):
    return D(delta.days*86400+delta.seconds)+D(delta.microseconds)/1000000


def signed_area(a,b,dt):
    """Return nonnegative positive and negative energy magnitudes, in kWh.

    Split at the linear zero crossing rather than clipping only endpoints.
    Inputs are kW and seconds.
    """
    dt=D(dt)
    if a>=0 and b>=0:
        return (a+b)*dt/7200,D(0)
    if a<=0 and b<=0:
        return D(0),-(a+b)*dt/7200
    width=abs(a)/(abs(a)+abs(b))*dt
    first=abs(a)*width/7200
    second=abs(b)*(dt-width)/7200
    return (first,second) if a>0 else (second,first)


def integrate(points,lo,hi,*,max_gap=MAX_POWER_GAP,nonnegative=False):
    """Strict full-window integration with bounded boundary interpolation."""
    if hi<=lo or len(points)<2:
        return None
    ts=[p[0] for p in points]
    if any(b<=a for a,b in zip(ts,ts[1:])):
        raise ValueError("Nonunique or unordered observations")
    if ts[0]>lo or ts[-1]<hi:
        return None
    first=max(0,bisect_right(ts,lo)-1)
    last=min(len(ts)-1,bisect_left(ts,hi))
    pos=neg=D(0)
    max_seen=D(0)
    for (t,a),(u,b) in zip(points[first:last],points[first+1:last+1]):
        left,right=max(lo,t),min(hi,u)
        if left>=right:
            continue
        dt=seconds(u-t)
        if dt>max_gap or not a.is_finite() or not b.is_finite():
            return None
        if nonnegative and (a<0 or b<0):
            return None
        aa=a+(b-a)*seconds(left-t)/dt
        bb=a+(b-a)*seconds(right-t)/dt
        pp,nn=signed_area(aa,bb,seconds(right-left))
        pos+=pp
        neg+=nn
        max_seen=max(max_seen,dt)
    return {"positive":pos,"negative":neg,"max_gap_seconds":max_seen}


def counter_window(points,lo,hi):
    """Do not interpolate cumulative counters or conceal interior resets."""
    chosen=[(t,v) for t,v in points if lo<=t<=hi]
    if len(chosen)<2:
        return None,"missing_counter"
    if any(not v.is_finite() or v<0 for t,v in chosen):
        return None,"invalid_counter"
    for (t,a),(u,b) in zip(chosen,chosen[1:]):
        if u<=t or b<a:
            return None,"reset_or_duplicate"
        if seconds(u-t)>MAX_COUNTER_GAP:
            return None,"counter_gap"
    first,last=chosen[0][0],chosen[-1][0]
    if seconds(last-first)<MIN_WINDOW:
        return None,"short_window"
    return (first,last,chosen[-1][1]-chosen[0][1]),None


def compare_window(counter,local,peer,lo,hi,direction,nonnegative):
    c,reason=counter_window(counter,lo,hi)
    if c is None:
        return {"state":reason}
    first,last,delta=c
    a=integrate(local,first,last,nonnegative=nonnegative)
    b=integrate(peer,first,last,nonnegative=nonnegative)
    if a is None or b is None:
        return {"state":"power_coverage_missing","first":first,"last":last,
                "counter_delta":delta,"local_covered":a is not None,"peer_covered":b is not None}
    opposite="negative" if direction=="positive" else "positive"
    return {"state":"comparable","first":first,"last":last,"counter_delta":delta,
            "local_kwh":a[direction],"peer_kwh":b[direction],
            "branch_gross_sum_kwh":a[direction]+b[direction],
            "opposite_local_kwh":a[opposite],"opposite_peer_kwh":b[opposite],
            "max_power_gap_seconds":max(a["max_gap_seconds"],b["max_gap_seconds"]),
            "aggregation_verified":False}


def summarize(windows):
    valid=[w for w in windows if w["state"]=="comparable"]
    totals={k:sum((w[k] for w in valid),D(0)) if valid else None
            for k in ("counter_delta","local_kwh","peer_kwh","branch_gross_sum_kwh",
                      "opposite_local_kwh","opposite_peer_kwh")}
    # Compare absolute errors per window, not just canceling signed residuals.
    errors={key:sum((abs(w["counter_delta"]-w[key]) for w in valid),D(0)) if valid else None
            for key in ("local_kwh","peer_kwh","branch_gross_sum_kwh","opposite_local_kwh","opposite_peer_kwh")}
    return {"comparable_windows":len(valid),"excluded_windows":len(windows)-len(valid),
            "comparable_seconds":sum((seconds(w["last"]-w["first"]) for w in valid),D(0)),
            "totals":totals,"sum_absolute_window_errors_kwh":errors,
            "aggregation_verified":False,"physical_efficiency_verified":False}


def query_points(query,binding,lo,hi,*,max_rows=MAX_ROWS,strict_span=False):
    if type(max_rows) is not int or not 1<=max_rows<=MAX_COMMON_ROWS:
        raise ValueError("Invalid stream row budget")
    from .verified_decode import revision_filter
    revision_sql,revisions=revision_filter("e.mapping_revision",binding)
    if strict_span:
        # Read the indexed field-sample stream first. Invalid quality, stale
        # mapping and absent frame/fingerprint are explicit barriers. Do not
        # inner-join them away before integrating the series.
        from .verified_decode import binding_span
        start=binding["start_address"]
        data=query(
            "SELECT s.observed_at_utc AS t,CASE WHEN EXISTS ("
            "SELECT 1 FROM rakurs_decoded_evidence e "
            "JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
            "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
            "JOIN rakurs_modbus_poll_runs p ON p.id=e.poll_id AND p.device_id=e.device_id "
            "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
            "WHERE e.device_id=s.device_id AND e.field_id=s.field_id "
            "AND e.observed_at_utc=s.observed_at_utc AND "+revision_sql+" "
            "AND e.signal_id <=> %s AND f.function_code=3 AND f.status='ok' "
            "AND p.quality='good' AND p.slave_id=e.device_id "
            "AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
            "AND p.transport IN ('gateway','modbus-tcp') "
            "AND p.status='complete' AND p.request_count=p.response_count "
            "AND p.response_count>0 AND p.exception_count=0 "
            "AND f.start_address<=%s AND f.start_address+f.requested_count>=%s "
            ") AND s.quality='good' AND s.ingest_source='rakurs_verified_decoder' "
            "THEN s.value_decimal ELSE NULL END AS v "
            "FROM rakurs_modbus_field_samples s "
            "WHERE s.device_id=%s AND s.field_id=%s AND s.observed_at_utc BETWEEN %s AND %s "
            "ORDER BY s.observed_at_utc LIMIT %s",
            (*revisions,binding["signal_id"],start,start+binding_span(binding),
             binding["device_id"],binding["field_id"],lo,hi,max_rows+1))
        if len(data)>max_rows:
            raise ValueError("Bounded stream row limit exceeded")
        scale=D(".001") if binding["unit"]=="W" else D(1)
        points=[]
        for row in data:
            v=D("NaN") if row["v"] is None else D(row["v"])*scale
            if points and row["t"]<points[-1][0]:
                raise ValueError("Unordered evidence")
            if points and row["t"]==points[-1][0]:
                points[-1]=(row["t"],D("NaN"))
            else:
                points.append((row["t"],v))
        return points
    extra=""
    span_params=()
    data=query(
        "SELECT e.observed_at_utc AS t,s.value_decimal AS v "
        "FROM rakurs_decoded_evidence e "
        "JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id "
        "AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc "
        "JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
        "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
        "JOIN rakurs_modbus_poll_runs p ON p.id=e.poll_id AND p.device_id=e.device_id "
        "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE e.device_id=%s AND e.field_id=%s AND "+revision_sql+" "
        "AND e.signal_id <=> %s AND e.observed_at_utc BETWEEN %s AND %s "
        "AND f.function_code=3 AND f.status='ok' AND p.quality='good' "
        "AND p.slave_id=e.device_id AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "AND p.transport IN ('gateway','modbus-tcp') "
        "AND s.quality='good' AND s.ingest_source='rakurs_verified_decoder' "
        "AND s.value_decimal IS NOT NULL "+extra+"ORDER BY e.observed_at_utc LIMIT %s",
        (binding["device_id"],binding["field_id"],*revisions,
         binding["signal_id"],lo,hi,*span_params,max_rows+1))
    if len(data)>max_rows:
        raise ValueError("Bounded stream row limit exceeded")
    scale=D(".001") if binding["unit"]=="W" else D(1)
    points=[(r["t"],D(r["v"])*scale) for r in data]
    if any(b[0]<=a[0] for a,b in zip(points,points[1:])):
        raise ValueError("Duplicate or unordered evidence")
    return points


def query_common_points(query,binding,lo,hi,source_cutoff,*,strict_span=False):
    """Read both real brackets, never beyond the observed database cutoff.

    Integration remains clipped to [lo, hi] and retains MAX_POWER_GAP.
    The extra right-hand samples are evidence for interpolation, not energy
    outside the requested interval.
    """
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Expected bounded common window")
    return query_points(query,binding,lo-timedelta(seconds=MAX_POWER_GAP),
                        min(hi+timedelta(seconds=MAX_POWER_GAP),source_cutoff),
                        max_rows=MAX_COMMON_ROWS,**({"strict_span":True} if strict_span else {}))


def select_bindings(query,devices,*,common_only=False,site_balance=False):
    from .paired_snapshot import physical_pair
    pair=physical_pair(devices)
    if pair is None:
        raise ValueError("Expected verified physical pair")
    keys=("grid_power",) if common_only else tuple(COUNTERS)+("grid_power",)
    fields=tuple(k for k,v in POWER_FIELDS.items() if not common_only or v!="external_ct" or site_balance)
    if site_balance:
        if not common_only:
            raise ValueError("Site balance requires common windows")
        fields+=("p3_0219",)
    marks=lambda values:",".join(["%s"]*len(values))
    bindings=query(
        "SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,b.serial_number AS source_serial,"
        "b.identity_words_json,b.identity_variants_json,b.function_code,b.start_address,b.word_count,"+
        "f.field_key,f.unit,sg.signal_key "
        "FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id "
        "AND d.serial_number=b.serial_number JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "LEFT JOIN rakurs_signals sg ON sg.id=b.signal_id "
        "WHERE b.enabled=1 AND b.function_code=3 AND b.device_id IN (1,2) "
        "AND (sg.signal_key IN ("+marks(keys)+") OR f.field_key IN ("+marks(fields)+")) "
        "ORDER BY b.device_id,f.field_key",keys+fields)
    selected={}
    def insert(key,binding):
        if key in selected:
            raise ValueError("Ambiguous mapping for "+str(key))
        selected[key]=binding
    for b in bindings:
        did=b["device_id"]
        if did not in pair or b["source_serial"]!=pair[did]["serial_number"]:
            raise ValueError("Source serial changed during archive read")
        if b["signal_key"] in COUNTERS and b["unit"]=="kWh":
            insert((did,b["signal_key"]),b)
        if b["field_key"] in POWER_FIELDS and b["unit"]=="W":
            channel=POWER_FIELDS[b["field_key"]]
            if not site_balance or channel!="external_ct" or did==1:
                insert((did,channel),b)
        if site_balance and did==1 and b["field_key"]=="p3_0219" and b["unit"]=="W":
            insert((1,"generator"),b)
        # Select the actual commissioned native grid binding, not an assumed
        # catalog field; keep external CT separate and never substitute it.
        if b["signal_key"]=="grid_power" and b["unit"]=="W":
            insert((did,"grid"),b)
    return selected


def audit(query,devices,lo,hi,*,common_only=False,include_hours=True,source_cutoff=None,include_load_profile=False):
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Expected bounded audit window")
    selected=select_bindings(query,devices,common_only=common_only)
    streams={}
    if common_only and source_cutoff is None:
        source_cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
    for key,b in selected.items():
        streams[key]=(query_common_points(query,b,lo,hi,source_cutoff,strict_span=True) if common_only
                      else query_points(query,b,lo-timedelta(seconds=MAX_POWER_GAP),hi,strict_span=True))
    if common_only:
        from .energy_common_window import common_report
        result=common_report(streams,lo,hi,include_hours=include_hours)
        if include_load_profile:
            from .common_power_history import build_history
            from .common_load_profile import hourly_profile
            result["load_profile"]=hourly_profile(build_history(streams,lo,hi))
        result["streams"]=[{"device_id":did,"channel":key,"field_key":b["field_key"],
                            "mapping_revision":b["mapping_revision"],"rows":len(streams[did,key])}
                           for (did,key),b in sorted(selected.items())]
        return result
    windows=[]
    t=lo
    while t<hi:
        end=min(t+timedelta(hours=1),hi)
        windows.append((t,end))
        t=end
    results=[]
    for did in (1,2):
        for key,(power,direction) in COUNTERS.items():
            alternatives=[power]+(["external_ct"] if power=="grid" else [])
            for source in alternatives:
                local=streams.get((did,source),[])
                peer=streams.get((3-did,source),[])
                counter=streams.get((did,key),[])
                data=[compare_window(counter,local,peer,a,b,direction,power in ("pv","load"))
                      for a,b in windows]
                results.append({"device_id":did,"counter":key,"power_source":source,
                                "direction_hypothesis":direction,
                                "windows":data,"summary":summarize(data)})
    return {"from":lo,"to":hi,"aggregation_verified":False,
            "method":"bounded_piecewise_linear_estimate_current_decoder_evidence",
            "max_power_gap_seconds":MAX_POWER_GAP,"max_counter_gap_seconds":MAX_COUNTER_GAP,
            "minimum_window_seconds":MIN_WINDOW,
            "streams":[{"device_id":did,"channel":key,"field_key":b["field_key"],
                        "mapping_revision":b["mapping_revision"],"rule_json":b["rule_json"],
                        "unit":b["unit"],"rows":len(streams[did,key])}
                       for (did,key),b in sorted(selected.items())],
            "reports":results}


def audit_site(query,devices,lo,hi,*,source_cutoff=None,include_hours=True):
    """GEN-inclusive evidence audit, separate from legacy persisted rollups."""
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Expected bounded site window")
    from .energy_common_window import site_report
    if source_cutoff is None:
        source_cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
    hi=min(hi,source_cutoff)
    if hi<=lo:
        raise ValueError("No observed window")
    selected=select_bindings(query,devices,common_only=True,site_balance=True)
    streams={key:query_common_points(query,b,lo,hi,source_cutoff,strict_span=True)
             for key,b in selected.items()}
    result=site_report(streams,lo,hi,include_hours=include_hours)
    result["streams"]=[{"device_id":did,"channel":key,"field_key":b["field_key"],
                        "mapping_revision":b["mapping_revision"],"rows":len(streams[did,key])}
                       for (did,key),b in sorted(selected.items())]
    return result


def main():
    from flask import g
    from .app import app,open_db,parallel_registered_devices,rows
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date",required=True,type=date.fromisoformat)
    parser.add_argument("--common-only",action="store_true",help="Integrate only common covered power segments")
    args=parser.parse_args()
    zone=ZoneInfo("Europe/Kyiv")
    opening=datetime.combine(args.date,time.min,zone)
    lo=opening.astimezone(timezone.utc).replace(tzinfo=None)
    hi=(opening+timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        db=open_db()
        g.mysql=db
        try:
            with db.cursor() as cur:
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            hi=min(hi,rows("SELECT UTC_TIMESTAMP(6) AS now_utc")[0]["now_utc"])
            result=audit(rows,parallel_registered_devices(),lo,hi,common_only=args.common_only)
            if args.common_only:
                print("COMMON_WINDOW_SUMMARY",json.dumps({k:v for k,v in result.items() if k!="hours"},default=str))
                for hour in result["hours"]:
                    print("COMMON_WINDOW_HOUR",json.dumps(hour,default=str))
                print("RAKURS_V95_4_COMMON_WINDOW=COMPLETE")
            else:
                print("AUDIT_METADATA",json.dumps({k:v for k,v in result.items() if k not in ("streams","reports")},default=str))
                for s in result["streams"]:
                    print("POWER_COUNTER_STREAM",json.dumps(s,default=str))
                for r in result["reports"]:
                    print("INTEGRAL_SUMMARY",json.dumps({k:v for k,v in r.items() if k!="windows"},default=str))
                    for w in r["windows"]:
                        print("INTEGRAL_WINDOW",json.dumps({"device_id":r["device_id"],"counter":r["counter"],
                              "power_source":r["power_source"],**w},default=str))
        finally:
            db.rollback()
    print("AUDIT_MYSQL_WRITES=0")
    print("AUDIT_MODBUS_COMMANDS=0")
    print("RAKURS_V95_4_AUDIT=COMPLETE" if args.common_only else "RAKURS_V95_3_INTEGRAL_AUDIT=COMPLETE")


if __name__=="__main__":
    main()
