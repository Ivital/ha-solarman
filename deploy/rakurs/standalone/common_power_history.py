"""Read-only, bounded four-channel history on common eight-stream coverage.

Each bucket's mean is published only for full coverage. Partial energy remains
explicitly scoped to covered segments; missing intervals never become zero.
"""
from bisect import bisect_left, bisect_right
from datetime import timedelta
from decimal import Decimal as D
from time import monotonic
import hashlib
import json

from .energy_common_window import CHANNELS, KEYS, COVERAGE_METHOD, estimate_window
from .energy_integral_audit import seconds, select_bindings, query_common_points, integrate
from .energy_period_rollup import source_signature
from .verified_decode import approved_mapping_revisions

BUCKET_SECONDS=300
# Optional one-minute UTC grid for windows of at most 24 h (V7 overview chart).
MINUTE_BUCKET_SECONDS=60
HISTORY_GRIDS={BUCKET_SECONDS:"utc5_clipped_v1",MINUTE_BUCKET_SECONDS:"utc1_clipped_v1"}
MAX_WINDOW=timedelta(hours=25)
BRANCH_HISTORY_VERSION="common_signed_mean_v1"
GEN_HISTORY_VERSION="verified_master_full_interval_v1"
BRANCH_CHANNELS=tuple(ch+str(did) for ch in ("load","battery","grid") for did in (1,2))
OFFICE_LOAD_CONTRACT="office_load_two_branch_v1"


def office_load_window(streams,left,right):
    """B16. Office load needs only the two inverters' Load Consumption streams, each fully
    integrated over the same interval; a missing PV, battery or grid stream does not hide it.
    The eight-stream balance contract is unchanged and still governs channels["load"]."""
    duration=seconds(right-left)
    total=D(0)
    for did in (1,2):
        area=integrate(streams.get((did,"load"),[]),left,right,nonnegative=True)
        if area is None:
            return {"contract":OFFICE_LOAD_CONTRACT,"state":"missing","mean_kw":None}
        total+=area["positive"]-area["negative"]
    return {"contract":OFFICE_LOAD_CONTRACT,"state":"full","mean_kw":(total*3600/duration).quantize(D("0.000000001"))}


def aligned_source_signature(power_signature, selected, soc_bindings, generator_binding):
    """Cache identity includes every approved source revision, not just its base.

    The canonical power signature remains unchanged for persisted energy
    rollups. Aligned graph buckets must be recalculated when approvals change.
    """
    def revisions(bindings):
        return [[key, b["field_key"], b["signal_id"], sorted(approved_mapping_revisions(b))]
                for key,b in sorted(bindings.items())]
    return hashlib.sha256(json.dumps(
        ["aligned-v4-approved-revisions", power_signature, revisions(selected),
         revisions(soc_bindings), revisions({1:generator_binding}) if generator_binding else []],
        sort_keys=True,separators=(",",":")).encode()).hexdigest()


def build_history(streams,lo,hi,*,soc_streams=None,generator_stream=None,utc_grid=False,bucket_seconds=BUCKET_SECONDS):
    if not lo<hi<=lo+MAX_WINDOW:
        raise ValueError("Expected bounded common history window")
    if bucket_seconds not in HISTORY_GRIDS or (bucket_seconds!=BUCKET_SECONDS and not utc_grid):
        raise ValueError("Unsupported common history bucket")
    if set(streams)!=set(KEYS):
        raise ValueError("Expected eight source streams")
    times={k:[t for t,v in streams[k]] for k in KEYS}
    if any(any(b<=a for a,b in zip(ts,ts[1:])) for ts in times.values()):
        raise ValueError("Duplicate or unordered source samples")
    aligned=soc_streams is not None
    soc_times={did:[t for t,v in points] for did,points in (soc_streams or {}).items()}
    if any(any(b<=a for a,b in zip(ts,ts[1:])) for ts in soc_times.values()):
        raise ValueError('Duplicate or unordered SOC evidence')
    gen_times=[t for t,_ in generator_stream] if generator_stream is not None else []
    if any(b<=a for a,b in zip(gen_times,gen_times[1:])):
        raise ValueError("Duplicate or unordered GEN evidence")
    buckets=[]
    covered=D(0)
    left=lo
    while left<hi:
        # UTC-aligned edges are independent of cache availability. Keep
        # operator-selected endpoints exact, including fractional seconds.
        boundary=(left.replace(minute=(left.minute//5)*5,second=0,microsecond=0) if bucket_seconds==BUCKET_SECONDS
                  else left.replace(second=0,microsecond=0)) if utc_grid else left
        right=min(boundary+timedelta(seconds=bucket_seconds),hi)
        sliced={}
        for k,ts in times.items():
            i=max(0,bisect_right(ts,left)-1)
            j=min(len(ts),bisect_left(ts,right)+1)
            sliced[k]=streams[k][i:j]
        r=estimate_window(sliced,left,right)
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
        bucket={"start":left,"end":right,"covered_seconds":coverage,
                        "expected_seconds":duration,
                        "state":"full" if complete else "partial" if coverage else "missing",
                        "channels":channels,"office_load":office_load_window(sliced,left,right)}
        if aligned:
            # Branch means use the same coverage as the combined power.
            # SOC has independent coverage but the identical time axis.
            values={}
            for did in (1,2):
                item=r["branches"][str(did)]["pv"] if complete else None
                values["pv"+str(did)]=(item["positive_kwh"]-item["negative_kwh"])*3600/duration if item is not None else None
                ts=soc_times.get(did,[])
                i=max(0,bisect_right(ts,left)-1)
                j=min(len(ts),bisect_left(ts,right)+1)
                points=soc_streams.get(did,[])[i:j]
                area=integrate(points,left,right,nonnegative=True) if points and all(v.is_finite() and 0<=v<=100 for _,v in points) else None
                values["soc" if did==1 else "soc-other"]=(area["positive"]-area["negative"])*3600/duration if area is not None else None
            bucket["aligned_values"]={k:v.quantize(D("0.000000001")) if v is not None else None for k,v in values.items()}
            # Preserve signed means for each actual inverter report on the
            # same complete eight-stream coverage, not an allocated total.
            branch_values={}
            for ch in ("load","battery","grid"):
                for did in (1,2):
                    item=r["branches"][str(did)][ch] if complete else None
                    branch_values[ch+str(did)]=((item["positive_kwh"]-item["negative_kwh"])*3600/duration).quantize(D("0.000000001")) if item is not None else None
            bucket["branch_values"]=branch_values
        if generator_stream is not None:
            # Full GEN support on the SAME interval as the four common powers.
            # No substitution of an absent measurement, no SLAVE sum, and no
            # implication that the legacy four-channel energy model includes GEN.
            i=max(0,bisect_right(gen_times,left)-1)
            j=min(len(gen_times),bisect_left(gen_times,right)+1)
            points=generator_stream[i:j]
            area=integrate(points,left,right) if complete and points and all(v.is_finite() and abs(v)<=120 for _,v in points) else None
            bucket["generator_mean_kw"]=(area["positive"]-area["negative"])*3600/duration if area is not None else None
        buckets.append(bucket)
        left=right
    duration=seconds(hi-lo)
    return {"state":"estimated" if covered else "unavailable",
            "method":COVERAGE_METHOD,
            "resolution":"common_bucket_mean","bucket_seconds":bucket_seconds,
            "first":lo,"last":hi,"covered_seconds":covered,
            "excluded_seconds":duration-covered,"coverage_pct":covered*100/duration,
            "aggregation_verified":False,"physical_loss_verified":False,
            "estimated":True,"grid_source":"native_grid_report","buckets":buckets,
            **({"history_grid":HISTORY_GRIDS[bucket_seconds]} if utc_grid else {}),
            **({"branch_history":BRANCH_HISTORY_VERSION,"branch_channels":list(BRANCH_CHANNELS)} if aligned else {}),
            **({"generator_history":GEN_HISTORY_VERSION,"generator_source":"master_only"} if generator_stream is not None else {})}


def load_history(open_db,devices,lo,hi,*,aligned=False,utc_grid=False,bucket_seconds=BUCKET_SECONDS):
    if not lo<hi<=lo+MAX_WINDOW:
        raise ValueError("Expected bounded common history window")
    if bucket_seconds not in HISTORY_GRIDS or (bucket_seconds!=BUCKET_SECONDS and not (aligned and utc_grid)):
        raise ValueError("Unsupported common history bucket")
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
        power_signature=signature
        soc_bindings={}
        generator_binding=None
        if aligned:
            from .paired_snapshot import physical_pair
            pair=physical_pair(devices)
            for b in query(
                "SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,"
                "b.rule_json,b.start_address,b.word_count,b.function_code,"
                "b.identity_words_json,b.identity_variants_json,b.serial_number AS source_serial,f.field_key,f.unit "
                "FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id "
                "AND d.serial_number=b.serial_number JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "WHERE b.enabled=1 AND b.function_code=3 AND b.device_id IN (1,2) "
                "AND f.field_key=%s AND f.unit=%s ORDER BY b.device_id",
                ("p3_0155","%")):
                did=b["device_id"]
                if did not in pair or did in soc_bindings or b["source_serial"]!=pair[did]["serial_number"] or not b["mapping_revision"]:
                    raise ValueError("Invalid SOC mapping")
                soc_bindings[did]=b
            # Use the same read-only MySQL snapshot and commissioned field as V2.
            gen_bindings=query(
                "SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,"
                "b.start_address,b.word_count,b.function_code,b.identity_words_json,b.identity_variants_json,"
                "b.serial_number AS source_serial,f.field_key,f.unit "
                "FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id "
                "AND d.serial_number=b.serial_number JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "WHERE b.enabled=1 AND b.function_code=3 AND b.device_id=1 AND f.field_key=%s AND f.unit=%s",
                ("p3_0219","W"))
            if len(gen_bindings)==1:
                candidate=gen_bindings[0]
                if (candidate["device_id"]==1 and candidate["source_serial"]==pair[1]["serial_number"]
                        and candidate["mapping_revision"] and candidate["field_key"]=="p3_0219" and candidate["unit"]=="W"):
                    generator_binding=candidate
            signature=aligned_source_signature(power_signature,selected,soc_bindings,generator_binding)
        # B15: invalid quality, a non-approved revision or a missing frame/poll/fingerprint is an
        # explicit NaN barrier, never silently joined away before integrating (as for GEN).
        streams={k:query_common_points(query,b,lo,hi,now,strict_span=True)
                 for k,b in selected.items()}
        soc_streams={did:query_common_points(query,b,lo,hi,now,strict_span=True) for did,b in soc_bindings.items()} if aligned else None
        generator_stream=(query_common_points(query,generator_binding,lo,hi,now,strict_span=True) if generator_binding else []) if aligned else None
        result=build_history(streams,lo,hi,soc_streams=soc_streams,generator_stream=generator_stream,utc_grid=utc_grid,bucket_seconds=bucket_seconds)
        if aligned:
            result.update(aligned_axis="interval_midpoint_utc_v1",soc_method="bounded_interval_mean",
                          aligned_channels=["pv1","pv2","pv","load","battery","grid","soc","soc-other"],
                          soc_sources=[{"device_id":did,"field_key":b["field_key"],"mapping_revision":b["mapping_revision"],
                                        "rows":len(soc_streams[did])} for did,b in sorted(soc_bindings.items())])
        if aligned:
            result["generator_mapping_state"]="verified_binding" if generator_binding else "missing_or_ambiguous_binding"
            result["power_source_signature"]=power_signature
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
