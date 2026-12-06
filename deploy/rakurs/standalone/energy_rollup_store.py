"""Explicit import of validated daily estimates into a dedicated derived table.

No DDL, automatic grants, archive changes or Modbus I/O. The caller must use
a separately provisioned TLS-only writer. Old bundles cannot replace newer
snapshots, and an equal timestamp with different content is a conflict.
"""
import argparse
import json
import os
import sys
from datetime import date,timedelta
from pathlib import Path

from .energy_period_rollup import SCHEMA,utc_value,utc_midnight,validate_report

TABLE="rakurs_energy_daily_rollups"
WRITER="rakurs_rollup_writer"
MAX_BUNDLE_BYTES=1024*1024
MAX_DAYS=3


def canonical(report):
    return json.dumps(report,default=str,sort_keys=True,separators=(",",":"),allow_nan=False)


def prepare(bundle):
    if bundle.get("schema")!=SCHEMA:
        raise ValueError("Unsupported bundle schema")
    snapshot=utc_value(bundle["as_of"])
    records=bundle["records"]
    if not isinstance(records,list) or not 1<=len(records)<=MAX_DAYS:
        raise ValueError("Expected one to three daily records")
    out=[]
    seen=set()
    signatures=set()
    for item in records:
        if item.get("schema")!=SCHEMA:
            raise ValueError("Unsupported daily schema")
        day=date.fromisoformat(item["date"])
        if day in seen:
            raise ValueError("Duplicate date")
        seen.add(day)
        lo=utc_midnight(day)
        hi=min(utc_midnight(day+timedelta(days=1)),snapshot)
        report=item["report"]
        signature,last,covered,totals=validate_report(report,lo,hi)
        if last!=hi:
            raise ValueError("Snapshot cutoff does not match bundle cutoff")
        signatures.add(signature)
        out.append((day,snapshot,last,signature,canonical(report)))
    if len(signatures)!=1:
        raise ValueError("Mixed source signatures")
    return sorted(out)


def store(db,bundle):
    records=prepare(bundle)
    counts={"inserted":0,"updated":0,"unchanged":0,"older_skipped":0}
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            now=cur.fetchone()["utc"]
            if any(r[1]>now for r in records):
                raise ValueError("Future snapshot")
            for row in records:
                day,snapshot,cutoff,signature,payload=row
                cur.execute("SELECT snapshot_utc,window_end_utc,source_signature,report_json "
                            "FROM "+TABLE+" WHERE local_day=%s FOR UPDATE",(day,))
                old=cur.fetchone()
                if old is None:
                    cur.execute("INSERT INTO "+TABLE+
                                " (local_day,snapshot_utc,window_end_utc,source_signature,report_json)"
                                " VALUES (%s,%s,%s,%s,%s)",row)
                    counts["inserted"]+=1
                elif old["snapshot_utc"]>snapshot:
                    counts["older_skipped"]+=1
                elif old["snapshot_utc"]==snapshot:
                    if (old["window_end_utc"]!=cutoff or old["source_signature"]!=signature
                            or json.loads(old["report_json"])!=json.loads(payload)):
                        raise ValueError("Conflicting equal snapshot timestamp")
                    counts["unchanged"]+=1
                else:
                    if old["window_end_utc"]>cutoff:
                        raise ValueError("Refusing cutoff regression")
                    cur.execute("UPDATE "+TABLE+
                                " SET snapshot_utc=%s,window_end_utc=%s,source_signature=%s,report_json=%s"
                                " WHERE local_day=%s",(snapshot,cutoff,signature,payload,day))
                    counts["updated"]+=1
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return counts


def read_records(query,start,end,as_of,signature):
    """Read only the selected calendar range and currently compatible source.

    Unavailable/missing rows are not substituted with zero. Rows newer than
    the requested cutoff cannot be used for historical as-of reconstruction.
    """
    if not start<end<=start+timedelta(days=366):
        raise ValueError("Invalid bounded date range")
    if not isinstance(signature,str) or len(signature)!=64:
        raise ValueError("Current source signature required")
    data=query("SELECT local_day,snapshot_utc,window_end_utc,source_signature,report_json FROM "
               +TABLE+" WHERE local_day >= %s AND local_day < %s AND source_signature=%s"
               " AND snapshot_utc <= %s ORDER BY local_day LIMIT 367",
               (start,end,signature,utc_value(as_of)))
    if len(data)>366:
        raise ValueError("Daily row limit exceeded")
    result=[]
    seen=set()
    for row in data:
        day=row["local_day"]
        if not start<=day<end or day in seen or row["source_signature"]!=signature:
            raise ValueError("Unexpected stored row")
        seen.add(day)
        snapshot=utc_value(row["snapshot_utc"])
        if snapshot>utc_value(as_of):
            raise ValueError("Future stored snapshot")
        lo=utc_midnight(day)
        hi=min(utc_midnight(day+timedelta(days=1)),snapshot)
        report=json.loads(row["report_json"])
        sig,last,_,_=validate_report(report,lo,hi)
        if sig!=signature or last!=hi or last!=utc_value(row["window_end_utc"]):
            raise ValueError("Stored provenance or cutoff mismatch")
        result.append({"schema":SCHEMA,"date":day.isoformat(),"report":report})
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("check","import"))
    parser.add_argument("bundle",type=Path)
    args=parser.parse_args()
    if str(args.bundle)=="-":
        raw=sys.stdin.buffer.read(MAX_BUNDLE_BYTES+1)
    else:
        with args.bundle.open("rb") as f:
            raw=f.read(MAX_BUNDLE_BYTES+1)
    if len(raw)>MAX_BUNDLE_BYTES:
        raise ValueError("Bundle exceeds size limit")
    bundle=json.loads(raw)
    records=prepare(bundle)
    if args.action=="check":
        print(json.dumps({"validated_days":[str(r[0]) for r in records],"mysql_writes":0}))
        return
    if os.environ.get("RAKURS_DB_USER")!=WRITER or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS")!="1":
        raise RuntimeError("Dedicated rollup writer and verified TLS required")
    from .app import open_db
    db=open_db()
    try:
        print(json.dumps(store(db,bundle)))
    finally:
        db.close()


if __name__=="__main__":
    main()
