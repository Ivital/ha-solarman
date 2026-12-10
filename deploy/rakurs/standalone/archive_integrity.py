"""Bounded read-only classification of observed archive gaps, never repair.

Absence of an archived poll cannot distinguish non-polling from failed
persistence. A verified batch is an observation, not continuous coverage.
"""
from collections import Counter,defaultdict
from datetime import timedelta
from .paired_snapshot import UID,batch_layout,physical_pair
from .energy_integral_audit import seconds

MAX_WINDOW=timedelta(minutes=10)
MAX_POLLS=1024
MAX_SUPPORT_GAP=30

REASONS={
    "raw_coverage_mismatch":"raw_missing_or_mismatch",
    "wire_verification_failed":"raw_wire_rejected",
    "missing_core_evidence":"decode_missing_or_rejected",
    "missing_or_ambiguous_native_grid":"decode_mapping_missing_or_ambiguous",
    "invalid_power_evidence":"decoded_power_rejected",
    "invalid_soc":"decoded_soc_rejected",
    "duplicate_field_evidence":"duplicate_evidence",
    "unaligned_batch":"time_alignment_rejected",
    "boundary_incomplete":"window_boundary",
}

def classify(point,polls):
    state=point["state"]
    if state=="available":return "verified_batch"
    if state=="boundary_incomplete":return "window_boundary"
    if any(p["status"]!="complete" or p["quality"]!="good" or
           not p["response_count"] or p["response_count"]!=p["request_count"] or
           p["exception_count"]!=0 for p in polls):
        return "archived_poll_failed"
    if any(not p["fingerprint_poll_id"] for p in polls):
        return "fingerprint_missing"
    if state=="incomplete_batch":
        layout=batch_layout(point["batch_id"])
        if not layout:return "invalid_batch"
        expected={f'{point["batch_id"]}_{i:02d}' for i in range(1,len(layout[1])+1)}
        if expected!={p["poll_uid"] for p in polls}:
            return "poll_not_observed_or_not_persisted"
        return "frame_missing_or_rejected"
    return REASONS.get(state,"other_verification_rejected")

def summarize(points,polls,lo,hi):
    if not lo<hi<=lo+MAX_WINDOW:raise ValueError("Invalid diagnostic window")
    by_batch=defaultdict(list)
    for p in polls:
        uid=p["poll_uid"]
        if isinstance(uid,str) and UID.fullmatch(uid):
            by_batch[uid.rsplit("_",1)[0]].append(p)
    seen=set()
    rows=[]
    for p in sorted(points,key=lambda p:(p["at"] or lo,p["batch_id"])):
        batch=p["batch_id"]
        if batch in seen:raise ValueError("Duplicate batch")
        seen.add(batch)
        if p["at"] is None or not lo<=p["at"]<hi:continue
        related=by_batch.get(batch,[])
        rows.append({"batch_id":batch,"at":p["at"],"last_at":p.get("last_at"),
            "reason":classify(p,related),"state":p["state"],
            "poll_ids":[r["poll_id"] for r in related],
            "frame_ids":p.get("frame_ids",[])})
    counts=Counter(r["reason"] for r in rows)
    intervals=[]
    covered=0
    # Only adjacent verified observations with bounded distance support an
    # interval. Rejected observations interrupt even short intervals.
    def add(a,b,reason):
        if b<=a:return
        if intervals and intervals[-1]["end"]==a and intervals[-1]["reason"]==reason:
            intervals[-1]["end"]=b
            intervals[-1]["seconds"]+=seconds(b-a)
        else:
            intervals.append({"start":a,"end":b,"reason":reason,"seconds":seconds(b-a)})
    prev=None
    for r in rows:
        t=r["at"]
        if prev is None:
            add(lo,t,"no_observation_at_window_edge")
        elif t>prev["at"]:
            if prev["reason"]==r["reason"]=="verified_batch" and seconds(t-prev["at"])<=MAX_SUPPORT_GAP:
                covered+=seconds(t-prev["at"])
            else:
                reason=prev["reason"] if prev["reason"]!="verified_batch" else r["reason"]
                if reason=="verified_batch":reason="poll_not_observed_or_not_persisted"
                add(prev["at"],t,reason)
        prev=r
    add(prev["at"] if prev else lo,hi,"no_observation_at_window_edge" if prev else "poll_not_observed_or_not_persisted")
    elapsed=seconds(hi-lo)
    return {"state":"available" if rows else "no_observations",
        "method":"physical_batch_gap_diagnostics_v1","start":lo,"end":hi,
        "time_axis":"utc_half_open","elapsed_seconds":elapsed,
        "supported_observation_seconds":covered,"unsupported_seconds":elapsed-covered,
        "observation_support_pct":100*covered/elapsed,
        "support_gap_seconds":MAX_SUPPORT_GAP,"observed_batches":len(rows),
        "verified_batches":counts.get("verified_batch",0),"reason_counts":dict(counts),
        "gaps":intervals,"batches":rows,"aggregation_verified":False,
        "absence_does_not_prove_not_polled":True,"energy_coverage_claimed":False}

def load(open_db,devices,lo,hi):
    from time import monotonic
    from .paired_history import load_points
    if not lo<hi<=lo+MAX_WINDOW:raise ValueError("Invalid diagnostic window")
    if physical_pair(devices) is None:raise ValueError("Unverified pair")
    db=open_db()
    start=monotonic()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            left=8-(monotonic()-start)
            if left<=0:raise TimeoutError("Archive diagnostics budget")
            if not sql.startswith("SELECT "):raise ValueError("Expected SELECT")
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(left*1000))))+") */ "+sql[7:],args)
                return list(cur.fetchall())
        cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi=min(hi,cutoff)
        if hi<=lo:return {"state":"future","batches":[],"gaps":[]}
        report=load_points(query,devices,lo,hi)
        polls=query("SELECT p.id AS poll_id,p.poll_uid,p.status,p.quality,p.request_count,"
            "p.response_count,p.exception_count,fp.poll_id AS fingerprint_poll_id "
            "FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time) "
            "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
            "WHERE p.device_id IN (1,2) AND p.observed_at_utc >= %s AND p.observed_at_utc < %s "
            "AND (LEFT(p.poll_uid,5)='v96p_' OR LEFT(p.poll_uid,6)='v100p_') "
            "ORDER BY p.observed_at_utc,p.id LIMIT %s",(lo,hi,MAX_POLLS+1))
        if len(polls)>MAX_POLLS:raise ValueError("Poll budget exceeded")
        result=summarize(report["points"],polls,lo,hi)
        if monotonic()-start>8:raise TimeoutError("Archive diagnostics budget")
        return dict(result,source_cutoff_utc=cutoff)
    finally:
        try:db.rollback()
        finally:db.close()
