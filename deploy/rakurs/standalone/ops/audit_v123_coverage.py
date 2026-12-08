#!/usr/bin/env python3
"""Read-only, bounded audit of captured register coverage and decoder gaps.

No Modbus traffic, no approval of mappings, no MySQL writes. A complete
archived raw frame is structural evidence, not independent CRC verification
or proof of register semantics. Only a recent 15-minute window is examined.
"""
import json
import re
from collections import Counter,defaultdict
from datetime import timedelta
from pathlib import Path

from standalone import app as web

WINDOW_MINUTES=15
FRAME_LIMIT=3000
SOURCES=("rakurs_full_scan","rakurs_poll_worker")


def emit(label,value):
    print(label,json.dumps(value,ensure_ascii=False,default=str),flush=True)


def parse_json(value):
    return json.loads(value) if isinstance(value,(str,bytes)) else value


def register_sets(row):
    sets=parse_json(row["register_sets_json"])
    if not isinstance(sets,list):
        raise ValueError("Invalid register sets")
    result=[]
    for group in sets:
        if not isinstance(group,list) or any(type(a) is not int or not 0<=a<=65535 for a in group):
            raise ValueError("Invalid register group")
        if group:
            result.append(set(group))
    return result


def raw_state(sets,spans,seen):
    if not sets:
        return "no_direct_register_set"
    if any(group<=span for group in sets for span in spans):
        return "catalog_set_in_one_recent_fc3_frame"
    if any(group<=seen for group in sets):
        return "catalog_set_spread_across_recent_frames"
    if any(group&seen for group in sets):
        return "partial_catalog_address_coverage"
    return "no_recent_catalog_address_coverage"


def audit_slot(cur,device,catalog,reference,lo,hi):
    did=device["id"]
    slot=device["slot_no"]
    def query(sql,args=()):
        assert sql.startswith("SELECT ")
        cur.execute(sql,args)
        return list(cur.fetchall())
    frames=query(
        "SELECT f.id,f.function_code,f.start_address,f.requested_count,f.status,"
        "f.exception_code,f.error_code,f.captured_at_utc,p.quality,p.ingest_source,"
        "fp.poll_id AS fingerprint_poll_id "
        "FROM rakurs_modbus_frames f FORCE INDEX (ix_modbus_frames_device_time) "
        "JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE f.device_id=%s AND f.captured_at_utc>=%s AND f.captured_at_utc<%s "
        "ORDER BY f.captured_at_utc,f.id LIMIT %s",(did,lo,hi,FRAME_LIMIT+1))
    if len(frames)>FRAME_LIMIT:
        raise RuntimeError("Frame window exceeds audit cap")
    spans=defaultdict(Counter)
    seen=defaultdict(set)
    complete_sets=set()
    incomplete=0
    errors=Counter()
    eligible={}
    for f in frames:
        fc,start,count=f["function_code"],f["start_address"],f["requested_count"]
        spans[(fc,start,count)][f["status"]]+=1
        if f["status"]!="ok":
            errors[(fc,start,count,f["exception_code"],f["error_code"])]+=1
        elif (fc in (3,4) and start is not None and count is not None
                and 1<=count<=125 and f["quality"]=="good"
                and f["ingest_source"] in SOURCES and f["fingerprint_poll_id"] is not None):
            eligible[f["id"]]=f
    raw={}
    ids=list(eligible)
    for i in range(0,len(ids),128):
        chunk=ids[i:i+128]
        for r in query(
            "SELECT r.frame_id,COUNT(*) AS n,COUNT(DISTINCT r.register_address) AS unique_n,"
            "MIN(r.register_address) AS lo,MAX(r.register_address) AS hi,"
            "SUM(r.device_id=f.device_id AND r.poll_id=f.poll_id "
            "AND r.function_code=f.function_code AND r.observed_at_utc=f.captured_at_utc "
            "AND r.quality='good' AND r.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker')) AS valid_n "
            "FROM rakurs_modbus_register_samples r FORCE INDEX (fk_raw_register_frame) "
            "JOIN rakurs_modbus_frames f ON f.id=r.frame_id "
            "WHERE r.frame_id IN ("+",".join(["%s"]*len(chunk))+") GROUP BY r.frame_id",tuple(chunk)):
            raw[r["frame_id"]]=r
    for fid,f in eligible.items():
        r=raw.get(fid,{})
        n,start,fc=f["requested_count"],f["start_address"],f["function_code"]
        if r.get("n")==r.get("unique_n")==r.get("valid_n")==n and r.get("lo")==start and r.get("hi")==start+n-1:
            seen[fc].update(range(start,start+n))
            complete_sets.add((fc,start,n))
        else:
            incomplete+=1
    emit("FRAME_SUMMARY",{"slot":slot,"frames":len(frames),"status":dict(Counter(f["status"] for f in frames)),
          "eligible_register_frames":len(eligible),"structurally_incomplete":incomplete,
          "raw_addresses_by_fc":{str(fc):len(a) for fc,a in seen.items()}})
    for (fc,start,count),statuses in spans.items():
        emit("SPAN",{"slot":slot,"fc":fc,"start":start,"count":count,"status":dict(statuses)})
    for k,n in errors.items():
        emit("FRAME_ERROR",{"slot":slot,"fc":k[0],"start":k[1],"count":k[2],"exception":k[3],"error":k[4],"n":n})

    bindings={r["field_key"]:r for r in query(
        "SELECT f.field_key,b.enabled,b.function_code,b.start_address,b.word_count,"
        "s.signal_key,b.mapping_revision "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.device_id=%s",(did,))}
    cadence={}
    # Indexed bounded evidence by each actual frame. Group once in Python.
    stamps=defaultdict(set)
    for i in range(0,len(ids),128):
        chunk=ids[i:i+128]
        for r in query(
            "SELECT e.field_id,e.observed_at_utc,e.mapping_revision,e.signal_id "
            "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
            "WHERE e.frame_id IN ("+",".join(["%s"]*len(chunk))+") AND e.device_id=%s",
            (*chunk,did)):
            stamps[(r["field_id"],r["mapping_revision"])].add(r["observed_at_utc"])
    for row in catalog:
        b=bindings.get(row["field_key"])
        if b:
            ts=sorted(stamps.get((row["id"],b["mapping_revision"]),()))
            gaps=sorted((v-u).total_seconds() for u,v in zip(ts,ts[1:]))
            cadence[row["field_key"]]={"n":len(ts),"first":ts[0] if ts else None,
                "last":ts[-1] if ts else None,"median_gap_s":gaps[len(gaps)//2] if gaps else None,
                "max_gap_s":gaps[-1] if gaps else None}
    latest=web.latest_modbus_fields(did)
    coverage=web.modbus_coverage(latest)
    bykey={r["field_key"]:r for r in latest}
    if set(bykey)!={r["field_key"] for r in catalog}:
        raise RuntimeError("Catalog mismatch")
    emit("FIELD_COVERAGE",{"slot":slot,**coverage})
    classes=Counter()
    missing=Counter()
    bms=[]
    frame_sets=[set(range(a,a+n)) for fc,a,n in complete_sets if fc==3]
    for row in catalog:
        k=row["field_key"]
        v=bykey[k]
        b=bindings.get(k)
        groups=register_sets(row)
        state=raw_state(groups,frame_sets,seen[3])
        if row["derived"]:
            state="derived_field_not_direct_mapping"
        if b and b["enabled"]:
            binding_state="enabled"
        elif b:
            binding_state="disabled"
        else:
            binding_state="absent"
        classes[(v["coverage_state"],binding_state,state)]+=1
        if v["coverage_state"]=="missing":
            missing[state]+=1
        entry={"slot":slot,"key":k,"name":row["field_name"],"group":row["group_name"],
               "unit":row["unit"],"register_sets":[sorted(a) for a in groups],
               "derived":bool(row["derived"]),"coverage":v["coverage_state"],"binding":binding_state,
               "catalog_raw_state":state,"age_s":v["age_seconds"],"last":v["observed_at_utc"],
               "binding_span": [b["function_code"],b["start_address"],b["word_count"]] if b else None,
               "signal":b["signal_key"] if b else None,"cadence":cadence.get(k)}
        emit("FIELD",entry)
        if re.search(r"bms|battery|cell|soh|акб", " ".join(str(x or "") for x in (row["field_name"],row["group_name"],b["signal_key"] if b else "")),re.I):
            bms.append(entry)
    emit("FIELD_CLASS_COUNTS",{"slot":slot,"classes":[{"coverage":k[0],"binding":k[1],"raw":k[2],"n":n} for k,n in sorted(classes.items())]})
    emit("MISSING_BREAKDOWN",{"slot":slot,"counts":dict(missing)})
    emit("BMS_FIELDS",{"slot":slot,"fields":bms})
    origin=Counter((r["origin"],r["kind"],"observed" if r["address"] in seen[3] else "not_in_window") for r in reference)
    emit("REFERENCE_COVERAGE",{"slot":slot,"counts":[{"origin":k[0],"kind":k[1],"state":k[2],"n":n} for k,n in sorted(origin.items())]})
    emit("REFERENCE_NOT_IN_WINDOW",{"slot":slot,"addresses":[r["address"] for r in reference if r["address"] not in seen[3]]})
    return coverage


def main():
    reference=json.loads((Path(web.__file__).parent/"static/register-reference-v1053.json").read_text(encoding="utf-8"))["entries"]
    with web.app.app_context():
        db=web.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=5000")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
                hi=cur.fetchone()["utc"]
                lo=hi-timedelta(minutes=WINDOW_MINUTES)
                devices=web.parallel_registered_devices()
                assert len(devices)==2 and {d["slot_no"] for d in devices}=={1,2}
                cur.execute("SELECT id,field_key,group_name,field_name,unit,derived,register_sets_json FROM rakurs_modbus_fields ORDER BY id LIMIT 701")
                catalog=list(cur.fetchall())
                assert len(catalog)==624 and len(reference)==1280
                emit("WINDOW",{"start_utc":lo,"end_utc":hi,"minutes":WINDOW_MINUTES,
                      "catalog_fields":len(catalog),"reference_addresses":len(reference)})
                for d in devices:
                    audit_slot(cur,d,catalog,reference,lo,hi)
                print("RAKURS_V123_ARCHIVE_COVERAGE=COMPLETE",flush=True)
        finally:
            db.rollback()


if __name__=="__main__":
    main()
