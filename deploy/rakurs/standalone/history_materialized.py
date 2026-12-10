"""V103 shadow archive: exact five-minute buckets on the UTC grid.

This commissioning module never writes MySQL and is not wired into the live
API. SQLite contains derived evidence only. A complete snapshot is published
atomically; absent buckets, changed source signatures and mixed revisions fail
closed. Arbitrary off-grid requests continue to require the original algorithm.
"""
import argparse
import json
import re
import sqlite3
import statistics
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic

from .common_power_history import load_history, BUCKET_SECONDS, BRANCH_HISTORY_VERSION, BRANCH_CHANNELS, GEN_HISTORY_VERSION

SCHEMA = "rakurs-history-materialized-v103-shadow-1"
STEP = timedelta(seconds=BUCKET_SECONDS)
EPOCH = datetime(1970, 1, 1)
CHANNELS = ("pv1","pv2","pv","load","battery","grid","soc","soc-other")


def tick(t):
    if t.tzinfo is not None or t.microsecond:
        raise ValueError("Expected naive UTC whole-second timestamp")
    seconds = (t-EPOCH)//timedelta(seconds=1)
    if seconds % BUCKET_SECONDS:
        raise ValueError("Expected canonical UTC bucket boundary")
    return seconds


def floor_grid(t):
    return EPOCH + ((t-EPOCH)//STEP)*STEP


def canonical_json(value):
    def encode(v):
        if isinstance(v, datetime):
            return v.isoformat(timespec="microseconds")+"Z"
        if isinstance(v, Decimal) and v.is_finite():
            return str(v)
        raise TypeError("Unexpected archive value")
    return json.dumps(value, default=encode, sort_keys=True,
                      separators=(",",":"), allow_nan=False)


def connect(path):
    db = sqlite3.connect(path, timeout=3)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS snapshot (
            id INTEGER PRIMARY KEY CHECK(id=1),
            schema_id TEXT NOT NULL,
            signature TEXT NOT NULL,
            first_tick INTEGER NOT NULL,
            last_tick INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bucket (
            tick INTEGER PRIMARY KEY,
            payload TEXT NOT NULL
        );
        """)
        return db
    except BaseException:
        db.close()
        raise


def checked_rows(report, lo, hi):
    first,last=tick(lo),tick(hi)
    signature=report.get("source_signature","")
    if not re.fullmatch(r"[0-9a-f]{64}",signature):
        raise ValueError("Missing source signature")
    if (report.get("first")!=lo or report.get("last")!=hi
            or report.get("bucket_seconds")!=BUCKET_SECONDS
            or report.get("aligned_axis")!="interval_midpoint_utc_v1"
            or set(report.get("aligned_channels",[]))!=set(CHANNELS)
            or report.get("estimated") is not True
            or report.get("aggregation_verified") is not False
            or report.get("physical_loss_verified") is not False):
        raise ValueError("Invalid aligned report")
    branch=report.get("branch_history")
    if branch is not None and (branch!=BRANCH_HISTORY_VERSION or set(report.get("branch_channels",[]))!=set(BRANCH_CHANNELS)):
        raise ValueError("Invalid branch history contract")
    generator=report.get("generator_history")
    if generator is not None and (generator!=GEN_HISTORY_VERSION or report.get("generator_source")!="master_only"):
        raise ValueError("Invalid GEN history contract")
    buckets=report["buckets"]
    if len(buckets)!=(last-first)//BUCKET_SECONDS:
        raise ValueError("Invalid bucket count")
    rows=[]
    for i,b in enumerate(buckets):
        key=first+i*BUCKET_SECONDS
        if tick(b["start"])!=key or tick(b["end"])!=key+BUCKET_SECONDS:
            raise ValueError("Discontinuous archive")
        if b["state"] not in ("full","partial","missing"):
            raise ValueError("Invalid coverage state")
        if set(b["aligned_values"])!={"pv1","pv2","soc","soc-other"}:
            raise ValueError("Missing aligned channel")
        if set(b["channels"])!={"pv","load","battery","grid"}:
            raise ValueError("Missing power channel")
        if b["state"]!="full" and (any(v["mean_kw"] is not None for v in b["channels"].values())
                or any(b["aligned_values"][k] is not None for k in ("pv1","pv2"))):
            raise ValueError("Invalid partial power bucket")
        if branch is not None:
            values=b.get("branch_values",{})
            if set(values)!=set(BRANCH_CHANNELS):
                raise ValueError("Missing branch means")
            for ch in ("load","battery","grid"):
                a,c=values[ch+"1"],values[ch+"2"]
                if b["state"]!="full":
                    if a is not None or c is not None:
                        raise ValueError("Invalid partial branch means")
                elif (a is None or c is None or not Decimal(str(a)).is_finite() or not Decimal(str(c)).is_finite()
                      or (ch=="load" and min(Decimal(str(a)),Decimal(str(c)))<0)
                      or abs(Decimal(str(a))+Decimal(str(c))-Decimal(str(b["channels"][ch]["mean_kw"])))>Decimal("0.0000001")):
                    raise ValueError("Invalid full branch means")
        if generator is not None:
            if "generator_mean_kw" not in b:
                raise ValueError("Missing GEN interval field")
            value=b["generator_mean_kw"]
            if value is not None and (b["state"]!="full" or not Decimal(str(value)).is_finite() or abs(Decimal(str(value)))>120):
                raise ValueError("Invalid GEN interval mean")
        rows.append((key,canonical_json(b)))
    return signature, rows


def materialize(db, reports, lo, hi):
    first,last=tick(lo),tick(hi)
    if first>=last or last-first>31*86400:
        raise ValueError("Expected bounded archive range")
    cursor=first
    signature=None
    rows=[]
    for report,a,b in reports:
        if tick(a)!=cursor or tick(b)<=cursor or tick(b)>last:
            raise ValueError("Discontinuous snapshot windows")
        sig,part=checked_rows(report,a,b)
        if signature is not None and sig!=signature:
            raise ValueError("Mixed source signatures")
        signature=sig
        rows.extend(part)
        cursor=tick(b)
    if cursor!=last or signature is None:
        raise ValueError("Incomplete snapshot")
    with db:
        db.execute("DELETE FROM bucket")
        db.execute("DELETE FROM snapshot")
        db.execute("INSERT INTO snapshot VALUES (1,?,?,?,?)",(SCHEMA,signature,first,last))
        db.executemany("INSERT INTO bucket VALUES (?,?)",rows)
    return signature


def read_buckets(db,lo,hi,signature):
    first,last=tick(lo),tick(hi)
    if not first<last or last-first>31*86400:
        raise ValueError("Expected bounded archive range")
    # One read transaction sees the same snapshot and rows.
    db.execute("BEGIN")
    try:
        meta=db.execute("SELECT schema_id,signature,first_tick,last_tick FROM snapshot WHERE id=1").fetchone()
        if not meta or meta[:2]!=(SCHEMA,signature) or not meta[2]<=first<last<=meta[3]:
            raise ValueError("Snapshot unavailable or incompatible")
        rows=db.execute("SELECT tick,payload FROM bucket WHERE tick>=? AND tick<? ORDER BY tick",(first,last)).fetchall()
        expected=range(first,last,BUCKET_SECONDS)
        if len(rows)!=len(expected) or any(row[0]!=k for row,k in zip(rows,expected)):
            raise ValueError("Incomplete materialized archive")
        return [json.loads(v) for _,v in rows]
    finally:
        db.rollback()


def run(path,hours):
    from .app import app,open_db,parallel_registered_devices
    if path.exists():
        raise ValueError("Shadow benchmark requires a new SQLite file")
    if hours not in (24,72):
        raise ValueError("Expected 24 or 72 hours")
    with app.app_context():
        source=open_db()
        try:
            with source.cursor() as c:
                c.execute("SELECT UTC_TIMESTAMP(6) AS utc")
                now=c.fetchone()["utc"]
        finally:
            source.close()
        # Keep this commissioning comparison away from the live decoder tail.
        hi=floor_grid(now-timedelta(minutes=30))
        lo=hi-timedelta(hours=hours)
        devices=parallel_registered_devices()
        def reports():
            left=lo
            while left<hi:
                right=min(hi,left+timedelta(hours=6))
                t=monotonic()
                report=load_history(open_db,devices,left,right,aligned=True)
                print("BUILD_WINDOW",left.isoformat(),right.isoformat(),
                      "SECONDS",round(monotonic()-t,3),flush=True)
                yield report,left,right
                left=right
        db=connect(path)
        try:
            t=monotonic()
            signature=materialize(db,reports(),lo,hi)
            build_seconds=monotonic()-t
            print("MATERIALIZED_BUILD_SECONDS",round(build_seconds,3),flush=True)
            durations=[]
            for _ in range(10):
                t=monotonic()
                buckets=read_buckets(db,lo,hi,signature)
                durations.append(monotonic()-t)
            # Independently rerun the existing archive calculation on a
            # subset from the exact same fixed-grid period.
            ref_lo=hi-timedelta(hours=1)
            reference=load_history(open_db,devices,ref_lo,hi,aligned=True)
            ref_sig,ref_rows=checked_rows(reference,ref_lo,hi)
            if ref_sig!=signature:
                raise ValueError("Mapping changed during benchmark")
            actual=read_buckets(db,ref_lo,hi,signature)
            if actual!=[json.loads(payload) for _,payload in ref_rows]:
                raise ValueError("Independent reference differs: backfill or calculation mismatch")
            counts={k:0 for k in CHANNELS}
            complete=0
            for b in buckets:
                values={**b["aligned_values"],**{k:v["mean_kw"] for k,v in b["channels"].items()}}
                for k in CHANNELS:
                    counts[k]+=values[k] is not None
                complete+=all(values[k] is not None for k in CHANNELS)
            median=statistics.median(durations)
            print("REFERENCE_EXACT_1H=PASS")
            print(json.dumps({"hours":hours,"axis_points":len(buckets),
                 "complete_all_eight":complete,"missing_any":len(buckets)-complete,
                 "valid_by_channel":counts,"source_signature":signature,
                 "build_seconds":round(build_seconds,3),
                 "sqlite_read_median_ms":round(median*1000,3),
                 "sqlite_read_max_ms":round(max(durations)*1000,3),
                 "shared_axis":"PASS"},sort_keys=True))
            if median>0.5 or not complete:
                raise ValueError("Shadow performance or coverage gate failed")
            print("MYSQL_WRITES=0")
            print("LIVE_API_CHANGES=0")
            print("RAKURS_V103_SHADOW=PASS")
        finally:
            db.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sqlite",required=True,type=Path)
    p.add_argument("--hours",type=int,choices=(24,72),default=24)
    args=p.parse_args()
    run(args.sqlite,args.hours)
