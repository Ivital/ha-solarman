"""Explicit, bounded historical replay. Default is read-only planning.

Use the existing decoder's verified_frame, identity_for and write_decoded_frame.
No changes to mapping, historical timestamps, raw archive or live checkpoint.
The optional bracket audit is diagnostic ONLY; never supplied to decode_binding.
"""
import argparse
from collections import Counter
from datetime import timedelta
import json
import os
import time

from . import decoder_worker as worker
from .verified_decode import binding_span, decode_binding, parse_json, write_decoded_frame, approved_mapping_revisions

CORE=frozenset(("p3_0155","p3_0156","p3_0184","p3_0211","p3_0220"))
BINDINGS_SQL=("SELECT b.*,f.field_key,f.unit AS field_unit,s.unit AS signal_unit "
    "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
    "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
    "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
    "JOIN rakurs_parallel_members m ON m.device_id=d.id "
    "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
    "AND m.member_verified=1 AND m.transport_verified=1")
MAX_POLLS=128
MAX_FRAMES=512
MAX_PAGES=32
BRACKET_HORIZON=timedelta(hours=1)


def marks(items):
    if not items:
        raise ValueError("Empty SQL ID list")
    return ",".join(["%s"]*len(items))


def candidates(bindings,raw,existing,core_only=False):
    """Only eligible fields lacking exact current evidence in this frame."""
    return [b for b in bindings
            if (not core_only or b["field_key"] in CORE)
            and b["device_id"]==raw["device_id"]
            and b["function_code"]==raw["function_code"]
            and raw["start_address"]<=b["start_address"]
            and b["start_address"]+binding_span(b)<=raw["start_address"]+raw["requested_count"]
            and not any((raw["frame_id"],b["field_id"],revision,b["signal_id"],
                         raw["poll_id"],raw["device_id"],raw["captured_at_utc"]) in existing
                        for revision in approved_mapping_revisions(b))]


def bracket_audit(cur,frame,expected,cache):
    """Report nearest verified identity words on both sides, not authorization."""
    stamp=frame["captured_at_utc"]
    output=[]
    for address,value in sorted(expected.items()):
        sides=[]
        for before in (True,False):
            lo,hi=(stamp-BRACKET_HORIZON,stamp) if before else (stamp,stamp+BRACKET_HORIZON)
            order="DESC" if before else "ASC"
            cur.execute("SELECT r.frame_id FROM rakurs_modbus_register_samples r "
                        "WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=%s "
                        "AND r.observed_at_utc BETWEEN %s AND %s AND r.quality='good' "
                        "AND r.ingest_source IN "+worker.SOURCE_SQL+
                        " ORDER BY r.observed_at_utc "+order+",r.poll_id "+order+
                        ",r.frame_id "+order+" LIMIT 1",(frame["device_id"],address,lo,hi))
            row=cur.fetchone()
            if not row:
                sides.append(None)
                continue
            fid=row["frame_id"]
            if fid not in cache:
                cur.execute(worker.FRAME_SQL+"WHERE f.id=%s",(fid,))
                source=cur.fetchone()
                if not source:
                    raise ValueError("Missing identity frame")
                cache[fid]=worker.verified_frame(cur,source)
            source=cache[fid]
            if source["device_id"]!=frame["device_id"] or source["slave_id"]!=frame["slave_id"]:
                raise ValueError("Identity source mismatch")
            offset=address-source["start_address"]
            if not 0<=offset<len(source["words"]):
                raise ValueError("Identity offset mismatch")
            sides.append({"frame_id":fid,"matches":source["words"][offset]==value,
                "age_seconds":abs((source["captured_at_utc"]-stamp).total_seconds())})
        output.append({"address":address,"before":sides[0],"after":sides[1]})
    return output


def existing_evidence(cur,ids):
    if not ids:
        return set()
    cur.execute("SELECT e.frame_id,e.field_id,e.mapping_revision,e.signal_id,"
                "e.poll_id,e.device_id,e.observed_at_utc "
                "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
                "STRAIGHT_JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id "
                "AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc "
                "WHERE e.frame_id IN ("+marks(ids)+") AND s.quality='good' "
                "AND s.ingest_source='rakurs_verified_decoder' LIMIT "+str(len(ids)*624+1),ids)
    rows=cur.fetchall()
    if len(rows)>len(ids)*624:
        raise ValueError("Evidence overflow")
    return {(r["frame_id"],r["field_id"],r["mapping_revision"],r["signal_id"],
             r["poll_id"],r["device_id"],r["observed_at_utc"]) for r in rows}


def emit(label,value):
    print(label,json.dumps(value,default=str,ensure_ascii=False),flush=True)


def page(db,*,after=0,through=None,frame_ids=(),apply=False,core_only=False,brackets=False,poll_limit=MAX_POLLS):
    """One transaction, bounded by explicit poll or frame IDs."""
    if not 1<=poll_limit<=MAX_POLLS or len(frame_ids)>32:
        raise ValueError("Replay page limit")
    if brackets and (apply or not frame_ids):
        raise ValueError("Brackets are explicit-frame read-only diagnostics")
    stats=Counter()
    changes=[]
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        if apply:
            db.begin()
        else:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        # Serialize a short write transaction with the existing live decoder.
        # No checkpoint update is issued, even on successful replay.
        cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1"+(" FOR UPDATE" if apply else ""))
        position=cur.fetchone()
        if not position:
            raise ValueError("Decoder checkpoint missing")
        checkpoint=position["last_poll_id"]
        upper=checkpoint if through is None else min(through,checkpoint)
        cur.execute(BINDINGS_SQL)
        bindings=cur.fetchall()
        if not bindings or len(bindings)>1248:
            raise ValueError("Unexpected binding count")
        if frame_ids:
            cur.execute(worker.FRAME_SQL+"WHERE f.id IN ("+marks(frame_ids)+") ORDER BY p.id,f.sequence_no",frame_ids)
            frames=cur.fetchall()
            if len(frames)!=len(frame_ids) or any(f["poll_id"]>upper for f in frames):
                raise ValueError("Frame missing or not behind live checkpoint")
            cursor=after
        else:
            cur.execute("SELECT id FROM rakurs_modbus_poll_runs WHERE id>%s AND id<=%s "
                        "ORDER BY id LIMIT %s",(after,upper,poll_limit))
            ids=tuple(r["id"] for r in cur.fetchall())
            cursor=ids[-1] if ids else upper
            stats["polls"]=len(ids)
            frames=[]
            if ids:
                cur.execute(worker.FRAME_SQL+"WHERE p.id IN ("+marks(ids)+") "
                    "AND p.quality='good' AND f.status='ok' AND p.ingest_source IN "+worker.SOURCE_SQL+
                    " AND f.function_code IN (3,4) ORDER BY p.id,f.sequence_no LIMIT "+str(MAX_FRAMES+1),ids)
                frames=cur.fetchall()
        if len(frames)>MAX_FRAMES:
            raise ValueError("Frame page overflow")
        stats["frames"]=len(frames)
        existing=existing_evidence(cur,tuple(f["frame_id"] for f in frames))
        cache={}
        for raw in frames:
            missing=candidates(bindings,raw,existing,core_only)
            if not missing:
                continue
            stats["candidate_frames"]+=1
            stats["missing_fields"]+=len(missing)
            frame=worker.verified_frame(cur,raw)
            expected={}
            for b in missing:
                for k,v in parse_json(b["identity_words_json"]).items():
                    k=int(k)
                    if k in expected and expected[k]!=v:
                        raise ValueError("Conflicting binding identity")
                    expected[k]=v
            identity=worker.identity_for(cur,frame,set(expected))
            decoded=[(b,decode_binding(b,frame,identity)) for b in missing]
            good=[(b,v) for b,v in decoded if v and v["state"]=="good"]
            stats["strict_decodable_fields"]+=len(good)
            stats["identity_missing_fields"]+=sum(v is None for b,v in decoded)
            stats["rejected_value_fields"]+=sum(v is not None and v["state"]!="good" for b,v in decoded)
            detail={"frame_id":frame["frame_id"],"slot":frame["device_id"],
                    "at":frame["captured_at_utc"],"missing_fields":len(missing),
                    "strict_decodable":len(good),"identity_words":len(identity),
                    "required_identity_words":len(expected)}
            if brackets:
                proof=bracket_audit(cur,frame,expected,cache)
                matched=sum(all(x[side] is not None and x[side]["matches"]
                                for side in ("before","after")) for x in proof)
                detail.update(bracketed_words=matched,fully_bracketed=matched==len(expected),
                              bracket_evidence=proof)
                stats["fully_bracketed_frames"]+=int(matched==len(expected))
            if apply and good:
                # The existing writer rejects conflicting evidence and never overwrites.
                n=write_decoded_frame(db,frame,good)
                if n!=len(good):
                    raise ValueError("Unexpected existing evidence; replay aborted")
                stats["written"]+=n
                changes.append({"frame_id":frame["frame_id"],"at":frame["captured_at_utc"],"fields":n})
            if frame_ids:
                emit("REPLAY_FRAME",detail)
    if apply:
        db.commit()
    else:
        db.rollback()
    return {"after_poll":cursor,"through_poll":upper,"stats":dict(stats),"changes":changes}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--frame-ids",type=int,nargs="+")
    p.add_argument("--after-poll",type=int,default=0)
    p.add_argument("--through-poll",type=int)
    p.add_argument("--pages",type=int,default=1)
    p.add_argument("--poll-limit",type=int,default=MAX_POLLS)
    p.add_argument("--core-only",action="store_true")
    p.add_argument("--brackets",action="store_true")
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    if (not 1<=args.pages<=MAX_PAGES or not 1<=args.poll_limit<=MAX_POLLS
            or args.after_poll<0 or args.through_poll is not None and args.through_poll<args.after_poll
            or args.frame_ids and (len(set(args.frame_ids))!=len(args.frame_ids) or min(args.frame_ids)<=0)
            or args.brackets and (args.apply or not args.frame_ids)):
        p.error("Invalid replay bounds")
    if args.apply and (os.getenv("RAKURS_HISTORICAL_REPLAY_APPROVED")!="YES"
                       or not args.frame_ids or len(args.frame_ids)>32):
        p.error("Explicit approval and at most 32 frame IDs required for writes")
    if args.frame_ids and len(args.frame_ids)>128:
        p.error("At most 128 explicit frame IDs")
    cursor=args.after_poll
    through=args.through_poll
    total=Counter()
    # Fresh connections per page, never reuse a failed SQL connection.
    groups=[tuple(args.frame_ids[i:i+8]) for i in range(0,len(args.frame_ids),8)] if args.frame_ids else [()]*args.pages
    for ids in groups:
        db=worker.connect()
        try:
            result=page(db,after=cursor,through=through,frame_ids=ids,apply=args.apply,
                        core_only=args.core_only,brackets=args.brackets,poll_limit=args.poll_limit)
        except BaseException:
            try:db.rollback()
            except Exception:pass
            raise
        finally:
            try:db.close()
            except Exception:pass
        cursor=result["after_poll"]
        through=result["through_poll"]
        total.update(result["stats"])
        emit("REPLAY_PAGE",result)
        if not args.frame_ids and cursor>=through:
            break
        time.sleep(.15)
    emit("REPLAY_SUMMARY",{"after_poll":cursor,"through_poll":through,"stats":dict(total),
                            "mode":"apply" if args.apply else "plan"})
    print("DECODER_CHECKPOINT_MODIFIED=NO")
    print("HISTORICAL_REPLAY=PASS")


if __name__=="__main__":
    main()
