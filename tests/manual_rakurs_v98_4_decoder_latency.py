"""Read-only, equal-duration pre/post comparison of archived paired cycles.
Insertion timestamps are lower bounds on commit visibility; request-start
timestamps do not certify simultaneous physical measurement.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median
from time import monotonic
import argparse
import json
import re

from standalone.app import open_db
from standalone.paired_snapshot import ORDER, MAX_PAIR_SKEW, MAX_BATCH_SKEW

# Exclude the deploy transition, including the first backlog drain.
PRE_END=datetime(2026,12,6,23,50,0)
POST_START=datetime(2026,12,6,23,50,45)
KEYS={"p3_0156":587,"p3_0184":604,"p3_0220":604,"p3_0211":650}

def emit(label,obj):
    print(label,json.dumps(obj,default=str,ensure_ascii=False),flush=True)

def stats(values):
    v=sorted(values)
    if not v:return None
    return {"n":len(v),"min":round(v[0],6),"median":round(median(v),6),
            "p95":round(v[(95*len(v)+99)//100-1],6),"max":round(v[-1],6)}

def summarize(cur,label,lo,hi):
    cur.execute(
        "SELECT p.poll_uid,p.device_id,p.quality,p.ingest_source,"
        "f.id AS frame_id,f.captured_at_utc,f.start_address,f.requested_count,f.function_code,f.status,"
        "fp.created_at_utc AS fingerprint_at "
        "FROM rakurs_modbus_poll_runs p "
        "JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE p.observed_at_utc BETWEEN %s AND %s AND LEFT(p.poll_uid,5)='v96p_' "
        "ORDER BY p.observed_at_utc,p.id LIMIT 1001",
        (lo-timedelta(seconds=15),hi+timedelta(seconds=15)))
    rows=list(cur.fetchall())
    assert len(rows)<=1000,"frame limit"
    groups=defaultdict(list)
    for r in rows:
        if re.fullmatch(r"v96p_[0-9a-f]{32}_0[1-8]",r["poll_uid"]):
            groups[r["poll_uid"].rsplit("_",1)[0]].append(r)
    states=Counter()
    spans=[]
    pair_skews=[]
    gaps=[]
    fingerprint_lags=[]
    complete=[]
    for batch,frames in groups.items():
        frames.sort(key=lambda f:f["poll_uid"])
        if not lo<=frames[0]["captured_at_utc"]<hi:continue
        if len(frames)!=8 or [f["poll_uid"] for f in frames]!=[f"{batch}_{i:02d}" for i in range(1,9)]:
            states["incomplete"]+=1
            continue
        if [(f["device_id"],f["start_address"],f["requested_count"]) for f in frames]!=list(ORDER):
            states["layout_mismatch"]+=1
            continue
        if any(f["status"]!="ok" or f["quality"]!="good" or f["function_code"]!=3 or
               f["ingest_source"]!="rakurs_full_scan" or f["fingerprint_at"] is None for f in frames):
            states["bad_frame"]+=1
            continue
        ts=[f["captured_at_utc"] for f in frames]
        if ts!=sorted(ts):
            states["nonmonotone"]+=1
            continue
        span=(ts[-1]-ts[0]).total_seconds()
        skew=max((ts[i+1]-ts[i]).total_seconds() for i in (0,2,4,6))
        spans.append(span);pair_skews.append(skew)
        gaps.append((ts[6]-ts[5]).total_seconds())
        aligned=span<=MAX_BATCH_SKEW and skew<=MAX_PAIR_SKEW and (ts[2]-ts[0]).total_seconds()<=5
        states["timing_aligned" if aligned else "unaligned"]+=1
        complete.append((batch,frames))
        fingerprint_lags.extend((f["fingerprint_at"]-f["captured_at_utc"]).total_seconds() for f in frames)
    ids=[f["frame_id"] for _,frames in complete for f in frames]
    evidence=defaultdict(list)
    for off in range(0,len(ids),64):
        chunk=ids[off:off+64]
        marks=",".join(["%s"]*len(chunk))
        cur.execute(
            "SELECT e.frame_id,e.device_id,f.field_key,s.observed_at_utc,s.received_at_utc "
            "FROM rakurs_decoded_evidence e "
            "JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id "
            "AND b.enabled=1 AND b.mapping_revision=e.mapping_revision AND b.signal_id <=> e.signal_id "
            "JOIN rakurs_modbus_fields f ON f.id=e.field_id "
            "JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id AND s.field_id=e.field_id "
            "AND s.observed_at_utc=e.observed_at_utc "
            "WHERE e.frame_id IN ("+marks+") AND s.quality='good' "
            "AND s.ingest_source='rakurs_verified_decoder' LIMIT 8193",tuple(chunk))
        found=list(cur.fetchall())
        assert len(found)<=8192,"evidence limit"
        for e in found:evidence[e["frame_id"]].append(e)
    field_lags=[];frame_lags=[];balance_lags=[];after_last_lags=[]
    readiness=Counter()
    negatives=0
    for batch,frames in complete:
        required={}
        duplicate=False
        for f in frames:
            valid=[e for e in evidence[f["frame_id"]] if e["device_id"]==f["device_id"] and
                   e["observed_at_utc"]==f["captured_at_utc"]]
            lags=[(e["received_at_utc"]-e["observed_at_utc"]).total_seconds() for e in valid]
            field_lags.extend(lags)
            negatives+=sum(x<0 for x in lags)
            if lags:frame_lags.append(max(lags))
            for e in valid:
                key=e["field_key"]
                if KEYS.get(key)==f["start_address"]:
                    k=(e["device_id"],key)
                    if k in required:duplicate=True
                    required[k]=e["received_at_utc"]
        expected={(d,k) for d in (1,2) for k in KEYS}
        if duplicate or set(required)!=expected:
            readiness["missing_or_duplicate_balance_evidence"]+=1
            continue
        end=max(required.values())
        readiness["all_8_balance_fields_inserted"]+=1
        balance_lags.append((end-frames[0]["captured_at_utc"]).total_seconds())
        after_last_lags.append((end-frames[-1]["captured_at_utc"]).total_seconds())
    result={"label":label,"start_utc":lo,"end_utc":hi,"duration_s":(hi-lo).total_seconds(),
            "states":dict(states),"readiness":dict(readiness),"negative_field_lags":negatives,
            "batch_span_s":stats(spans),"max_pair_skew_s":stats(pair_skews),"gap_6_7_s":stats(gaps),
            "request_to_fingerprint_insert_s":stats(fingerprint_lags),
            "field_insert_lag_s":stats(field_lags),"last_field_per_frame_lag_s":stats(frame_lags),
            "balance_8_fields_from_first_request_s":stats(balance_lags),
            "balance_8_fields_from_last_request_s":stats(after_last_lags)}
    emit("DECODER_LATENCY_WINDOW",result)
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pre-end-utc",type=datetime.fromisoformat,default=PRE_END)
    parser.add_argument("--post-start-utc",type=datetime.fromisoformat,default=POST_START)
    args=parser.parse_args()
    pre_end,post_start=args.pre_end_utc,args.post_start_utc
    if pre_end.tzinfo is not None or post_start.tzinfo is not None or pre_end>=post_start:
        parser.error("Use naive UTC timestamps with pre-end before post-start")
    started=monotonic()
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=2500")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS now")
            hi=cur.fetchone()["now"]-timedelta(seconds=30)
            seconds=min(300,int((hi-post_start).total_seconds()))
            if seconds<60:
                emit("LATENCY_COMPARISON",{"state":"insufficient_post_deploy_history","eligible_seconds":max(0,seconds)})
                return
            duration=timedelta(seconds=seconds)
            a=summarize(cur,"before",pre_end-duration,pre_end)
            b=summarize(cur,"after",hi-duration,hi)
            comparisons={}
            for k in ("batch_span_s","field_insert_lag_s","last_field_per_frame_lag_s",
                      "balance_8_fields_from_first_request_s","balance_8_fields_from_last_request_s"):
                x,y=a[k],b[k]
                if x and y and x["median"]>0:
                    comparisons[k]={"before":x["median"],"after":y["median"],
                        "median_reduction_percent":round(100*(1-y["median"]/x["median"]),2),
                        "p95_before":x["p95"],"p95_after":y["p95"]}
            enough=min(a["readiness"].get("all_8_balance_fields_inserted",0),
                       b["readiness"].get("all_8_balance_fields_inserted",0))>=10
            emit("LATENCY_COMPARISON",{"state":"descriptive_comparison" if enough else "limited_sample",
                "matched_window_seconds":seconds,"metrics":comparisons,
                "elapsed_seconds":round(monotonic()-started,3)})
            print("DECODER_LATENCY_AUDIT=COMPLETE",flush=True)
    finally:
        try:db.rollback()
        finally:db.close()

if __name__=="__main__":main()
