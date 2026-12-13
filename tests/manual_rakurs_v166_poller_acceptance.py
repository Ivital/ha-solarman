#!/usr/bin/env python3
"""Bounded post-deployment cadence gate; archived metadata only, no device IO."""
import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone

from standalone import app as m
from standalone.archive_integrity import selected_words
from manual_rakurs_v166_register_cadence import SQL, LIMIT, classify, gap_stats


def emit(key, data):
    print(key, json.dumps(data, default=str, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-epoch", type=int, required=True)
    args = parser.parse_args()
    started = datetime.fromtimestamp(args.start_epoch, timezone.utc).replace(tzinfo=None)
    passed = True
    with m.app.app_context():
        db = m.conn()
        try:
            with db.cursor() as c:
                c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                c.execute("SELECT UTC_TIMESTAMP(6) AS now_utc")
                hi = c.fetchone()["now_utc"]
                lo = max(started + timedelta(seconds=30), hi - timedelta(minutes=6))
                if (hi - lo).total_seconds() < 350:
                    raise RuntimeError("Insufficient post-start observation")
                emit("WINDOW", dict(from_utc=lo, to_utc=hi, seconds=(hi-lo).total_seconds(),
                                    wire_replayed=False))
                for slot in (1,2):
                    c.execute(SQL,(slot,lo,hi,LIMIT+1))
                    rows = c.fetchall()
                    if len(rows)>LIMIT:
                        raise RuntimeError("Query bound exceeded")
                    outcomes = Counter()
                    good = []
                    for row in rows:
                        state = classify(row,slot)
                        outcomes[state]+=1
                        if state=="archived_success_metadata":
                            good.append(row)
                    emit("TRANSPORT",dict(slot=slot,polls=len(rows),outcomes=dict(outcomes)))
                    for name, words, exact in (("CLOCK",(62,63,64),(61,4)),
                            ("REGISTER_551",(551,),(545,8)),
                            ("CORE",tuple(range(584,709)),(584,125))):
                        matching = [r for r in good if r["function_code"]==3
                                    and r["start_address"]<=min(words)
                                    and max(words)<r["start_address"]+r["requested_count"]]
                        stamps = sorted(set(r["captured_at_utc"] for r in matching))
                        stats = gap_stats(stamps,lo,hi,120)
                        exact_count = sum((r["start_address"],r["requested_count"])==exact
                                          for r in matching)
                        minimum = 20 if name=="CORE" else 3
                        ok = (len(stamps)>=minimum and stats["max_s"] is not None
                              and stats["max_s"]<=120 and stats["initial_edge_s"]<=120
                              and stats["final_edge_s"]<=120)
                        if name=="CORE":
                            ok = ok and stats["p95_s"] is not None and stats["p95_s"]<=20
                        else:
                            ok = ok and exact_count>=2
                        passed = passed and ok
                        emit("CADENCE",dict(slot=slot,name=name,exact_span_successes=exact_count,
                                            stats=stats,result="PASS" if ok else "REVIEW"))
                    found=set()
                    for field in m.latest_modbus_fields(slot):
                        words=selected_words(field)
                        if field.get("binding_fc")!=3 or words not in ([62,63,64],[551]):
                            continue
                        found.add(tuple(words))
                        age=field.get("age_seconds")
                        ok=bool(field.get("physical_verified")) and age is not None and 0<=age<=120
                        passed=passed and ok
                        emit("DECODED_FRESHNESS",dict(slot=slot,key=field["field_key"],
                             name=field["field_name"],words=words,age_seconds=age,
                             verified=field["physical_verified"],result="PASS" if ok else "REVIEW"))
                    if found!={(62,63,64),(551,)}:
                        passed=False
                        emit("FIELD_COVERAGE",dict(slot=slot,found=sorted(found),result="REVIEW"))
        finally:
            db.rollback()
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("G7=OPEN")
    print("V166_POLLER_FRESHNESS_ACCEPTANCE="+("PASS" if passed else "REVIEW"))
    return 0 if passed else 3


if __name__=="__main__":
    raise SystemExit(main())
