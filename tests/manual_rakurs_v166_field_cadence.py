#!/usr/bin/env python3
"""Read-only field-level comparison of latest decoder evidence and archived frame metadata."""
import json
from collections import Counter
from datetime import timedelta
from standalone import app as m
from standalone.archive_integrity import address_inventory, register_policy_report
from manual_rakurs_v166_register_cadence import SQL, LIMIT, classify


def emit(key, data):
    print(key, json.dumps(data, default=str, ensure_ascii=False), flush=True)


def main():
    with m.app.app_context():
        db=m.conn()
        try:
            with db.cursor() as c:
                c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                c.execute("SELECT UTC_TIMESTAMP(6) AS now_utc")
                hi=c.fetchone()["now_utc"]
                lo=hi-timedelta(hours=2)
                for slot in (1,2):
                    fields=m.latest_modbus_fields(slot)
                    m.modbus_coverage(fields)
                    address_inventory(fields)
                    register_policy_report(fields)
                    latest={}
                    count=0
                    for start in (lo,lo+timedelta(hours=1)):
                        end=min(hi,start+timedelta(hours=1))
                        c.execute(SQL,(slot,start,end,LIMIT+1))
                        rows=c.fetchall()
                        if len(rows)>LIMIT:
                            raise ValueError("Hourly archive exceeds query bound")
                        count+=len(rows)
                        for row in rows:
                            if classify(row,slot)!="archived_success_metadata":
                                continue
                            key=tuple(row[k] for k in ("function_code","start_address","requested_count"))
                            old=latest.get(key)
                            if old is None or (row["captured_at_utc"],row["frame_id"])>(old["captured_at_utc"],old["frame_id"]):
                                latest[key]=row
                    stats=Counter()
                    for f in fields:
                        words=f["selected_words"]
                        policy=f["register_policy"]
                        if not f["binding_active"]:
                            continue
                        if not words:
                            stats["unresolved_binding"]+=1
                            emit("FIELD_REVIEW",dict(slot=slot,key=f["field_key"],state="unresolved_binding"))
                            continue
                        candidates=[r for (fc,a,n),r in latest.items() if fc==f["binding_fc"] and a<=min(words) and max(words)<a+n]
                        raw=max(candidates,key=lambda r:(r["captured_at_utc"],r["frame_id"]),default=None)
                        stamp=f["observed_at_utc"]
                        if stamp is not None and stamp>hi:
                            state="outside_snapshot_cutoff"
                        elif raw is None:
                            state="no_recent_covering_frame"
                        elif stamp is None:
                            state="covering_frame_without_field_record"
                        elif raw["captured_at_utc"]>stamp:
                            state="newer_covering_frame"
                        elif raw["captured_at_utc"]==stamp:
                            state="same_capture_time"
                        else:
                            state="field_newer_than_candidate"
                        stats[state]+=1
                        age=(hi-stamp).total_seconds() if stamp is not None else None
                        raw_age=(hi-raw["captured_at_utc"]).total_seconds() if raw else None
                        budget=policy["limit_seconds"]
                        emit("FIELD_CADENCE",dict(slot=slot,key=f["field_key"],name=f["field_name"],words=words,
                             fc=f["binding_fc"],policy=policy,field_at=stamp,field_age_s=age,
                             verified=bool(f["physical_verified"]),field_frame=f["evidence_frame_id"],
                             candidate_at=raw["captured_at_utc"] if raw else None,
                             candidate_age_s=raw_age,candidate_frame=raw["frame_id"] if raw else None,
                             candidate_poll=raw["poll_id"] if raw else None,
                             candidate_range=[raw["start_address"],raw["requested_count"]] if raw else None,
                             lag_s=(raw["captured_at_utc"]-stamp).total_seconds() if raw and stamp else None,
                             candidate_within_budget=0<=raw_age<=budget if raw_age is not None and budget is not None else None,
                             state=state))
                    emit("FIELD_CADENCE_SLOT",dict(slot=slot,cutoff_utc=hi,window_start_utc=lo,
                         archive_polls=count,active_fields=sum(bool(f["binding_active"]) for f in fields),
                         states=dict(stats),wire_replayed=False,decoder_eligibility_verified=False))
        finally:
            db.rollback()
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("RAKURS_V166_FIELD_CADENCE_AUDIT=COMPLETE G7=OPEN")


if __name__=="__main__":
    main()
