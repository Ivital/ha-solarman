"""V91 read-only acceptance of newly captured and decoded physical frames.

No direct gateway access; wait only for the existing commissioned poller and
decoder. A candidate must have all four battery fields on one wire frame.
"""
import argparse
from datetime import datetime,timedelta
from time import monotonic,sleep
from .decoder_worker import connect
from .review_v88_4_evidence import emit,read_rows
from .review_v90_energy_balance import EXPECTED,read_frames

BATTERY_KEYS={"p3_0154","p3_0155","p3_0156","p3_0160"}
AC_KEYS={"p3_0184","p3_0194","p3_0211","p3_0220"}

def complete_evidence(cur,device,frame_id,keys,span):
    rows=read_rows(cur,"SELECT k.field_key FROM rakurs_decoded_evidence e "
        "JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id "
        "AND b.mapping_revision=e.mapping_revision AND b.enabled=1 "
        "JOIN rakurs_modbus_fields k ON k.id=e.field_id "
        "JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.device_id=e.device_id "
        "AND f.poll_id=e.poll_id AND f.captured_at_utc=e.observed_at_utc "
        "WHERE e.device_id=%s AND e.frame_id=%s AND b.serial_number=%s "
        "AND f.function_code=3 AND f.start_address=%s AND f.requested_count=%s",
        (device["id"],frame_id,device["serial_number"],*span))
    return keys<={r["field_key"] for r in rows}

def closest_complete(ac,battery,max_seconds=15):
    candidates=[]
    for a in ac:
        for b in battery:
            if "vi_sum_w" not in b:continue
            lag=abs((a["stamp"]-b["stamp"]).total_seconds())
            if lag<=max_seconds:candidates.append((a,b,lag))
    return min(candidates,key=lambda row:(row[2],-row[0]["frame_id"],-row[1]["frame_id"])) if candidates else None

def snapshot(db,since):
    with db.cursor() as cur:
        cur.execute("START TRANSACTION READ ONLY")
        now=read_rows(cur,"SELECT UTC_TIMESTAMP(6) AS t")[0]["t"]
        devices=read_rows(cur,"SELECT d.id,d.serial_number,m.slot_no,m.modbus_address "
            "FROM rakurs_devices d JOIN rakurs_parallel_members m ON m.device_id=d.id "
            "WHERE d.kind='inverter' AND m.member_kind='physical' AND m.member_verified=1 "
            "AND m.transport_verified=1 ORDER BY m.slot_no")
        if len(devices)!=2 or {d["slot_no"]:(d["serial_number"],d["modbus_address"]) for d in devices}!=EXPECTED:
            raise ValueError("Unexpected physical pair")
        result={}
        for d in devices:
            ac=read_frames(cur,d,"ac",since,now,12)
            bat=read_frames(cur,d,"battery",since,now,12)
            a=[r for r in ac if complete_evidence(cur,d,r["frame_id"],AC_KEYS,(604,105))]
            b=[r for r in bat if "vi_sum_w" in r and complete_evidence(cur,d,r["frame_id"],BATTERY_KEYS,(587,8))]
            pair=closest_complete(a,b)
            emit("V91_DEVICE",slot=d["slot_no"],ac_complete=len(a),battery_complete=len(b),
                 pair_lag_seconds=pair[2] if pair else None)
            if pair:result[d["slot_no"]]=pair
    db.rollback()
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mark",action="store_true")
    parser.add_argument("--since",type=datetime.fromisoformat)
    parser.add_argument("--timeout",type=int,default=300,choices=range(1,601))
    args=parser.parse_args()
    db=connect()
    try:
        if args.mark:
            with db.cursor() as cur:
                print(read_rows(cur,"SELECT UTC_TIMESTAMP(6) AS t")[0]["t"].isoformat(timespec="microseconds"))
            db.rollback()
            return
        if args.since is None or args.since.tzinfo is not None:
            parser.error("--since requires naive server UTC timestamp")
        deadline=monotonic()+args.timeout
        while True:
            pairs=snapshot(db,args.since)
            if len(pairs)==2:
                for slot,(a,b,lag) in pairs.items():
                    emit("V91_COHERENT_PHYSICAL",slot=slot,ac_frame=a["frame_id"],battery_frame=b["frame_id"],
                         ac_utc=a["stamp"],battery_utc=b["stamp"],lag_seconds=lag,
                         pv_w=a["pv_w"],load_w=a["load"][3],grid_w=a["grid"][3],
                         volts=b["volts"],soc=b["soc"],battery_w=b["power_w"],
                         current_591_a=b["current_591_a"],current_594_a=b["current_594_a"],
                         vi_sum_w=b["vi_sum_w"])
                stamps=[r["stamp"] for a,b,_ in pairs.values() for r in (a,b)]
                emit("V91_PAIR_SPAN",span_seconds=(max(stamps)-min(stamps)).total_seconds(),
                     physical_aggregate_verified=False)
                print("RAKURS_V91_COHERENT_CAPTURE=PASS",flush=True)
                return
            if monotonic()>=deadline:raise RuntimeError("Missing complete new decoded AC/battery pair")
            sleep(min(10,max(0,deadline-monotonic())))
    finally:db.close()

if __name__=="__main__":main()
