"""GEN-inclusive common UTC history and exact same-contract CSV.

Explicit opt-in version: never read legacy v1 rollup/cache as a v2 result.
All reported energy is restricted to the common covered segments.
"""
from bisect import bisect_left,bisect_right
import csv
from datetime import timedelta,timezone
from decimal import Decimal as D
import hashlib
import io
import json
from time import monotonic

from .energy_integral_audit import (seconds,select_bindings,query_common_points,
    query_points,MAX_POWER_GAP,MAX_COMMON_ROWS)
from .energy_common_window import estimate_window
from .paired_snapshot import physical_pair

METHOD="site_common_utc5_barrier_v2"
SCOPES=("native_branch_sum","master_external_ct")
CHANNELS=("pv","load","battery","grid","generator")
MAX_WINDOW=timedelta(hours=25)
BUCKET=timedelta(minutes=5)

def stamp(t):
    return t.replace(tzinfo=timezone.utc).isoformat(timespec="microseconds").replace("+00:00","Z")

def bounds(lo,hi):
    if not lo<hi<=lo+MAX_WINDOW:raise ValueError("Bounded site history required")
    while lo<hi:
        edge=lo.replace(minute=lo.minute//5*5,second=0,microsecond=0)+BUCKET
        end=min(hi,edge)
        yield lo,end
        lo=end

def build(streams,lo,hi):
    ts={k:[t for t,v in points] for k,points in streams.items()}
    if any(any(b<=a for a,b in zip(t,t[1:])) for t in ts.values()):
        raise ValueError("Duplicate or unordered timestamps")
    scenarios={}
    for scope in SCOPES:
        rows=[]
        covered=D(0)
        totals={ch:{"positive_kwh":D(0),"negative_kwh":D(0)} for ch in CHANNELS}
        incoming=outgoing=D(0)
        for a,b in bounds(lo,hi):
            sliced={k:streams[k][max(0,bisect_right(t,a)-1):min(len(t),bisect_left(t,b)+1)]
                    for k,t in ts.items()}
            r=estimate_window(sliced,a,b,site_grid=scope,include_extrema=True,net_only=True)
            duration=seconds(b-a)
            support=r["covered_seconds"]
            covered+=support
            full=support==duration
            channels={}
            for ch in CHANNELS:
                item=r["net"][ch] if support else None
                ext=r["covered_extrema_kw"][ch]
                pos=item["positive_kwh"] if item else None
                neg=item["negative_kwh"] if item else None
                channels[ch]={"positive_kwh":pos,"negative_kwh":neg,
                    "mean_kw":(pos-neg)*3600/duration if full else None,
                    "covered_min_kw":ext["minimum"],"covered_max_kw":ext["maximum"]}
                if support:
                    totals[ch]["positive_kwh"]+=pos
                    totals[ch]["negative_kwh"]+=neg
            if support:
                incoming+=r["incoming_kwh"]
                outgoing+=r["outgoing_kwh"]
            rows.append({"start":a,"end":b,"state":"full" if full else "partial" if support else "missing",
                "covered_seconds":support,"expected_seconds":duration,"channels":channels,
                "incoming_kwh":r["incoming_kwh"],"outgoing_kwh":r["outgoing_kwh"],
                "residual_kwh":r["balance_residual_kwh"]})
        elapsed=seconds(hi-lo)
        scenarios[scope]={"state":"estimated" if covered else "unavailable","grid_source":scope,
            "covered_seconds":covered,"excluded_seconds":elapsed-covered,
            "coverage_pct":100*covered/elapsed,"buckets":rows,
            "totals":totals if covered else None,"incoming_kwh":incoming if covered else None,
            "outgoing_kwh":outgoing if covered else None,
            "residual_kwh":incoming-outgoing if covered else None}
    return report_contract(lo,hi,scenarios)


def report_contract(lo,hi,scenarios):
    return {"method":METHOD,"start":lo,"end":hi,"timezone":"UTC","interval":"half_open",
        "bucket_seconds":300,"power_unit":"kW","energy_unit":"kWh","generator_source":"master_only",
        "sign_verified":False,"aggregation_verified":False,"physical_loss_verified":False,
        "scope":"covered_segments_only","interpolation":"bounded_linear_120s_rejected_sample_barrier",
        "cache_compatible_v1":False,"scenarios":scenarios}

def source_signature(devices,selected):
    pair=physical_pair(devices)
    required={(slot,ch) for slot in (1,2) for ch in ("pv","load","battery","grid")} | {(1,"generator"),(1,"external_ct")}
    if pair is None or set(selected)!=required:
        raise ValueError("Incomplete site bindings or unverified pair")
    if any(not b.get("field_key") or not b.get("mapping_revision") for b in selected.values()):
        raise ValueError("Incomplete mapping provenance")
    identity=[METHOD,[(i,pair[i]["device_key"],pair[i]["serial_number"]) for i in (1,2)],
              [(slot,ch,b["field_key"],b["mapping_revision"]) for (slot,ch),b in sorted(selected.items())]]
    return hashlib.sha256(json.dumps(identity,separators=(",",":"),sort_keys=True).encode()).hexdigest()

ROLLUP_BUDGET_SECONDS=45
ROLLUP_MIN_SLICE=timedelta(minutes=15)
ROLLUP_MAX_SLICE=timedelta(hours=6)
MICROSECOND=timedelta(microseconds=1)

def rollup_stream(query,binding,lo,hi,cutoff):
    """Read the identical strict stream in disjoint inclusive SQL ranges.

    Split only 3024 timeouts, within one read-only snapshot and the caller's
    overall budget. No interpolation or missing-value substitution here.
    """
    from pymysql.err import OperationalError
    first=lo-timedelta(seconds=MAX_POWER_GAP)
    last=min(hi+timedelta(seconds=MAX_POWER_GAP),cutoff)
    points=[]
    def read(a,b):
        try:
            part=query_points(query,binding,a,b,max_rows=MAX_COMMON_ROWS,strict_span=True)
        except OperationalError as error:
            if error.args[0]!=3024 or b-a<=ROLLUP_MIN_SLICE:raise
            middle=a+(b-a)//2
            read(a,middle)
            read(middle+MICROSECOND,b)
            return
        if len(points)+len(part)>MAX_COMMON_ROWS:
            raise ValueError("Bounded stream row limit exceeded")
        if points and part and part[0][0]<=points[-1][0]:
            raise ValueError("Overlapping rollup stream slices")
        points.extend(part)
    while first<=last:
        end=min(last,first+ROLLUP_MAX_SLICE-MICROSECOND)
        read(first,end)
        first=end+MICROSECOND
    return points

def load(open_db,devices,lo,hi,*,budget_seconds=8,use_materialized=False,background=False):
    if not lo<hi<=lo+MAX_WINDOW:raise ValueError("Bounded site history required")
    if background:
        if use_materialized or budget_seconds!=ROLLUP_BUDGET_SECONDS:
            raise ValueError("Invalid background history mode")
    elif not 8<=budget_seconds<=20:raise ValueError("Invalid history budget")
    pair=physical_pair(devices)
    if pair is None:raise ValueError("Unverified pair")
    started=monotonic()
    db=open_db()
    queries=0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            nonlocal queries
            left=budget_seconds-(monotonic()-started)
            if left<=0:raise TimeoutError("Site history budget")
            if not sql.startswith("SELECT "):raise ValueError("Expected SELECT")
            queries+=1
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(left*1000))))+") */ "+sql[7:],args)
                return list(cur.fetchall())
        cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi=min(hi,cutoff)
        if hi<=lo:return {"state":"future","method":METHOD,"scenarios":{}}
        selected=select_bindings(query,devices,common_only=True,site_balance=True)
        signature=source_signature(devices,selected)
        def raw(a,b):
            streams={k:(rollup_stream(query,binding,a,b,cutoff) if background else
                        query_common_points(query,binding,a,b,cutoff,strict_span=True))
                     for k,binding in selected.items()}
            sources=[{"slot":k[0],"channel":k[1],"field_key":binding["field_key"],
                      "mapping_revision":binding["mapping_revision"],"rows":len(streams[k]),
                      "rejected_rows":sum(not v.is_finite() for _,v in streams[k])}
                     for k,binding in sorted(selected.items())]
            read_done=monotonic()
            report=build(streams,a,b)
            return report,sources,read_done
        # V2 uses the existing isolated daily rollup worker. Keep the
        # default raw loader unchanged for commissioning and rollup builds.
        cached={}
        if use_materialized and hi-lo>=timedelta(minutes=30):
            from pymysql import MySQLError
            from .site_rollup_store import read_records
            from .energy_period_rollup import ZONE
            from .site_history_materialized import materialized,partition,summarize
            first=lo.replace(tzinfo=timezone.utc).astimezone(ZONE).date()
            last=(hi-timedelta(microseconds=1)).replace(tzinfo=timezone.utc).astimezone(ZONE).date()+timedelta(days=1)
            try:
                decoded_history={}
                rows,_=read_records(query,first,last,cutoff,signature,include_history=True,decoded_history=decoded_history)
                cached=materialized(rows,lo,hi,cutoff,decoded_history=decoded_history)
            except (MySQLError,ValueError,KeyError,TypeError,ArithmeticError):
                cached={}
            if cached:
                parts=partition(bounds(lo,hi),cached)
                # Many small uncovered pieces would cost more than one raw
                # read. Avoid fragmented recomputation and preserve budgets.
                if sum(item is None for _,_,item in parts)>3 or len(cached)<len(list(bounds(lo,hi)))/2:
                    cached={}
        if not cached:
            report,sources,read_done=raw(lo,hi)
            build_done=monotonic()
            if build_done-started>budget_seconds:raise TimeoutError("Site history budget")
            return dict(report,source_cutoff_utc=cutoff,source_signature=signature,sources=sources,
                        performance={"sql_calls":queries,"elapsed_ms":round((build_done-started)*1000,2),
                                     "read_ms":round((read_done-started)*1000,2),
                                     "build_ms":round((build_done-read_done)*1000,2)})
        assembled={scope:[] for scope in SCOPES}
        snapshots=[]
        raw_parts=0
        for a,b,item in parts:
            if item is None:
                partial,_,_=raw(a,b)
                for scope in SCOPES:
                    assembled[scope].extend(dict(bucket,history_origin="raw",snapshot_cutoff_utc=cutoff) for bucket in partial["scenarios"][scope]["buckets"])
                raw_parts+=1
            else:
                pair,snapshot=item
                snapshots.append(snapshot)
                for scope in SCOPES:
                    assembled[scope].append(dict(pair[scope],history_origin="materialized",snapshot_cutoff_utc=snapshot))
        # Rebuild totals from the identical selected bucket objects, never
        # from averages, and label the separate materialized cutoffs.
        report=report_contract(lo,hi,{scope:summarize(scope,assembled[scope],lo,hi) for scope in SCOPES})
        done=monotonic()
        if done-started>budget_seconds:raise TimeoutError("Site history budget")
        return dict(report,source_cutoff_utc=cutoff,source_signature=signature,
                    history_origin="persisted_v2_with_exact_raw_edges",
                    materialized_buckets=len(snapshots),materialized_oldest_snapshot_utc=min(snapshots),
                    materialized_newest_snapshot_utc=max(snapshots),
                    historical_replay_guard="recorded_provenance_and_120s_brackets",
                    unlogged_late_decode_rechecked_by_rollup=True,
                    performance={"sql_calls":queries,"elapsed_ms":round((done-started)*1000,2),"raw_parts":raw_parts})
    finally:
        try:db.rollback()
        finally:db.close()

def data_revision(report):
    """Content revision includes source, interval and values, not read timing."""
    body={"method":report["method"],"source_signature":report.get("source_signature"),
          "start":report["start"],"end":report["end"],
          "scenarios":{scope:[{k:v for k,v in b.items() if k not in ("history_origin","snapshot_cutoff_utc")}
                              for b in report["scenarios"][scope]["buckets"]] for scope in SCOPES}}
    def encode(value):
        if isinstance(value,D) and value.is_finite():return str(value)
        from datetime import datetime
        if isinstance(value,datetime):return stamp(value)
        raise TypeError("Invalid revision value")
    return hashlib.sha256(json.dumps(body,default=encode,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

def csv_rows(report):
    """Only fixed labels, ISO UTC and finite numeric quantities; no formulas."""
    stream=io.StringIO(newline="")
    writer=csv.writer(stream,lineterminator="\r\n")
    header=["method","source_signature","grid_scope","generator_scope","start_utc","end_utc",
            "state","covered_seconds","expected_seconds","channel","mean_kw",
            "covered_min_kw","covered_max_kw","positive_kwh","negative_kwh",
            "history_origin","snapshot_cutoff_utc"]
    writer.writerow(header)
    for scope in SCOPES:
        for b in report.get("scenarios",{}).get(scope,{}).get("buckets",[]):
            for ch in CHANNELS:
                c=b["channels"][ch]
                writer.writerow([METHOD,report.get("source_signature",""),scope,"master_only",
                    stamp(b["start"]),stamp(b["end"]),b["state"],b["covered_seconds"],b["expected_seconds"],ch,
                    c["mean_kw"],c["covered_min_kw"],c["covered_max_kw"],c["positive_kwh"],c["negative_kwh"],
                    b.get("history_origin","raw"),stamp(b.get("snapshot_cutoff_utc",report["source_cutoff_utc"])) if report.get("source_cutoff_utc") else ""])
    return stream.getvalue()
