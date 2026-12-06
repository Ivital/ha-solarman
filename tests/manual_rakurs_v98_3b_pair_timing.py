"""Audit archived request-start timestamps, not physical simultaneity.
No new Modbus traffic. Two bounded UTC intervals in one read-only snapshot.
"""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median
from time import monotonic
from standalone.app import open_db
from standalone.paired_snapshot import ORDER, MAX_PAIR_SKEW, MAX_BATCH_SKEW

def emit(label,d):
    print(label,json.dumps(d,default=str,ensure_ascii=False),flush=True)

def stats(values):
    v=sorted(values)
    if not v:return None
    return {"n":len(v),"min":round(v[0],6),"median":round(median(v),6),
            "p95":round(v[(95*len(v)+99)//100-1],6),"max":round(v[-1],6)}

def analyze(rows,lo,hi,label):
    groups=defaultdict(list)
    for r in rows:
        if re.fullmatch(r"v96p_[0-9a-f]{32}_0[1-8]",r["poll_uid"]):
            groups[r["poll_uid"].rsplit("_",1)[0]].append(r)
    states=Counter()
    metrics=defaultdict(list)
    violations=Counter()
    worst=[]
    for batch,frames in groups.items():
        frames.sort(key=lambda r:r["poll_uid"])
        # SQL includes guard bands; count only batches beginning in the core window.
        first=frames[0]["captured_at_utc"]
        if not lo<=first<hi:continue
        if len(frames)!=8 or [r["poll_uid"] for r in frames]!=[f"{batch}_{i:02d}" for i in range(1,9)]:
            states["incomplete"]+=1
            continue
        if [(r["device_id"],r["start_address"],r["requested_count"]) for r in frames]!=list(ORDER):
            states["layout_mismatch"]+=1
            continue
        if any(r["status"]!="ok" or r["quality"]!="good" or r["function_code"]!=3 or r["ingest_source"]!="rakurs_full_scan" for r in frames):
            states["bad_frame"]+=1
            continue
        stamps=[r["captured_at_utc"] for r in frames]
        if stamps!=sorted(stamps):
            states["nonmonotone"]+=1
            continue
        span=(stamps[-1]-stamps[0]).total_seconds()
        pairs=[(stamps[i+1]-stamps[i]).total_seconds() for i in (0,2,4,6)]
        bms=(stamps[2]-stamps[0]).total_seconds()
        reasons=[]
        if span>MAX_BATCH_SKEW:reasons.append("batch_span")
        if bms>5:reasons.append("battery_to_bms")
        for name,v in zip(("battery","bms","ac","load"),pairs):
            metrics[name].append(v)
            if v>MAX_PAIR_SKEW:reasons.append(name+"_pair")
        metrics["batch_span"].append(span)
        metrics["battery_to_bms"].append(bms)
        for i in range(7):
            metrics[f"gap_{i+1}_{i+2}"].append((stamps[i+1]-stamps[i]).total_seconds())
        states["unaligned" if reasons else "timing_aligned"]+=1
        violations.update(reasons)
        if reasons:
            worst.append({"batch_id":batch,"first_utc":first,"span_s":span,"pair_skews_s":pairs,
                "reasons":reasons,"frames":[{"slot":r["device_id"],"register":r["start_address"],
                "stamp":r["captured_at_utc"],"offset_s":(r["captured_at_utc"]-first).total_seconds()}
                for r in frames]})
    emit("PAIR_TIMING_WINDOW",{"label":label,"start_utc":lo,"end_utc":hi,"rows":len(rows),
        "states":states,"violations":violations,"seconds":{k:stats(v) for k,v in metrics.items()}})
    for row in sorted(worst,key=lambda r:max(r["span_s"]/MAX_BATCH_SKEW,max(r["pair_skews_s"])/MAX_PAIR_SKEW),reverse=True)[:5]:
        emit("UNALIGNED_BATCH",row)

def main():
    started=monotonic()
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=2500")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS now")
            now=cur.fetchone()["now"]
            windows=[
                ("incident",datetime(2026,12,6,23,24),datetime(2026,12,6,23,31)),
                ("recent",now-timedelta(minutes=10,seconds=20),now-timedelta(seconds=20))]
            sql=("SELECT p.poll_uid,p.device_id,p.quality,p.ingest_source,"
                 "f.id AS frame_id,f.captured_at_utc,f.function_code,f.start_address,f.requested_count,f.status "
                 "FROM rakurs_modbus_poll_runs p JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
                 "WHERE p.observed_at_utc BETWEEN %s AND %s AND LEFT(p.poll_uid,5)='v96p_' "
                 "ORDER BY p.observed_at_utc,p.id LIMIT 2001")
            for label,lo,hi in windows:
                cur.execute(sql,(lo-timedelta(seconds=15),hi+timedelta(seconds=15)))
                rows=list(cur.fetchall())
                assert len(rows)<=2000,"audit row limit"
                analyze(rows,lo,hi,label)
            # The exact batch was seen twice without a balance, then with it.
            # received_at_utc is a DB insertion timestamp, NOT commit visibility.
            batch="v96p_3a3087b7ebab81e063a699f71c98bf07"
            uids=tuple(f"{batch}_{i:02d}" for i in range(1,9))
            marks=",".join(["%s"]*8)
            cur.execute("SELECT p.poll_uid,p.device_id,p.created_at_utc,f.id AS frame_id,"
                        "f.captured_at_utc,f.start_address FROM rakurs_modbus_poll_runs p "
                        "JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
                        "WHERE p.poll_uid IN ("+marks+") ORDER BY p.poll_uid LIMIT 9",uids)
            frames=list(cur.fetchall())
            assert len(frames)==8,"incident batch frame count"
            ids=tuple(r["frame_id"] for r in frames)
            by_id={r["frame_id"]:r for r in frames}
            cur.execute("SELECT e.frame_id,e.device_id,f.field_key,sg.signal_key,"
                        "s.observed_at_utc,s.received_at_utc,s.quality,s.ingest_source "
                        "FROM rakurs_decoded_evidence e JOIN rakurs_modbus_fields f ON f.id=e.field_id "
                        "JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id AND s.field_id=e.field_id "
                        "AND s.observed_at_utc=e.observed_at_utc LEFT JOIN rakurs_signals sg ON sg.id=e.signal_id "
                        "WHERE e.frame_id IN ("+marks+") ORDER BY e.frame_id,f.field_key LIMIT 2001",ids)
            evidence=list(cur.fetchall())
            assert len(evidence)<=2000,"evidence row limit"
            grouped=defaultdict(list)
            for e in evidence:
                grouped[e["frame_id"]].append(e)
            insert_lags=[]
            for f in frames:
                items=grouped[f["frame_id"]]
                good=[e for e in items if e["quality"]=="good" and e["ingest_source"]=="rakurs_verified_decoder"
                      and e["observed_at_utc"]==f["captured_at_utc"]]
                lags=[(e["received_at_utc"]-e["observed_at_utc"]).total_seconds() for e in good]
                insert_lags.extend(lags)
                fields=[]
                for e in good:
                    if e["field_key"] in ("p3_0156","p3_0211","p3_0220","p3_0179") or e["signal_key"]=="grid_power":
                        fields.append({"field":e["field_key"],"signal":e["signal_key"],
                            "insert_at_utc":e["received_at_utc"],
                            "insert_lag_s":(e["received_at_utc"]-e["observed_at_utc"]).total_seconds()})
                emit("INCIDENT_DECODE_FRAME",{"slot":f["device_id"],"register":f["start_address"],
                    "captured_utc":f["captured_at_utc"],"poll_created_utc":f["created_at_utc"],
                    "archive_insert_lag_s":(f["created_at_utc"]-f["captured_at_utc"]).total_seconds(),
                    "evidence_count":len(items),"good_evidence_count":len(good),
                    "decode_insert_lag_seconds":stats(lags),"balance_fields":fields})
            emit("INCIDENT_DECODE_SUMMARY",{"batch_id":batch,"frames":len(frames),
                "evidence_rows":len(evidence),"decode_insert_lag_seconds":stats(insert_lags)})
        emit("AUDIT_ELAPSED_SECONDS",round(monotonic()-started,3))
        print("PAIR_TIMING_AUDIT=COMPLETE",flush=True)
    finally:
        try:db.rollback()
        finally:db.close()

if __name__=="__main__":
    main()
