#!/usr/bin/env python3
"""Bounded read-only inventory of archived Modbus request/response metadata.

No hardware IO, no CRC replay, no inference about missing unarchived requests.
A successful archived response is not proof of physical accuracy or decoded freshness.
Run with installed standalone app's read-only database account.
"""
import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from time import monotonic
from zoneinfo import ZoneInfo

from standalone.archive_integrity import failure_code

LIMIT = 8192
IDENTITY = {(0, 8), (11, 8), (19, 4)}
SQL = """SELECT /*+ MAX_EXECUTION_TIME(2500) */
 p.id AS poll_id,p.device_id,p.slave_id,p.observed_at_utc,p.status,p.quality,
 p.request_count,p.response_count,p.exception_count,p.ingest_source,p.transport,
 fp.poll_id AS fingerprint_poll_id,
 f.id AS frame_id,f.captured_at_utc,f.function_code,f.start_address,f.requested_count,
 f.status AS frame_status,f.error_code
 FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time)
 LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
 LEFT JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id
 AND f.sequence_no=1
 WHERE p.device_id=%s AND p.observed_at_utc >= %s AND p.observed_at_utc < %s
 ORDER BY p.observed_at_utc,p.id LIMIT %s"""


def emit(key, value):
    print(key, json.dumps(value, default=str, ensure_ascii=False), flush=True)


def gap_stats(stamps, lo, hi, target=None):
    gaps = [(b-a).total_seconds() for a,b in zip(stamps,stamps[1:])]
    sorted_gaps = sorted(gaps)
    largest = sorted(range(len(gaps)), key=gaps.__getitem__, reverse=True)[:3]
    return dict(samples=len(stamps), intervals=len(gaps),
                first=stamps[0] if stamps else None,
                last=stamps[-1] if stamps else None,
                initial_edge_s=(stamps[0]-lo).total_seconds() if stamps else None,
                final_edge_s=(hi-stamps[-1]).total_seconds() if stamps else None,
                p50_s=sorted_gaps[math.ceil(len(gaps)*.5)-1] if gaps else None,
                p95_s=sorted_gaps[math.ceil(len(gaps)*.95)-1] if gaps else None,
                max_s=max(gaps) if gaps else None,
                gt_120s=sum(g>120 for g in gaps),
                gt_300s=sum(g>300 for g in gaps),
                gt_600s=sum(g>600 for g in gaps),
                zero_intervals=sum(g==0 for g in gaps),
                target_s=target,
                over_target=sum(g>target for g in gaps) if target else None,
                largest=[dict(seconds=gaps[i],previous=stamps[i],following=stamps[i+1])
                         for i in largest])


def classify(row, slot):
    if (row["device_id"] != slot or row["slave_id"] != slot
            or row["ingest_source"] not in ("rakurs_full_scan","rakurs_poll_worker")
            or row["transport"] not in ("gateway","modbus-tcp")):
        return "invalid_source"
    if row["frame_id"] is None:
        return "missing_frame"
    fc, addr, n = (row[k] for k in ("function_code","start_address","requested_count"))
    if (fc not in (1,2,3,4) or type(addr) is not int or type(n) is not int
            or addr < 0 or n < 1 or addr+n > 65536
            or n > (125 if fc in (3,4) else 2000)):
        return "invalid_range"
    if row["captured_at_utc"] != row["observed_at_utc"]:
        return "timestamp_mismatch"
    return failure_code(row) or "archived_success_metadata"


def main():
    from standalone import app as m
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--day", required=True, type=date.fromisoformat)
    args = ap.parse_args()
    zone = ZoneInfo("Europe/Kyiv")
    lo = datetime.combine(args.day,time.min,zone).astimezone(timezone.utc).replace(tzinfo=None)
    hi = datetime.combine(args.day+timedelta(days=1),time.min,zone).astimezone(timezone.utc).replace(tzinfo=None)
    if hi > datetime.now(timezone.utc).replace(tzinfo=None):
        ap.error("Only a completed Kyiv calendar day is allowed")
    db = m.open_db()
    deadline = monotonic()+150
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            emit("SCOPE",dict(day=str(args.day),from_utc=lo,to_utc=hi,
                              wire_replayed=False,physical_verified=False,
                              identity_target_s=120,identity_retry_s=30,
                              identity_spacing_s=15))
            for slot in (1,2):
                ranges = defaultdict(lambda: dict(attempt=[],ok=[],states=Counter(),sources=Counter()))
                totals, unknown = Counter(), Counter()
                count, prev = 0, None
                start=lo
                while start < hi:
                    if monotonic() > deadline:
                        raise TimeoutError("Read-only audit time budget exceeded")
                    end=min(hi,start+timedelta(hours=1))
                    c.execute(SQL,(slot,start,end,LIMIT+1))
                    rows=c.fetchall()
                    if len(rows)>LIMIT:
                        raise ValueError("Hourly archive exceeds safe query bound")
                    for row in rows:
                        at=row["observed_at_utc"]
                        order=(at,row["poll_id"])
                        if not start<=at<end or (prev is not None and order<=prev):
                            raise ValueError("Unexpected archive ordering/duplicate poll")
                        prev=order
                        count+=1
                        state=classify(row,slot)
                        totals[state]+=1
                        if state in ("invalid_source","missing_frame","invalid_range","timestamp_mismatch"):
                            unknown[state]+=1
                            continue
                        key=tuple(row[k] for k in ("function_code","start_address","requested_count"))
                        group=ranges[key]
                        group["attempt"].append(at)
                        group["states"][state]+=1
                        group["sources"][row["ingest_source"]]+=1
                        if state=="archived_success_metadata":
                            group["ok"].append(at)
                    start=end
                for key in sorted(ranges.keys() | {(3,a,n) for a,n in IDENTITY}):
                    fc,a,n=key
                    group=ranges[key]
                    identity=fc==3 and (a,n) in IDENTITY
                    target=120 if identity else None
                    emit("CADENCE_RANGE",dict(slot=slot,fc=fc,address=a,count=n,
                           identity_span=identity,states=dict(group["states"]),sources=dict(group["sources"]),
                           attempts=gap_stats(group["attempt"],lo,hi,target),
                           successes=gap_stats(group["ok"],lo,hi,target)))
                emit("CADENCE_SLOT",dict(slot=slot,polls=count,ranges=len(ranges),
                     outcomes=dict(totals),unattributed=dict(unknown),
                     identity_spans_with_success=sum(bool(ranges[(3,a,n)]["ok"]) for a,n in IDENTITY)))
        db.rollback()
    finally:
        db.close()
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("RAKURS_V166_REGISTER_CADENCE_AUDIT=COMPLETE G7=OPEN")


if __name__=="__main__":
    main()
