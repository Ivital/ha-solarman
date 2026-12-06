"""Read-only, bounded four-channel history on common eight-stream coverage.

Each bucket's mean is published only for full coverage. Partial energy remains
explicitly scoped to covered segments; missing intervals never become zero.
"""
from bisect import bisect_left, bisect_right
from datetime import timedelta
from decimal import Decimal as D
from time import monotonic

from .energy_common_window import CHANNELS, KEYS, COVERAGE_METHOD, SIGNED_LOAD_DIAGNOSTIC_METHOD, estimate_window
from .energy_integral_audit import seconds, select_bindings, query_common_points
from .energy_period_rollup import source_signature

BUCKET_SECONDS=300
MAX_WINDOW=timedelta(hours=25)


def build_history(streams,lo,hi,*,signed_load_diagnostic=False):
    if not lo<hi<=lo+MAX_WINDOW:
        raise ValueError("Expected bounded common history window")
    if set(streams)!=set(KEYS):
        raise ValueError("Expected eight source streams")
    times={k:[t for t,v in streams[k]] for k in KEYS}
    if any(any(b<=a for a,b in zip(ts,ts[1:])) for ts in times.values()):
        raise ValueError("Duplicate or unordered source samples")
    buckets=[]
    covered=D(0)
    left=lo
    while left<hi:
        right=min(left+timedelta(seconds=BUCKET_SECONDS),hi)
        sliced={}
        for k,ts in times.items():
            i=max(0,bisect_right(ts,left)-1)
            j=min(len(ts),bisect_left(ts,right)+1)
            sliced[k]=streams[k][i:j]
        r=estimate_window(sliced,left,right,**({"signed_load_diagnostic":True} if signed_load_diagnostic else {}))
        duration=seconds(right-left)
        coverage=r["covered_seconds"]
        covered+=coverage
        complete=coverage==duration
        channels={}
        for ch in CHANNELS:
            item=r["net"][ch] if r["net"] is not None else None
            pos=item["positive_kwh"] if item is not None else None
            neg=item["negative_kwh"] if item is not None else None
            channels[ch]={"positive_kwh":pos,"negative_kwh":neg,
                          "mean_kw":(pos-neg)*3600/duration if complete else None}
        buckets.append({"start":left,"end":right,"covered_seconds":coverage,
                        "expected_seconds":duration,
                        "state":"full" if complete else "partial" if coverage else "missing",
                        "channels":channels})
        left=right
    duration=seconds(hi-lo)
    return {"state":"estimated" if covered else "unavailable",
            "method":SIGNED_LOAD_DIAGNOSTIC_METHOD if signed_load_diagnostic else COVERAGE_METHOD,
            "resolution":"common_bucket_mean","bucket_seconds":BUCKET_SECONDS,
            "first":lo,"last":hi,"covered_seconds":covered,
            "excluded_seconds":duration-covered,"coverage_pct":covered*100/duration,
            "aggregation_verified":False,"physical_loss_verified":False,
            "estimated":True,"grid_source":"native_grid_report","buckets":buckets,
            **({"diagnostic_only":True} if signed_load_diagnostic else {})}


def load_history(open_db,devices,lo,hi):
    if not lo<hi<=lo+MAX_WINDOW:
        raise ValueError("Expected bounded common history window")
    started=monotonic()
    db=open_db()
    calls=0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            nonlocal calls
            remaining=8-(monotonic()-started)
            if remaining<=0:
                raise TimeoutError("Common history budget exceeded")
            if not sql.startswith("SELECT "):
                raise ValueError("Expected SELECT")
            limit=min(1500,max(1,int(remaining*1000)))
            calls+=1
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(limit)+") */ "+sql[7:],args)
                return list(cur.fetchall())
        now=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi=min(hi,now)
        if hi<=lo:
            return {"state":"unavailable","reason":"future_or_empty_window","buckets":[],
                    "estimated":True,"aggregation_verified":False,"physical_loss_verified":False}
        selected=select_bindings(query,devices,common_only=True)
        provenance=[{"device_id":did,"channel":ch,"field_key":b["field_key"],
                     "mapping_revision":b["mapping_revision"]}
                    for (did,ch),b in sorted(selected.items())]
        signature=source_signature(devices,provenance)
        streams={k:query_common_points(query,b,lo,hi,now)
                 for k,b in selected.items()}
        result=build_history(streams,lo,hi)
        result.update(source_signature=signature,source_cutoff_utc=now,
                      streams=[{**s,"rows":len(streams[s["device_id"],s["channel"]])} for s in provenance],
                      performance={"select_calls":calls,"elapsed_ms":round((monotonic()-started)*1000,2)})
        if monotonic()-started>8:
            raise TimeoutError("Common history budget exceeded")
        return result
    finally:
        try:
            db.rollback()
        finally:
            db.close()
