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


def channel_day(db, devices, day, *, battery=False, grid_slot=None, extended_slot=None):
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
            if extended_slot is not None:
                if extended_slot not in (1,2):
                    raise ValueError("Invalid extended slot")
                report = extended_day(query,extended_slot,lo,hi)
                if monotonic()-started>10:
                    raise TimeoutError("Extended history budget")
                return dict(report, day=day.isoformat(), start=lo, end=hi, complete_day=hi==end)
            if battery or grid_slot is not None:
                pair = physical_pair(devices)
                report = (battery_day(query, pair, lo, hi) if battery else
                          grid_day_records(query, pair[grid_slot], lo, hi))
                if monotonic()-started > 11:
                    raise TimeoutError("Daily frames budget")
                return dict(report, day=day.isoformat(), start=lo, end=hi, complete_day=hi==end)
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


# Key, selected FC03 words, unit, signed, scale. No signal fallback or latest values.
BRANCH_FIELDS = {
    "watts": ("p3_0156", (590,), "W", True, "1"),
    "amps": ("p3_0160", (591,594), "A", True, "0.01"),
}
MASTER_FIELDS = {
    "charge": ("p3_0115", (212,), "A", False, "1"),
    "discharge": ("p3_0116", (213,), "A", False, "1"),
    "volts": ("p3_0118", (215,), "V", False, "0.01"),
}


def day_bindings(query, device, fields):
    from decimal import Decimal
    from .verified_decode import binding_offsets, parse_json, rule_revision
    serial = device["serial_number"]
    keys = [v[0] for v in fields.values()]
    rows = query(
        "SELECT b.field_id,b.signal_id,b.start_address,b.word_count,b.mapping_revision,"
        "b.rule_json,b.identity_words_json,b.identity_variants_json,b.serial_number,b.function_code,k.field_key,k.unit "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields k ON k.id=b.field_id "
        "WHERE b.device_id=%s AND b.serial_number=%s AND b.enabled=1 AND b.function_code=3 "
        "AND k.field_key IN (" + ",".join(["%s"]*len(keys)) + ")",
        (device["id"], serial, *keys))
    bindings = {r["field_key"]:r for r in rows}
    if len(bindings) != len(rows):
        raise ValueError("Ambiguous daily binding")
    for key, addresses, unit, signed, scale in fields.values():
        if key not in bindings:
            continue
        b = bindings[key]
        rule = parse_json(b["rule_json"])
        revision = rule_revision(rule, parse_json(b["identity_words_json"]), serial,
                                 3, b["start_address"], b["word_count"])
        if (revision != b["mapping_revision"] or unit != b["unit"]
                or tuple(b["start_address"]+n for n in binding_offsets(b)) != addresses
                or rule["mode"] != ("sum_words" if key=="p3_0160" else "numeric")
                or (key=="p3_0211" and rule.get("word_order") != [1,0])
                or (signed is not None and rule["signed"] is not signed)
                or (signed is None and type(rule["signed"]) is not bool)
                or Decimal(str(rule["scale"])) != Decimal(scale)
                or Decimal(str(rule.get("offset",0))) != 0):
            raise ValueError("Unexpected daily mapping")
    return bindings


def day_frames(query, seq, bindings, lo, hi, *, fields=None):
    """Keep rejected requests in the denominator. One indexed point join per field."""
    slot, address, count = (1,210,8) if seq == 3 else (seq,584,125)
    if fields is None:
        fields = MASTER_FIELDS if seq == 3 else BRANCH_FIELDS
    from .verified_decode import revision_filter
    columns, joins, params = [], [], []
    for name, (key, *_) in fields.items():
        b = bindings.get(key)
        if not b:
            columns.append(f"NULL AS {name}")
            continue
        columns.append(f"s_{name}.value_decimal AS {name}")
        revision_sql,revisions=revision_filter(f"e_{name}.mapping_revision",b)
        joins.append(f"""
          LEFT JOIN rakurs_decoded_evidence e_{name} FORCE INDEX (PRIMARY)
            ON e_{name}.device_id=f.device_id AND e_{name}.field_id=%s
            AND e_{name}.observed_at_utc=f.captured_at_utc AND e_{name}.frame_id=f.id
            AND e_{name}.poll_id=p.id AND {revision_sql} AND e_{name}.signal_id <=> %s
          LEFT JOIN rakurs_modbus_field_samples s_{name} FORCE INDEX (PRIMARY)
            ON s_{name}.device_id=e_{name}.device_id AND s_{name}.field_id=e_{name}.field_id
            AND s_{name}.observed_at_utc=f.captured_at_utc AND s_{name}.quality='good'
            AND s_{name}.ingest_source='rakurs_verified_decoder'""")
        params.extend((b["field_id"], *revisions, b["signal_id"]))
    sql = f"""SELECT /*+ MAX_EXECUTION_TIME(1800) */ p.poll_uid,p.observed_at_utc,
        CASE WHEN p.status='complete' AND p.quality='good' AND p.ingest_source='rakurs_full_scan'
        AND p.transport IN ('gateway','modbus-tcp') AND p.slave_id=p.device_id
        AND p.request_count=1 AND p.response_count=1 AND p.exception_count=0
        AND fp.poll_id IS NOT NULL AND f.status='ok' AND f.function_code=3
        AND f.start_address=%s AND f.requested_count=%s AND f.captured_at_utc=p.observed_at_utc
        THEN f.id END AS frame_id,{','.join(columns)}
        FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time)
        LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
        LEFT JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id AND f.sequence_no=1
        {''.join(joins)}
        WHERE p.device_id=%s AND p.observed_at_utc >= %s AND p.observed_at_utc < %s
        AND LEFT(p.poll_uid,6)='v100p_' AND RIGHT(p.poll_uid,3)=%s
        ORDER BY p.observed_at_utc,p.id LIMIT %s"""
    result = {}
    suffix = f"_{seq:02d}"
    while lo < hi:
        end = min(hi,lo+timedelta(hours=4 if fields is GRID_DAY_FIELDS else 3))
        rows = query(sql,(address,count,*params,slot,lo,end,suffix,CHANNEL_ROWS+1))
        # A dense imported archive can exceed the existing row bound over
        # four hours. Retry the original two-hour window, never truncate.
        if len(rows)>CHANNEL_ROWS and fields is GRID_DAY_FIELDS and end-lo>timedelta(hours=2):
            end = lo+timedelta(hours=2)
            rows = query(sql,(address,count,*params,slot,lo,end,suffix,CHANNEL_ROWS+1))
        if len(rows)>CHANNEL_ROWS:
            raise ValueError("Daily frames overflow")
        for row in rows:
            uid = row["poll_uid"]
            if (not UID.fullmatch(uid) or not uid.startswith("v100p_") or not uid.endswith(suffix)
                    or uid[:-3] in result or not lo <= row["observed_at_utc"] < end):
                raise ValueError("Inconsistent daily cycle")
            result[uid[:-3]] = row
        lo = end
    return result


# Pair-anchor estimates use a bounded 45 s support interval. Rejected
# cycles and ambiguous timestamps are barriers, not zero measurements.
BATTERY_TIME_GAP = 45
SOC_BANDS = (0,20,40,60,80,100)
SOC_MIN_CYCLE_DEPTH = 5


def battery_time_statistics(timeline, lo, hi, names):
    """Linear time estimates at the later branch capture. No edge filling.

    A closed SOC excursion requires an observed return to the initial SOC,
    not an inferred crossing. The energy ratio is not a certified efficiency.
    """
    from decimal import Decimal as D
    from itertools import groupby
    from .energy_integral_audit import signed_area
    if not lo < hi <= lo + timedelta(hours=25):
        raise ValueError("Expected bounded battery day")
    names=tuple(names)
    rows=[]
    for stamp, items in groupby(sorted(timeline,key=lambda r:r[0]),key=lambda r:r[0]):
        values=[v for _,v in items]
        if lo <= stamp < hi:
            rows.append((stamp,values[0] if len(values)==1 else {}))
    expected=seconds(hi-lo)
    covered=dict.fromkeys(names,D(0))
    area=dict.fromkeys(names,D(0))
    bands=[D(0) for _ in range(5)]
    soc_covered=soc_area=max_rise=max_fall=D(0)
    direction=0
    run_start=anchor=anchor_at=low=high=None
    charge=discharge=D(0)
    cycles=[]
    crossings=0

    def reset():
        nonlocal direction,run_start,anchor,anchor_at,low,high,charge,discharge
        direction=0
        run_start=anchor=anchor_at=low=high=None
        charge=discharge=D(0)

    for (t,a),(u,b) in zip(rows,rows[1:]):
        dt=seconds(u-t)
        if not 0 < dt <= BATTERY_TIME_GAP:
            reset()
            continue
        for key in names:
            x,y=a.get(key),b.get(key)
            if x is not None and y is not None:
                covered[key]+=dt
                area[key]+=(D(x)+D(y))*dt/2
        x,y=a.get("soc"),b.get("soc")
        if x is None or y is None:
            reset()
            continue
        x,y=D(x),D(y)
        if not (x.is_finite() and y.is_finite() and 0<=x<=100 and 0<=y<=100):
            reset()
            continue
        soc_covered+=dt
        soc_area+=(x+y)*dt/2
        cuts=sorted({D(0),D(1)}|{(D(k)-x)/(y-x) for k in SOC_BANDS[1:-1]
                    if min(x,y)<k<max(x,y)})
        for left,right in zip(cuts,cuts[1:]):
            mid=x+(y-x)*(left+right)/2
            bands[min(4,int(mid//20))]+=dt*(right-left)

        step=1 if y>x else -1 if y<x else 0
        if run_start is None or step and direction and step!=direction:
            run_start=x
        if step:
            direction=step
            if step>0:
                max_rise=max(max_rise,y-run_start)
            else:
                max_fall=max(max_fall,run_start-y)

        p,q=a.get("net_w"),b.get("net_w")
        if p is None or q is None:
            anchor=anchor_at=low=high=None
            charge=discharge=D(0)
            continue
        if anchor is None:
            anchor=low=high=x
            anchor_at=t
            charge=discharge=D(0)
        pos,neg=signed_area(D(p)/1000,D(q)/1000,dt)
        discharge+=pos
        charge+=neg
        low,high=min(low,y),max(high,y)
        depth=max(high-anchor,anchor-low)
        if y==anchor:
            if depth>=SOC_MIN_CYCLE_DEPTH:
                cycles.append(dict(start=anchor_at,end=u,start_soc=anchor,end_soc=y,
                                   depth_pp=depth,charge_kwh=charge,discharge_kwh=discharge,
                                   discharge_to_charge_pct=100*discharge/charge if charge>0 and discharge>0 else None))
            anchor=low=high=y
            anchor_at=u
            charge=discharge=D(0)
        elif min(x,y)<anchor<max(x,y):
            crossings+=1
            anchor=low=high=y
            anchor_at=u
            charge=discharge=D(0)
    return dict(method="paired_cycle_linear_time_v1",anchor="later_branch_capture",
                expected_seconds=expected,max_gap_seconds=BATTERY_TIME_GAP,physical_verified=False,
                statistics={k:dict(covered_seconds=covered[k],excluded_seconds=expected-covered[k],
                                   mean=area[k]/covered[k] if covered[k] else None) for k in names},
                soc=dict(source="master_p3_0155",covered_seconds=soc_covered,
                         excluded_seconds=expected-soc_covered,
                         mean=soc_area/soc_covered if soc_covered else None,
                         bands=[dict(low=SOC_BANDS[i],high=SOC_BANDS[i+1],
                                     seconds=v if soc_covered else None) for i,v in enumerate(bands)],
                         max_rise_pp=max_rise if soc_covered else None,
                         max_fall_pp=max_fall if soc_covered else None,
                         min_cycle_depth_pp=SOC_MIN_CYCLE_DEPTH,cycles=cycles,
                         crossings_without_observed_return=crossings,
                         physical_efficiency_verified=False))


def battery_statistics(first, second, master, lo=None, hi=None):
    """Separate pair arithmetic from BMS reports. Never time-fill or infer a direction."""
    series = {name:[] for name in ("w1","w2","net_w","a1","a2","net_a","charge_a","discharge_a",
                                    "charge_w","discharge_w")}
    dropped, bms_missing = Counter(), Counter()
    opposing = 0
    peak = None
    keys = first.keys() | second.keys()
    timeline=[]
    for key in sorted(keys):
        a, b = first.get(key), second.get(key)
        observation={}
        if lo is not None:
            stamp=max(r["observed_at_utc"] for r in (a,b) if r)
            timeline.append((stamp,observation))
        if not a or not b:
            dropped["unpaired"] += 1
            continue
        if not a["frame_id"] or not b["frame_id"]:
            dropped["rejected_frame"] += 1
            continue
        t, u = a["observed_at_utc"], b["observed_at_utc"]
        if not 0 <= (u-t).total_seconds() <= MAX_PAIR_SKEW:
            dropped["timing"] += 1
            continue
        if any(r["watts"] is None or abs(r["watts"])>32000 or
               r["amps"] is None or abs(r["amps"])>1000 for r in (a,b)):
            dropped["missing_or_invalid_value"] += 1
            continue
        w, i = a["watts"]+b["watts"], a["amps"]+b["amps"]
        for name,value in (("w1",a["watts"]),("w2",b["watts"]),("net_w",w),
                           ("a1",a["amps"]),("a2",b["amps"]),("net_a",i)):
            series[name].append(value)
            observation[name]=value
        soc=a.get("soc")
        if soc is not None and 0<=soc<=100:
            observation["soc"]=soc
        opposing += int(a["watts"]*b["watts"] < 0)
        if peak is None or abs(w)>abs(peak["net_w"]):
            peak = dict(batch_id=key, at=[t,u], frames=[a["frame_id"],b["frame_id"]],
                        watts=[a["watts"],b["watts"]], amps=[a["amps"],b["amps"]], net_w=w)
        c = master.get(key)
        if not c or not c["frame_id"]:
            bms_missing["missing_or_rejected"] += 1
        elif not u <= c["observed_at_utc"] <= t+timedelta(seconds=MAX_BATCH_SKEW):
            bms_missing["timing"] += 1
        elif (c["volts"] is None or not 40 <= c["volts"] <= 80 or
              any(c[k] is None or not 0 <= c[k] <= 1000 for k in ("charge","discharge"))):
            bms_missing["missing_or_invalid_value"] += 1
        else:
            for k in ("charge","discharge"):
                series[k+"_a"].append(c[k])
                series[k+"_w"].append(c["volts"]*c[k])
                observation[k+"_a"]=c[k]
                observation[k+"_w"]=c["volts"]*c[k]

    def describe(values):
        return dict(n=len(values), zeros=values.count(0), low=min(values,default=None),
                    mean=sum(values)/len(values) if values else None, high=max(values,default=None))
    pairs = len(series["net_w"])
    result = dict(scope="paired_battery_frames_v1", state="available" if pairs else "no_pairs" if keys else "empty",
                observed=len(keys), pairs=pairs, excluded=dict(dropped), opposing=opposing, peak=peak,
                bms_frames=len(series["charge_a"]), bms_missing=dict(bms_missing),
                stats={k:describe(v) for k,v in series.items()}, physical_verified=False,
                pair_limit_s=MAX_PAIR_SKEW, bms_limit_s=MAX_BATCH_SKEW, wire_replayed=False)
    if lo is not None:
        result["time_statistics"]=battery_time_statistics(timeline,lo,hi,series.keys())
    return result


def battery_day(query, devices, lo, hi):
    def read(seq):
        fields = MASTER_FIELDS if seq == 3 else BRANCH_FIELDS
        if seq == 1:
            fields={**fields,"soc":("p3_0155",(588,),"%",False,"1")}
        bindings = day_bindings(query, devices[1 if seq==3 else seq], fields)
        return day_frames(query, seq, bindings, lo, hi, fields=fields)
    return battery_statistics(read(1),read(2),read(3),lo,hi)


GRID_DAY_FIELDS = {
    "l1": ("p3_0162", (598,), "V", False, "0.1"),
    "l2": ("p3_0163", (599,), "V", False, "0.1"),
    "l3": ("p3_0164", (600,), "V", False, "0.1"),
    "hz": ("p3_0169", (609,), "Hz", False, "0.01"),
    "load_w": ("p3_0211", (653,659), "W", True, "1"),
    "battery_w": BRANCH_FIELDS["watts"],
}


def grid_records(records):
    """One selected inverter. A rejected frame is a barrier even in a short gap."""
    from .common_load_profile import voltage_state
    from decimal import Decimal
    from hashlib import sha256
    digest = sha256()
    counts = Counter()
    frames = []
    zeros = 0
    rejected = 0
    previous = None
    divisor = Decimal(1000)
    def bounded(v, low, high):
        return v if v is not None and low <= v <= high else None
    for row in records:
        stamp = row["observed_at_utc"]
        if previous is not None and stamp <= previous:
            raise ValueError("Non-unique grid sample time")
        previous = stamp
        fid = row["frame_id"]
        if fid:
            a,b,c = (bounded(row[k],0,400) for k in ("l1","l2","l3"))
            hz = bounded(row["hz"],0,70)
            load = bounded(row["load_w"],-120000,120000)
            battery = bounded(row["battery_w"],-32000,32000)
            words = [str(int(v*scale)) if v is not None else "-"
                     for v,scale in ((a,10),(b,10),(c,10),(hz,100))]
            digest.update((str(fid)+","+",".join(words)+"\n").encode("ascii"))
        else:
            a=b=c=hz=load=battery=None
            rejected += 1
        state = voltage_state({"p3_0162":a,"p3_0163":b,"p3_0164":c,"p3_0169":hz})
        counts[state] += 1
        if a == b == c == 0:
            zeros += 1
        frames.append(dict(t=stamp,frame_id=fid,voltage_state=state,
                           v0=a,v1=b,v2=c,v3=hz,
                           v4=load/divisor if load is not None else None,
                           v5=battery/divisor if battery is not None else None))
    return dict(records=frames, observed=len(frames), voltage_counts=dict(counts),
                zero_triplets=zeros, rejected=rejected,
                voltage_digest=digest.hexdigest(), scope="grid_wide_frame_v1",
                state="available" if frames else "empty", physical_verified=False)


GRID_TIMELINE_STATES = ("normal_window", "all_low", "partial_low", "outside_window", "transition", "unknown")
GRID_TIMELINE_MAX_GAP = 45
GRID_TIMELINE_EVENT_LIMIT = 200


def grid_timeline(frames, lo, hi):
    """Partition elapsed UTC time by endpoint agreement, never extrapolate edges.

    This is a voltage-window observation model, not a certified outage log.
    Exact UTC hour boundaries preserve DST and partial current-day intervals.
    """
    if not lo < hi <= lo + timedelta(hours=25):
        raise ValueError("Invalid grid timeline window")
    totals = dict.fromkeys(GRID_TIMELINE_STATES, seconds(hi-hi))
    hours = []
    t = lo
    while t < hi:
        u = min(hi, t+timedelta(hours=1))
        hours.append(dict(start=t, end=u, expected_seconds=seconds(u-t),
                          state_seconds=totals.copy()))
        t = u
    events = []
    event_count = 0
    index = 0

    def add_interval(start, end, state):
        nonlocal index
        if not lo <= start <= end <= hi:
            raise ValueError("Invalid timeline interval")
        if start == end:
            return
        totals[state] += seconds(end-start)
        while start < end:
            while index < len(hours) and hours[index]["end"] <= start:
                index += 1
            bucket = hours[index]
            stop = min(end, bucket["end"])
            bucket["state_seconds"][state] += seconds(stop-start)
            start = stop

    prev = None
    for row in frames:
        t = row["t"]
        if not lo <= t < hi or (prev is not None and t <= prev["t"]):
            raise ValueError("Non-unique or out-of-window grid timeline frame")
        if prev is None:
            add_interval(lo, t, "unknown")
        else:
            a, b = prev["voltage_state"], row["voltage_state"]
            valid = (prev["frame_id"] is not None and row["frame_id"] is not None
                     and 0 < seconds(t-prev["t"]) <= GRID_TIMELINE_MAX_GAP
                     and a in GRID_TIMELINE_STATES[:4] and b in GRID_TIMELINE_STATES[:4])
            state = (a if a == b else "transition") if valid else "unknown"
            add_interval(prev["t"], t, state)
            if valid and (a,b) in (("normal_window","all_low"),("all_low","normal_window")):
                event_count += 1
                events.append(dict(kind="voltage_loss_candidate" if a=="normal_window" else "voltage_return_candidate",
                                   start=prev["t"], end=t, from_state=a, to_state=b,
                                   first_frame_id=prev["frame_id"], last_frame_id=row["frame_id"]))
        prev = row
    add_interval(prev["t"] if prev else lo, hi, "unknown")
    return dict(method="grid_endpoint_timeline_v1", start=lo, end=hi,
                expected_seconds=seconds(hi-lo), state_seconds=totals,
                max_gap_seconds=GRID_TIMELINE_MAX_GAP, hours=hours,
                events=events[-GRID_TIMELINE_EVENT_LIMIT:], event_count=event_count,
                events_truncated=event_count>GRID_TIMELINE_EVENT_LIMIT,
                physical_verified=False, continuous_outage_verified=False)


def grid_day_records(query, device, lo, hi):
    bindings = day_bindings(query,device,GRID_DAY_FIELDS)
    records = day_frames(query,device["slot_no"],bindings,lo,hi,fields=GRID_DAY_FIELDS)
    report = grid_records(records.values())
    report["timeline"] = grid_timeline(report["records"], lo, hi)
    return report



# Selected historical frame, not a latest-per-field snapshot. Keep this endpoint
# independent of the daily voltage cache and do not expand its wide SQL scan.
PHASOR_METHOD = "selected_phase_vector_v1"
PHASOR_Q_MAX_SKEW = 5
PHASOR_PAIR_MAX_SKEW = 2

def phase_vector_fields(scope):
    if scope == "grid":
        u, i, p, hi, hz = (162,598), (173,613), (176,616), 705, (169,609)
    elif scope == "output":
        u, i, p, hi, hz = (185,627), (188,630), (191,633), 691, (196,638)
    else:
        raise ValueError("Unknown phase vector scope")
    fields = {"hz":(f"p3_{hz[0]:04d}",(hz[1],),"Hz",False,"0.01")}
    for n in range(3):
        fields[f"u{n}"] = (f"p3_{u[0]+n:04d}",(u[1]+n,),"V",False,"0.1")
        # Current magnitude is used, but keep the approved binding's signedness.
        fields[f"i{n}"] = (f"p3_{i[0]+n:04d}",(i[1]+n,),"A",None,"0.01")
        fields[f"p{n}"] = (f"p3_{p[0]+n:04d}",(p[1]+n,hi+n),"W",True,"1")
    return fields


def phase_vector_q(query, slot, stamp, scope):
    """Nearest complete FC03 report, bounded to five seconds; independent frame."""
    from .modbus_wire import verify_read
    start = 710 if scope == "grid" else 713
    rows = query(
        "SELECT /*+ MAX_EXECUTION_TIME(700) */ p.id AS poll_id,f.id AS frame_id,"
        "p.transport,p.observed_at_utc,f.captured_at_utc,f.start_address,f.requested_count,"
        "f.request_bytes,f.response_bytes "
        "FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time) "
        "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id AND f.sequence_no=1 "
        "WHERE p.device_id=%s AND p.slave_id=%s "
        "AND p.observed_at_utc >= %s AND p.observed_at_utc <= %s "
        "AND p.status='complete' AND p.quality='good' AND p.ingest_source='rakurs_full_scan' "
        "AND p.transport IN ('gateway','modbus-tcp') AND p.request_count=1 "
        "AND p.response_count=1 AND p.exception_count=0 AND f.status='ok' "
        "AND f.function_code=3 AND f.captured_at_utc=p.observed_at_utc "
        "AND f.start_address<=%s AND f.start_address+f.requested_count>%s "
        "AND f.requested_count BETWEEN 3 AND 125 "
        "ORDER BY p.observed_at_utc,p.id LIMIT 33",
        (slot,slot,stamp-timedelta(seconds=PHASOR_Q_MAX_SKEW),
         stamp+timedelta(seconds=PHASOR_Q_MAX_SKEW),start,start+2))
    if not rows or len(rows)>32:
        return None
    def distance(row):
        return abs((row["captured_at_utc"]-stamp).total_seconds())
    rows.sort(key=distance)
    f=rows[0]
    if distance(f)>PHASOR_Q_MAX_SKEW or (len(rows)>1 and distance(rows[1])==distance(f)):
        return None
    raw = query(
        "SELECT /*+ MAX_EXECUTION_TIME(700) */ poll_id,frame_id,register_address,raw_uint16,"
        "function_code,observed_at_utc,quality,ingest_source "
        "FROM rakurs_modbus_register_samples WHERE device_id=%s AND frame_id=%s "
        "ORDER BY register_address LIMIT 126", (slot,f["frame_id"]))
    first,count = f["start_address"],f["requested_count"]
    if ([w["register_address"] for w in raw]!=list(range(first,first+count))
            or any(w["frame_id"]!=f["frame_id"] or w["poll_id"]!=f["poll_id"]
                   or w["function_code"]!=3 or w["quality"]!="good"
                   or w["ingest_source"]!="rakurs_full_scan"
                   or w["observed_at_utc"]!=f["captured_at_utc"]
                   or type(w["raw_uint16"]) is not int or not 0<=w["raw_uint16"]<=65535
                   for w in raw)):
        return None
    words=[w["raw_uint16"] for w in raw]
    try:
        verify_read(transport=f["transport"],wire_format="rtu" if f["transport"]=="gateway" else None,
                    slave=slot,fc=3,address=first,count=count,status="ok",
                    request=bytes(f["request_bytes"]),response=bytes(f["response_bytes"]),
                    words=words,bits=[])
    except (ValueError,TypeError,KeyError,ArithmeticError):
        return None
    signed=[v-65536 if v>=32768 else v for v in words[start-first:start-first+3]]
    return dict(frame_id=f["frame_id"],at=f["captured_at_utc"],skew_seconds=distance(f),
                raw_s16=signed,addresses=list(range(start,start+3)),
                scale_var=10 if scope=="grid" else None,
                scale_evidence="sum_on_master" if scope=="grid" else "not_confirmed_on_inverters",
                phase_accuracy_verified=False,physical_polarity_verified=False)


def phase_vector_values(row, q_report, scope, *, paired_power=False):
    """RMS S and signed PF are not displacement angle in distorted waveforms."""
    from math import acos, atan2, degrees, hypot, isfinite
    def number(key, low, high):
        v=row.get(key)
        if v is None or isinstance(v,bool):
            return None
        try:
            x=float(v)
        except (TypeError,ValueError,OverflowError):
            return None
        return x if isfinite(x) and low<=x<=high else None
    phases=[]
    tolerances=[]
    for n in range(3):
        u=number(f"u{n}",0,400)
        i=number(f"i{n}",-1000,1000)
        i=abs(i) if i is not None else None
        p=number(f"p{n}",-120000,120000)
        s=u*i if u is not None and i is not None else None
        q_raw=q_report["raw_s16"][n] if q_report else None
        q=q_raw*10 if scope=="grid" and q_raw is not None else None
        pf=abs_angle=angle=None
        direction="unavailable"
        # Permit small RMS/rounding error (2.5% when summing non-simultaneous
        # paired External CT power across both inverters), never force invalid P/S.
        p_tol=max(1,(0.025 if paired_power and scope=="grid" else 0.005)*s) if s is not None else 0
        tolerances.append(p_tol)
        if s is not None and s>0 and p is not None and abs(p)<=s+p_tol:
            pf=max(-1,min(1,p/s))
            abs_angle=degrees(acos(pf))
            direction="ambiguous"
            # Native Q sign is not a calibrated CT direction. Use it only as a
            # provisional orientation when the independent RMS check also agrees.
            if q is not None and (p or q) and abs(hypot(p,q)-s)<=max(20,0.10*s):
                candidate=degrees(atan2(q,p))
                if abs(abs(candidate)-abs_angle)<=10:
                    angle=candidate
                    direction="native_q_provisional"
            if angle is None and (abs_angle<0.001 or abs(abs_angle-180)<0.001):
                angle=abs_angle
                direction="axis_only"
        phases.append(dict(phase=n+1,u_v=u,i_a=i,p_w=p,s_va=s,pf=pf,q_var=q,
                           q_raw_s16=q_raw,angle_abs_deg=abs_angle,angle_deg=angle,
                           direction=direction))
    def total(key):
        values=[r[key] for r in phases]
        return sum(values) if None not in values else None
    p,s,q=total("p_w"),total("s_va"),total("q_var")
    # The total is held to the very same tolerance as its phases: the sum of the per-phase allowances.
    # Otherwise three phases each accepted at PF=1 would give an unavailable total PF.
    total_tol=sum(tolerances) if s else 0
    pf=max(-1,min(1,p/s)) if p is not None and s and all(r["pf"] is not None or r["s_va"]==0 and r["p_w"]==0 for r in phases) and abs(p)<=s+total_tol else None
    return phases,dict(p_w=p,s_va=s,q_var=q,pf=pf,frequency_hz=number("hz",0,70))


def selected_phase_vector(db, devices, slot, scope, stamp, frame_id):
    from .verified_decode import parse_json
    from time import monotonic
    import pymysql
    base=dict(method=PHASOR_METHOD,data_source="mysql",source_slot=slot,scope=scope,
              at=stamp,frame_id=frame_id,state="unavailable",physical_verified=False,
              phase_voltage_angles_measured=False,q_polarity_verified=False,
              q_phase_accuracy_verified=False,control_commands=False)
    pair=physical_pair(devices)
    if pair is None or slot not in (1,2) or scope not in ("grid","output") or scope=="grid" and slot!=1:
        return base
    started=monotonic()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql, args):
            if monotonic()-started>4 or not sql.startswith("SELECT "):
                raise TimeoutError("Selected phase-vector query budget")
            if "MAX_EXECUTION_TIME" not in sql:
                sql="SELECT /*+ MAX_EXECUTION_TIME(700) */ "+sql[7:]
            with db.cursor() as cur:
                cur.execute(sql,args)
                return list(cur.fetchall())
        fields=phase_vector_fields(scope)
        bindings=day_bindings(query,pair[slot],fields)
        for n in range(3):
            b=bindings.get(fields[f"p{n}"][0])
            if b is not None and parse_json(b["rule_json"]).get("word_order")!=[1,0]:
                raise ValueError("Unexpected power word order")
        # A one-microsecond half-open interval and exact selected frame ID;
        # do not read the nearest U/I/P or substitute today's latest report.
        observations=day_frames(query,slot,bindings,stamp,stamp+timedelta(microseconds=1),fields=fields)
        if len(observations)!=1:
            return base
        batch,row=next(iter(observations.items()))
        if row["frame_id"]!=frame_id or row["observed_at_utc"]!=stamp:
            return base
        p_pair=None
        power_source="output_inverter" if scope=="output" else "master_external_ct_only"
        if scope=="grid":
            try:
                pair_fields={k:fields[k] for k in ("p0","p1","p2")}
                pair_bindings=day_bindings(query,pair[2],pair_fields)
                for n in range(3):
                    b=pair_bindings.get(pair_fields[f"p{n}"][0])
                    if b is not None and parse_json(b["rule_json"]).get("word_order")!=[1,0]:
                        raise ValueError("Unexpected power word order")
                pair_obs=day_frames(query,2,pair_bindings,
                                    stamp-timedelta(seconds=PHASOR_PAIR_MAX_SKEW),
                                    stamp+timedelta(seconds=PHASOR_PAIR_MAX_SKEW),
                                    fields=pair_fields)
                row2=pair_obs.get(batch)
                if row2 is not None and row2.get("observed_at_utc") is not None:
                    skew=abs((row2["observed_at_utc"]-stamp).total_seconds())
                    if (skew<=PHASOR_PAIR_MAX_SKEW
                            and all(row.get(f"p{n}") is not None and row2.get(f"p{n}") is not None for n in range(3))):
                        row=dict(row)
                        for n in range(3):
                            row[f"p{n}"]=row[f"p{n}"]+row2[f"p{n}"]
                        p_pair=dict(frame_id=row2["frame_id"],at=row2["observed_at_utc"],
                                    skew_seconds=skew,slots=[1,2])
                        power_source="paired_external_ct_sum"
            except (pymysql.MySQLError,ValueError,TypeError,KeyError,ArithmeticError,TimeoutError):
                p_pair=None
        try:
            q_report=phase_vector_q(query,slot,stamp,scope)
        except (pymysql.MySQLError,ValueError,TypeError,KeyError,ArithmeticError,TimeoutError):
            q_report=None
        phases,totals=phase_vector_values(row,q_report,scope,paired_power=p_pair is not None)
        if monotonic()-started>5:
            return base
        return dict(base,state="available" if any(r["u_v"] is not None or r["i_a"] is not None for r in phases) else "unavailable",
                    phases=phases,totals=totals,q_report=q_report,
                    p_pair=p_pair,power_source=power_source,
                    scope_boundary_verified=False,angle_model="rms_and_native_q_estimate")
    finally:
        db.rollback()


def grid_observation(device):
    """Use the very same voltage window for one live site frame and its archive."""
    from .common_load_profile import GRID_FIELDS, voltage_state
    from .site_measurement import same_frame
    readings = [*device["grid_voltage"], device["grid_frequency"]]
    if (len(readings)!=4 or not same_frame(readings)
            or any(r["field_key"]!=k or r["unit"]!=u for r,(k,u) in zip(readings,GRID_FIELDS.items()))):
        return {"state":"unknown"}
    values = {r["field_key"]:r["value"] for r in readings}
    state = voltage_state(values)
    if state=="unknown" or values["p3_0169"]>70:
        return {"state":"unknown"}
    return dict(state=state, frame_id=readings[0]["frame_id"], at=readings[0]["observed_at_utc"],
                hz=values["p3_0169"], volts=[r["value"] for r in readings[:3]])


# The P3 reference includes only these five labels even though its range includes 5.
P3_STATES = {0:"Standby",1:"Self-test",2:"Normal",3:"Alarm",4:"Fault"}
MODULE_NAME = re.compile(r"Battery ([1-9]|1[0-9]|20)")


def register_numbers(value):
    from .verified_decode import parse_json
    try:
        addresses = parse_json(value)
    except (TypeError,ValueError):
        return None
    if (not isinstance(addresses,list) or
            any(type(n) is not int or not 0<=n<=65535 for n in addresses)):
        return None
    return sorted(set(addresses))


def selected_words(row):
    if not row.get("binding_active"):
        return []
    start,count = row.get("binding_start"),row.get("binding_count")
    if (type(start) is not int or not 0<=start<=65535 or type(count) is not int or
            not 1<=count<=8 or row.get("binding_fc") not in (3,4)):
        return None
    offsets = row.get("binding_offsets")
    from .verified_decode import binding_offsets,parse_json
    try:
        rule = {} if offsets is None else {"word_offsets":parse_json(offsets)}
        indexes = binding_offsets(dict(word_count=count,rule_json=rule))
    except (ValueError,TypeError):
        return None
    if start+indexes[-1]>65535:
        return None
    return [start+n for n in indexes]


def address_inventory(fields):
    """Overlaps in a reference are distinct from active rules sharing an FC and word."""
    catalog, active = defaultdict(list), defaultdict(list)
    modules = defaultdict(set)
    invalid, empty, unresolved = [], [], []
    verified, bound = set(), set()
    from decimal import Decimal
    status = {"code":None,"reference":None,"firmware_verified":False}
    by_key = {}
    for f in fields:
        key = f["field_key"]
        if key in by_key:
            raise ValueError("Duplicate field identity")
        by_key[key] = f
        addresses = register_numbers(f.get("registers_json"))
        if addresses is None:
            invalid.append(key)
        elif not addresses:
            empty.append(key)
        for addr in addresses or ():
            catalog[addr].append(key)
        module = MODULE_NAME.fullmatch(f.get("group_name") or "")
        if module:
            modules[int(module[1])].update(addresses or ())
        words = selected_words(f)
        if words is None:
            unresolved.append(key)
        f["selected_words"] = words
        for addr in words or ():
            pair = f["binding_fc"],addr
            active[pair].append(key)
            bound.add(pair)
            if f.get("physical_verified")==1:
                verified.add(pair)
        if (key=="p3_0146" and words==[500] and f.get("binding_fc")==3 and
                f.get("physical_verified")==1 and f.get("value_decimal") is not None):
            n = f["value_decimal"]
            if isinstance(n,(int,Decimal)) and 0<=n<=65535 and n==int(n):
                status.update(code=int(n),reference=P3_STATES.get(int(n)),frame_id=f["evidence_frame_id"],
                              observed_at_utc=f["observed_at_utc"],coverage=f["coverage_state"])
    shared = {addr:keys for addr,keys in catalog.items() if len(keys)>1}
    collisions = {pair:keys for pair,keys in active.items() if len(keys)>1}
    for f in fields:
        key = f["field_key"]
        f["overlap_words"] = [a for a in register_numbers(f.get("registers_json")) or () if a in shared]
        f["shared_active_words"] = [a for a in f["selected_words"] or ()
                                    if (f["binding_fc"],a) in collisions]
    return dict(catalog_shared=len(shared), active_shared=len(collisions),bound_fc_words=len(bound),
                verified_fc_words=len(verified), empty_fields=empty,invalid_fields=invalid,
                unresolved_active=unresolved, module_groups=len(modules),
                module_words=len(set().union(*modules.values())), device_state=status,
                overlaps=[dict(address=a,keys=keys,derived=[k for k in keys if by_key[k].get("derived")])
                          for a,keys in sorted(shared.items())],
                active_overlaps=[dict(fc=fc,address=a,keys=keys) for (fc,a),keys in sorted(collisions.items())],
                module_identity_verified=False)


# V105.3 reference address categories, not SG05LP3 semantic verification.
# These are diagnostic age budgets only. They never change acquisition or the
# legacy 120 s coverage contract used by other pages.
REGISTER_AGE_BUDGETS = {"identity":300, "settings":600, "telemetry":120}
REGISTER_FOCUS = {
    121:"gen_config",122:"gen_config",123:"gen_config",124:"gen_config",125:"gen_config",
    129:"gen_config",132:"gen_config",133:"gen_port_role",134:"gen_config",135:"gen_config",
    136:"gen_config",137:"gen_config",138:"gen_config",139:"gen_config",140:"gen_config",
    142:"work_mode",178:"gen_config",189:"gen_config",190:"gen_config",
    500:"device_state",552:"relay_report",
    536:"gen_counter_candidate",537:"gen_counter_candidate",538:"gen_counter_candidate",
    **{n:"gen_measurement" for n in range(661,672)},
}


def reference_register_class(words):
    if not words:
        return "unclassified"
    def category(n):
        # Only documented identity/version/nameplate spans, not self-check,
        # clocks, reserved words, or every register below 60.
        if 0<=n<=7 or 10<=n<=18 or 20<=n<=22:
            return "identity"
        # Clock words change continuously even though their addresses are
        # within the reference settings range.
        if 62<=n<=64:
            return "telemetry"
        if 60<=n<=430 or 480<=n<=493 or n==499:
            return "settings"
        if 500<=n<=560 or 583<=n<=718 or 738<=n<=739 or n==800:
            return "telemetry"
        return "unclassified"
    kinds={category(n) for n in words}
    return kinds.pop() if len(kinds)==1 else "unclassified"


def register_policy_report(fields):
    """Annotate exact current bindings; never promote a reference-only value."""
    counts={k:{"total":0,"within_budget":0,"over_budget":0,"verified_unclassified":0,
               "unverified":0,"missing":0,"invalid_time":0}
            for k in (*REGISTER_AGE_BUDGETS,"unclassified")}
    focus=[]
    for f in fields:
        bound=f.get("selected_words")
        if bound is None and "selected_words" not in f:
            bound=selected_words(f)
        catalog=register_numbers(f.get("registers_json")) or []
        words=bound or catalog
        category=reference_register_class(words)
        budget=REGISTER_AGE_BUDGETS.get(category)
        age=f.get("age_seconds")
        present=f.get("value_decimal") is not None or f.get("value_text") is not None
        exact=bool(bound and f.get("binding_fc") in (3,4))
        verified=exact and f.get("physical_verified")==1 and present
        if not present:
            state="missing"
        elif not verified:
            state="unverified"
        elif type(age) is not int or age<0:
            state="invalid_time"
        elif budget is None:
            state="verified_unclassified"
        else:
            state="within_budget" if age<=budget else "over_budget"
        f["register_policy"]={"class":category,"limit_seconds":budget,"state":state,
                              "source":"current_binding" if exact else "reference_only"}
        counts[category]["total"]+=1
        counts[category][state]+=1
        focus_words=sorted(set(words)&REGISTER_FOCUS.keys())
        if focus_words:
            focus.append(dict(field_key=f["field_key"],field_name=f.get("field_name"),
                              field_name_uk=f.get("field_name_uk"),addresses=focus_words,
                              roles=sorted({REGISTER_FOCUS[a] for a in focus_words}),
                              policy=f["register_policy"],evidence_verified=bool(verified),
                              value_decimal=f.get("value_decimal") if verified else None,
                              value_text=f.get("value_text") if verified else None,
                              observed_at_utc=f.get("observed_at_utc") if verified else None,
                              frame_id=f.get("evidence_frame_id") if verified else None,
                              poll_id=f.get("evidence_poll_id") if verified else None,
                              mapping_revision=f.get("evidence_mapping_revision") if verified else None))
    return dict(method="reference_register_policy_v1",counts=counts,focus=focus,
                limits_seconds=REGISTER_AGE_BUDGETS.copy(),
                firmware_semantics_verified=False,gen_port_role_verified=False,
                control_commands=False,acquisition_changed=False,
                identity_scheduler=dict(spans=[[0,8],[11,8],[19,4]],
                                        target_seconds=120,retry_seconds=30,spacing_seconds=15,
                                        live_schedule_verified=False))


# Only historical FC03 transactions in the extended range, never a scan.
# The raw samples are checked against the ADU and never sent to the browser.
EXTENDED_SQL = """SELECT /*+ MAX_EXECUTION_TIME(1600) */
    f.id AS frame_id,f.start_address,f.requested_count,f.status AS frame_status,
    f.function_code,f.exception_code,f.error_code,f.captured_at_utc,f.sequence_no,
    f.request_bytes,f.response_bytes,p.id AS poll_id,p.device_id,p.slave_id,p.transport,
    p.request_count,p.response_count,p.exception_count,p.status,p.quality,p.ingest_source,
    fp.poll_id AS fingerprint_poll_id,
    (SELECT CAST(CONCAT(COUNT(*),':',GROUP_CONCAT(
       CONCAT(LPAD(HEX(s.register_address),4,'0'),LPAD(HEX(s.raw_uint16),4,'0'))
       ORDER BY s.register_address SEPARATOR '')) AS CHAR CHARACTER SET ascii)
     FROM rakurs_modbus_register_samples s FORCE INDEX (PRIMARY)
     WHERE s.poll_id=f.poll_id AND s.frame_id=f.id AND s.device_id=f.device_id
       AND s.function_code=f.function_code AND s.observed_at_utc=f.captured_at_utc
       AND s.quality='good' AND s.ingest_source=p.ingest_source) AS retained
    FROM rakurs_modbus_frames f FORCE INDEX (ix_modbus_frames_device_time)
    JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id
    LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
    WHERE f.device_id=%s AND f.captured_at_utc>=%s AND f.captured_at_utc<%s
    AND f.function_code=3 AND f.start_address BETWEEN 10000 AND 19999
    ORDER BY f.captured_at_utc,f.id LIMIT 1025"""


def extended_outcome(row,slot):
    from .modbus_wire import verify_read
    start,n = row["start_address"],row["requested_count"]
    if (row["device_id"]!=slot or row["slave_id"]!=slot or row["function_code"]!=3 or
            row["ingest_source"] not in ("rakurs_full_scan","rakurs_poll_worker") or
            row["transport"] not in ("gateway","modbus-tcp") or
            not row["poll_id"] or row["fingerprint_poll_id"]!=row["poll_id"] or
            row["request_count"]!=1 or row["sequence_no"]!=1 or
            not 10000<=start<20000 or not 1<=n<=125 or start+n>20000):
        return "unverified"
    state = row["frame_status"]
    words = []
    try:
        if state=="ok":
            if failure_code(row):
                return "unverified"
            # Up to 125 * 8 hex digits and a count fit the default MySQL 1024-byte cap.
            count,_,data = (row["retained"] or "").partition(":")
            if count!=str(n) or len(data)!=8*n:
                return "unverified"
            for i in range(n):
                if int(data[i*8:i*8+4],16)!=start+i:
                    return "unverified"
                words.append(int(data[i*8+4:i*8+8],16))
        elif (row["status"]!="partial" or row["response_count"]!=0 or row["exception_count"]!=1
              or row["retained"] is not None):
            return "unverified"
        verify_read(transport=row["transport"],wire_format="rtu" if row["transport"]=="gateway" else None,
                    slave=slot,fc=3,address=start,count=n,status=state,request=row["request_bytes"],
                    response=row["response_bytes"],words=words,bits=[],exception_code=row["exception_code"])
    except (TypeError,ValueError):
        return "unverified"
    if state=="exception":
        return "exception_"+str(row["exception_code"])
    return "ok" if state=="ok" else failure_code(row)


def extended_summary(fields,records,slot):
    groups,attempted,answered = defaultdict(dict),set(),set()
    for f in fields:
        match = MODULE_NAME.fullmatch(f["group_name"])
        if not match:
            continue
        words = register_numbers(f["registers_json"])
        if not words or not all(10000<=w<20000 for w in words):
            raise ValueError("Invalid module address list")
        groups[int(match[1])][f["field_key"]] = set(words)
    ranges, totals = {},Counter()
    for row in records:
        start,n = row["start_address"],row["requested_count"]
        outcome = extended_outcome(row,slot)
        totals[outcome]+=1
        if outcome=="unverified":
            continue
        item = ranges.setdefault((start,n),dict(start=start,count=n,outcomes=Counter()))
        item["outcomes"][outcome]+=1
        item.update(last_at=row["captured_at_utc"],last_frame=row["frame_id"],last_outcome=outcome)
        attempted.update(range(start,start+n))
        if outcome=="ok":
            answered.update(range(start,start+n))
    successful = [set(range(a,a+n)) for (a,n),r in ranges.items() if r["outcomes"]["ok"]]
    modules = []
    for number,cols in sorted(groups.items()):
        addresses = set.union(*cols.values())
        complete = [key for key,words in cols.items() if any(words<=span for span in successful)]
        modules.append(dict(group=number,fields=len(cols),addresses=sorted(addresses),
                            attempted=len(addresses & attempted), answered=len(addresses & answered),
                            complete_field_keys=sorted(complete)))
    return dict(scope="extended_fc03_day_v1",slot=slot,state="available" if records else "empty",
                frames=len(records),outcomes=dict(totals),attempted_words=len(attempted),
                answered_words=len(answered),modules=modules,ranges=[ranges[k] for k in sorted(ranges)],
                module_identity_verified=False,protocol_support_verified=False)


def extended_day(query, slot, lo, hi):
    fields = query("SELECT field_key,group_name,registers_json FROM rakurs_modbus_fields "
                   "WHERE group_name LIKE %s ORDER BY id LIMIT 701",("Battery %",))
    if len(fields)>700:
        raise ValueError("Module catalog overflow")
    records = []
    while lo<hi:
        end=min(hi,lo+timedelta(hours=3))
        rows = query(EXTENDED_SQL,(slot,lo,end))
        if len(rows)>1024 or len(records)+len(rows)>4096:
            raise ValueError("Extended history overflow")
        records.extend(rows)
        lo=end
    return extended_summary(fields,records,slot)
