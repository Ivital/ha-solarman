"""Read-only, resumable inventory of missing CURRENT decoder evidence.

Keyset traversal by poll primary key, not a global anti-join/view scan.
Candidate fields are not proven decodable; replay must recheck raw frames,
mapping, identity, value, and write conflicts. No database writes or Modbus.
"""
import argparse
from collections import Counter
import time

from . import decoder_worker as worker
from . import historical_replay as replay

MAX_PAGES=128


def inspect_page(db,after,through=None,limit=128,core_only=False):
    if type(after) is not int or after<0 or type(limit) is not int or not 1<=limit<=128:
        raise ValueError("Invalid inventory bounds")
    if through is not None and (type(through) is not int or through<after):
        raise ValueError("Invalid upper bound")
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")
        row=cur.fetchone()
        if not row:
            raise ValueError("Missing decoder checkpoint")
        upper=row["last_poll_id"] if through is None else through
        if upper>row["last_poll_id"] or upper<after:
            raise ValueError("Inventory exceeds stable decoder checkpoint")
        cur.execute("SELECT id FROM rakurs_modbus_poll_runs WHERE id>%s AND id<=%s "
                    "ORDER BY id LIMIT %s",(after,upper,limit))
        polls=tuple(r["id"] for r in cur.fetchall())
        if not polls:
            db.rollback()
            return {"after_poll":upper,"through_poll":upper,"polls":0,"frames":0,
                    "missing_fields":0,"candidate_frames":[]}
        cur.execute(replay.BINDINGS_SQL)
        bindings=cur.fetchall()
        if not bindings or len(bindings)>1248:
            raise ValueError("Unexpected binding count")
        # Only metadata needed here; verified raw bytes are fetched during replay.
        cur.execute("SELECT f.id AS frame_id,p.id AS poll_id,p.device_id,p.slave_id,"
                    "f.captured_at_utc,f.function_code,f.start_address,f.requested_count "
                    "FROM rakurs_modbus_poll_runs p JOIN rakurs_modbus_frames f "
                    "ON p.id=f.poll_id AND p.device_id=f.device_id "
                    "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                    "WHERE p.id IN ("+replay.marks(polls)+") AND p.quality='good' "
                    "AND f.status='ok' AND p.slave_id=p.device_id "
                    "AND p.device_id IN (1,2) AND p.transport IN ('gateway','modbus-tcp') "
                    "AND f.function_code IN (3,4) AND p.ingest_source IN "+worker.SOURCE_SQL+
                    " ORDER BY p.id,f.sequence_no LIMIT "+str(replay.MAX_FRAMES+1),polls)
        frames=cur.fetchall()
        if len(frames)>replay.MAX_FRAMES:
            raise ValueError("Frame page overflow")
        existing=replay.existing_evidence(cur,tuple(f["frame_id"] for f in frames))
        shapes={}
        missing=[]
        for frame in frames:
            shape=tuple(frame[k] for k in ("device_id","function_code","start_address","requested_count"))
            if shape not in shapes:
                shapes[shape]=replay.candidates(bindings,frame,set(),core_only)
            fields=replay.candidates(shapes[shape],frame,existing,core_only)
            if fields:
                missing.append({"frame_id":frame["frame_id"],"poll_id":frame["poll_id"],
                                "device_id":frame["device_id"],"at":frame["captured_at_utc"],
                                "missing_fields":len(fields),
                                "core_fields":sum(b["field_key"] in replay.CORE for b in fields)})
    db.rollback()
    return {"after_poll":polls[-1],"through_poll":upper,"polls":len(polls),"frames":len(frames),
            "missing_fields":sum(r["missing_fields"] for r in missing),"candidate_frames":missing}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after-poll",type=int,default=0)
    parser.add_argument("--through-poll",type=int)
    parser.add_argument("--pages",type=int,default=32)
    parser.add_argument("--poll-limit",type=int,default=128)
    parser.add_argument("--max-seconds",type=int,default=60)
    parser.add_argument("--core-only",action="store_true")
    args=parser.parse_args()
    if not (1<=args.pages<=MAX_PAGES and 1<=args.poll_limit<=128 and 1<=args.max_seconds<=300
            and args.after_poll>=0 and (args.through_poll is None or args.through_poll>=args.after_poll)):
        parser.error("Invalid inventory bounds")
    cursor=args.after_poll
    upper=args.through_poll
    totals=Counter()
    started=time.monotonic()
    for _ in range(args.pages):
        if time.monotonic()-started>=args.max_seconds:
            break
        db=worker.connect()
        try:
            page=inspect_page(db,cursor,upper,args.poll_limit,args.core_only)
        except BaseException:
            try:db.rollback()
            except Exception:pass
            raise
        finally:
            db.close()
        cursor,upper=page["after_poll"],page["through_poll"]
        totals.update({k:page[k] for k in ("polls","frames","missing_fields")})
        totals["candidate_frames"]+=len(page["candidate_frames"])
        replay.emit("INVENTORY_PAGE",page)
        if cursor>=upper:
            break
        time.sleep(.15)
    replay.emit("INVENTORY_SUMMARY",{"after_poll":cursor,"through_poll":upper,
                "complete":upper is not None and cursor>=upper,"stats":dict(totals)})
    print("MYSQL_WRITES=0")
    print("HISTORICAL_INVENTORY=PASS")


if __name__=="__main__":
    main()
