"""Bounded read-only classification of observed archive gaps, never repair.

Absence of an archived poll cannot distinguish non-polling from failed
persistence. A verified batch is an observation, not continuous coverage.
"""
import re
from collections import Counter,defaultdict
from datetime import timedelta
from .paired_snapshot import UID,batch_layout,physical_pair,MAX_PAIR_SKEW,MAX_BATCH_SKEW
from .energy_integral_audit import seconds

MAX_WINDOW=timedelta(minutes=10)
MAX_POLLS=1024
MAX_SUPPORT_GAP=30

TRANSPORT_ERROR = re.compile(
    r"TCP_(CONNECT|SEND|RECEIVE)_(TIMEOUT|ECONNRESET|ECONNREFUSED|ECONNABORTED|"
    r"EPIPE|ENOTCONN|ENETUNREACH|EHOSTUNREACH|ENETDOWN|ETIMEDOUT|ConnectionError)")

REASONS={
    "archived_poll_failed":"archived_poll_failed",
    "stale_or_invalid_time":"time_alignment_rejected",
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

def poll_details(query, batches):
    """Fetch even failed attempts and frames just outside the discovery window by exact UID."""
    uids = []
    for batch in sorted(set(batches)):
        layout = batch_layout(batch)
        if not layout:
            raise ValueError("Invalid batch key")
        uids.extend(f"{batch}_{i:02d}" for i in range(1, len(layout[1])+1))
    if len(uids) > MAX_POLLS:
        raise ValueError("Poll budget exceeded")
    if not uids:
        return []
    sql = ("SELECT p.id AS poll_id,p.poll_uid,p.device_id,p.status,p.quality,p.request_count,"
           "p.response_count,p.exception_count,fp.poll_id AS fingerprint_poll_id,"
           "f.id AS frame_id,f.captured_at_utc,f.status AS frame_status,f.error_code,f.exception_code "
           "FROM rakurs_modbus_poll_runs p "
           "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
           "LEFT JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
           "WHERE p.device_id IN (1,2) AND p.poll_uid IN (" + ",".join(["%s"]*len(uids)) + ") "
           "ORDER BY p.poll_uid LIMIT %s")
    rows = query(sql, (*uids, len(uids)+1))
    found = {r["poll_uid"] for r in rows}
    if len(found) != len(rows) or not found.issubset(uids):
        raise ValueError("Unexpected or duplicate archived frame")
    return rows


def failure_code(p):
    """Only disclose enumerated collector classifications, never untrusted error text."""
    if p.get("frame_status") == "exception":
        return "modbus_exception"
    code = p.get("error_code")
    if isinstance(code, str) and TRANSPORT_ERROR.fullmatch(code):
        return code
    if p.get("frame_status") == "timeout":
        return "timeout"
    if p.get("frame_status") == "error":
        return "frame_error"
    if (p["status"] != "complete" or p["quality"] != "good" or p["request_count"] != 1
            or p["response_count"] != 1 or p["exception_count"] != 0):
        return "poll_incomplete"
    if p["fingerprint_poll_id"] != p["poll_id"]:
        return "fingerprint_missing"
    if not p.get("frame_id") or p.get("captured_at_utc") is None:
        return "frame_missing"
    if p.get("frame_status") != "ok":
        return "frame_rejected"
    return None


def diagnostics(batch, polls):
    """Report timing on actual request timestamps, independently of completeness or decode."""
    spans, order = batch_layout(batch)
    indexed = {int(p["poll_uid"][-2:]): p for p in polls}
    missing, failures, stamps = [], [], {}
    for n, (slot, address, _) in enumerate(order, 1):
        p = indexed.get(n)
        if p is None:
            missing.append(n)
            continue
        code = failure_code(p) if p["device_id"] == slot else "wrong_slot"
        if code:
            failures.append(dict(sequence=n, slot=slot, address=address, reason=code,
                                 poll_id=p["poll_id"], frame_id=p.get("frame_id"),
                                 at=p.get("captured_at_utc")))
        if p.get("captured_at_utc") is not None:
            stamps[n] = p["captured_at_utc"]
    pairs = []
    for i, (address, _) in enumerate(spans):
        a, b = stamps.get(2*i+1), stamps.get(2*i+2)
        if a is None or b is None:
            continue
        delta = (b-a).total_seconds()
        state = "reversed" if delta < 0 else "late" if delta > MAX_PAIR_SKEW else "within_limit"
        pairs.append(dict(address=address, seconds=delta, state=state))
    times = list(stamps.values())
    span = (max(times)-min(times)).total_seconds() if times else None
    return dict(missing_sequences=missing, failures=failures, pairs=pairs,
                out_of_order=times != sorted(times), observed_span_seconds=span,
                span_exceeded=span is not None and span > MAX_BATCH_SKEW)


def classify(point,polls,info=None):
    state=point["state"]
    if state=="boundary_incomplete":return "window_boundary"
    if any(p["status"]!="complete" or p["quality"]!="good" or
           p["response_count"]!=1 or p["request_count"]!=1 or
           p["exception_count"]!=0 for p in polls):
        return "archived_poll_failed"
    if any(not p["fingerprint_poll_id"] for p in polls):
        return "fingerprint_missing"
    if state=="available":
        if not polls:
            return "poll_not_observed_or_not_persisted"
        if info is None:
            info=diagnostics(point["batch_id"],polls)
        if info["failures"] or info["missing_sequences"]:
            return "frame_missing_or_rejected"
        if info["out_of_order"] or info["span_exceeded"] or any(
                v["state"]!="within_limit" for v in info["pairs"]):
            return "time_alignment_rejected"
        return "verified_batch"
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
        info=diagnostics(batch,related) if related else {}
        rows.append({"batch_id":batch,"at":p["at"],"last_at":p.get("last_at"),
            "reason":classify(p,related,info),"state":p["state"],
            "poll_ids":[r["poll_id"] for r in related],
            "frame_ids":p.get("frame_ids") or [r["frame_id"] for r in related if r.get("frame_id")],
            **info})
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
        "pair_limit_seconds":MAX_PAIR_SKEW,"batch_limit_seconds":MAX_BATCH_SKEW,
        "failure_counts":dict(Counter(f["reason"] for r in rows for f in r.get("failures",[]))),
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
        polls=poll_details(query,[p["batch_id"] for p in report["points"]])
        if {p["batch_id"] for p in report["points"]}!={r["poll_uid"][:-3] for r in polls}:
            raise ValueError("Missing discovered polls")
        result=summarize(report["points"],polls,lo,hi)
        if monotonic()-start>8:raise TimeoutError("Archive diagnostics budget")
        return dict(result,source_cutoff_utc=cutoff)
    finally:
        try:db.rollback()
        finally:db.close()


# One FC03 power request per commissioned inverter per wide cycle. This is
# a transport journal, not a replay of the retained response bytes or energy.
CHANNEL_GAP = timedelta(seconds=45)
CHANNEL_ROWS = 4096
CHANNEL_SQL = """SELECT /*+ MAX_EXECUTION_TIME(1800) */
    p.id AS poll_id,p.poll_uid,p.observed_at_utc,p.device_id,p.slave_id,p.status,p.quality,
    p.request_count,p.response_count,p.exception_count,p.ingest_source,p.transport,
    fp.poll_id AS fingerprint_poll_id,f.id AS frame_id,f.captured_at_utc,
    f.function_code,f.start_address,f.requested_count,f.status AS frame_status,f.error_code
    FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time)
    LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
    LEFT JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id AND f.sequence_no=1
    WHERE p.device_id=%s AND p.observed_at_utc >= %s AND p.observed_at_utc < %s
    AND LEFT(p.poll_uid,6)='v100p_' AND RIGHT(p.poll_uid,3) IN ('_01','_02')
    ORDER BY p.observed_at_utc,p.id LIMIT %s"""


def channel_rows(query, slot, lo, hi):
    while lo < hi:
        end = min(hi, lo + timedelta(hours=4))
        rows = query(CHANNEL_SQL, (slot,lo,end,CHANNEL_ROWS+1))
        if len(rows) > CHANNEL_ROWS:
            raise ValueError("Channel query overflow")
        yield from rows
        lo = end


def channel_summary(slot, rows, lo, hi):
    """A run ends on an evidenced successful request, never on elapsed time alone."""
    accepted, incidents, counts, seen = {}, [], Counter(), set()
    previous, last_ok, pending = None, None, None
    long_gaps = 0
    largest = 0
    for row in rows:
        at, uid = row["observed_at_utc"], row["poll_uid"]
        if (not lo <= at < hi or (previous and at < previous) or not UID.fullmatch(uid)
                or not uid.startswith("v100p_") or uid in seen or row["device_id"] != slot):
            raise ValueError("Inconsistent channel sequence")
        previous = at
        seen.add(uid)
        code = failure_code(row)
        if (uid[-2:] != f"{slot:02d}" or row["slave_id"] != slot or
                row["ingest_source"] != "rakurs_full_scan" or row["transport"] not in ("gateway","modbus-tcp")):
            code = "invalid_source"
        elif row["frame_id"] and (row["captured_at_utc"] != at or
                (row["function_code"],row["start_address"],row["requested_count"]) != (3,584,125)):
            code = "invalid_frame"
        if code:
            counts[code] += 1
            if pending is None or at - pending["last"] > CHANNEL_GAP:
                pending = dict(slot=slot, start=at, last=at, next_success=None,
                               first_uid=uid, first_poll_id=row["poll_id"], first_frame_id=row["frame_id"],
                               attempts=0, reasons={}, state="unconfirmed")
                incidents.append(pending)
            pending["last"] = at
            pending["attempts"] += 1
            pending["reasons"][code] = pending["reasons"].get(code,0)+1
            continue
        accepted[uid[:-3]] = at
        if pending:
            pending.update(next_success=at, state="success_observed")
            pending = None
        if last_ok and at-last_ok > CHANNEL_GAP:
            long_gaps += 1
            largest = max(largest,(at-last_ok).total_seconds())
        last_ok = at
    return (dict(slot=slot, observed=len(seen), accepted=len(accepted), rejected=sum(counts.values()),
                 codes=dict(counts), runs=len(incidents), last_success=last_ok,
                 gaps_gt_45s=long_gaps, longest_gap_s=largest or None),
            accepted, incidents)


def channel_day(db, devices, day):
    """Single consistent snapshot of the requested Kyiv day, clipped to MySQL UTC."""
    from datetime import datetime, time, timezone
    from time import monotonic
    from zoneinfo import ZoneInfo
    if physical_pair(devices) is None:
        raise ValueError("Unverified pair")
    started = monotonic()
    def midnight(d):
        return datetime.combine(d,time.min,ZoneInfo("Europe/Kyiv")).astimezone(timezone.utc).replace(tzinfo=None)
    lo, end = midnight(day), midnight(day+timedelta(days=1))
    try:
        with db.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            hi = min(end,cur.fetchone()["utc"])
            if hi <= lo:
                return {"state":"future","day":day.isoformat()}
            def query(sql,args):
                if monotonic()-started > 8:
                    raise TimeoutError("Channel history budget")
                cur.execute(sql,args)
                return list(cur.fetchall())
            slots, accepted, incidents = [], {}, []
            for slot in (1,2):
                summary, accepted[slot], runs = channel_summary(slot,channel_rows(query,slot,lo,hi),lo,hi)
                slots.append(summary)
                incidents.extend(runs)
        a,b = accepted[1],accepted[2]
        common = a.keys() & b.keys()
        late = [(b[k]-a[k]).total_seconds() for k in common]
        timing = dict(common=len(common),only_1=len(a)-len(common),only_2=len(b)-len(common),
                      late=sum(t>MAX_PAIR_SKEW for t in late), reversed=sum(t<0 for t in late),
                      max_abs_s=max(map(abs,late),default=None),limit_s=MAX_PAIR_SKEW)
        incidents.sort(key=lambda x:(x["start"],x["first_poll_id"]),reverse=True)
        if monotonic()-started > 10 or len(incidents)>2000:
            raise ValueError("Channel history budget exceeded")
        return dict(state="available" if any(s["observed"] for s in slots) else "empty",
                    day=day.isoformat(),start=lo,end=hi,complete_day=hi==end,slots=slots,
                    scope="wide_power_poll_metadata_v1",incidents=incidents,pair=timing,
                    wire_replayed=False,physical_verified=False)
    finally:
        db.rollback()
