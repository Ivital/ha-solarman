"""Bounded bulk history recovery; never a live decoder or a Modbus client.

Read a shared identity timeline in a stable read-only transaction. Reuse
verified physical identity frames within that transaction only. Commit each
frame separately after rechecking the checkpoint, bindings and evidence.
No changes to raw data, mapping, checkpoint or live service configuration.
"""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import timedelta
import json
import os
from pathlib import Path
from time import monotonic, sleep

from . import decoder_worker as worker
from . import historical_replay as replay
from . import historical_identity_replay as retro
from .verified_decode import decode_binding, parse_json, write_decoded_frame

MAX_GROUP=32
MAX_SPAN=timedelta(minutes=5)
HORIZON=timedelta(seconds=retro.LIMIT_SECONDS)
STRICT=timedelta(seconds=300)
MAX_OBSERVATIONS=4096


def groups(rows):
    """A group never crosses a device or a five-minute time span."""
    batch=[]
    for row in rows:
        if batch and (len(batch)>=MAX_GROUP or row["device_id"]!=batch[0]["device_id"]
                      or row["at"]<batch[-1]["at"] or row["at"]-batch[0]["at"]>MAX_SPAN):
            yield batch
            batch=[]
        batch.append(row)
    if batch:
        yield batch


class Timeline:
    def __init__(self,cur,device,lo,hi,addresses,*,horizon=HORIZON):
        if horizon not in (HORIZON,timedelta(seconds=retro.V1062_LIMIT_SECONDS)):
            raise ValueError("Unsupported identity horizon")
        self.cur=cur
        self.device=device
        self.sources={}
        self.rows={}
        self.times={}
        for addr in sorted(addresses):
            cur.execute("SELECT r.frame_id,r.poll_id,r.observed_at_utc "
                        "FROM rakurs_modbus_register_samples r "
                        "WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=%s "
                        "AND r.observed_at_utc BETWEEN %s AND %s AND r.quality='good' "
                        "AND r.ingest_source IN "+worker.SOURCE_SQL+
                        " ORDER BY r.observed_at_utc,r.poll_id,r.frame_id LIMIT "+str(MAX_OBSERVATIONS+1),
                        (device,addr,lo-horizon,hi+horizon))
            rows=list(cur.fetchall())
            if len(rows)>MAX_OBSERVATIONS:
                raise ValueError("Identity timeline exceeds bounded observation count")
            self.rows[addr]=rows
            self.times[addr]=[r["observed_at_utc"] for r in rows]

    def nearest(self,addr,stamp,before,horizon):
        times=self.times[addr]
        pos=(bisect_right(times,stamp)-1 if before else bisect_left(times,stamp))
        if not 0<=pos<len(times) or abs(times[pos]-stamp)>horizon:
            return None
        return self.rows[addr][pos]

    def source(self,frame,addr,row):
        fid=row["frame_id"]
        if fid not in self.sources:
            self.cur.execute(worker.FRAME_SQL+"WHERE f.id=%s",(fid,))
            raw=self.cur.fetchone()
            if raw is None:
                raise ValueError("Missing identity source")
            self.sources[fid]=worker.verified_frame(self.cur,raw)
        src=self.sources[fid]
        if (src["device_id"]!=frame["device_id"] or src["slave_id"]!=frame["slave_id"]
            or src["function_code"]!=3 or src["poll_id"]!=row["poll_id"]
            or src["captured_at_utc"]!=row["observed_at_utc"]):
            raise ValueError("Identity source mismatch")
        offset=addr-src["start_address"]
        if not 0<=offset<len(src["words"]):
            raise ValueError("Identity source offset mismatch")
        return src["words"][offset]

    def strict(self,frame,addresses):
        stamp=frame["captured_at_utc"]
        identity={}
        for addr in addresses:
            row=self.nearest(addr,stamp,True,STRICT)
            if row is not None:
                identity[str(addr)]=self.source(frame,addr,row)
        return identity

    def brackets(self,frame,expected):
        stamp=frame["captured_at_utc"]
        proof=[]
        for addr,value in sorted(expected.items()):
            item={"address":addr}
            for side in ("before","after"):
                row=self.nearest(addr,stamp,side=="before",HORIZON)
                item[side]=None if row is None else {
                    "frame_id":row["frame_id"],
                    "matches":self.source(frame,addr,row)==value}
            proof.append(item)
        return retro.accepted_identity(frame,expected,proof,self.sources)


def expected_words(bindings):
    result={}
    for b in bindings:
        for k,v in parse_json(b["identity_words_json"]).items():
            k=int(k)
            if k in result and result[k]!=v:
                raise ValueError("Conflicting expected identity")
            result[k]=v
    return result


def plan(db,group,*,strict_only=False):
    ids=tuple(r["frame_id"] for r in group)
    if not 1<=len(ids)<=MAX_GROUP or len(ids)!=len(set(ids)):
        raise ValueError("Invalid frame group")
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        try:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")
            checkpoint=cur.fetchone()["last_poll_id"]
            cur.execute(worker.FRAME_SQL+"WHERE f.id IN ("+replay.marks(ids)+")",ids)
            raw={r["frame_id"]:r for r in cur.fetchall()}
            if set(raw)!=set(ids):
                raise ValueError("Missing candidate frame")
            device=group[0]["device_id"]
            for r in group:
                f=raw[r["frame_id"]]
                if (f["device_id"]!=device or f["poll_id"]!=r["poll_id"]
                    or f["captured_at_utc"]!=r["at"] or f["poll_id"]>checkpoint
                    or f["slave_id"]!=device or device not in (1,2)
                    or f["transport"] not in ("gateway","modbus-tcp")):
                    raise ValueError("Candidate metadata mismatch")
            lo=min(f["captured_at_utc"] for f in raw.values())
            hi=max(f["captured_at_utc"] for f in raw.values())
            if hi-lo>MAX_SPAN:
                raise ValueError("Group span overflow")
            cur.execute(replay.BINDINGS_SQL+" AND b.device_id=%s",(device,))
            bindings=cur.fetchall()
            if not bindings or len(bindings)>624:
                raise ValueError("Unexpected binding count")
            existing=replay.existing_evidence(cur,ids)
            missing={fid:replay.candidates(bindings,raw[fid],existing,False) for fid in ids}
            addresses=set().union(*(expected_words(bs) for bs in missing.values()))
            timeline=Timeline(cur,device,lo,hi,addresses)
            out=[]
            for fid in ids:
                bs=missing[fid]
                frame=worker.verified_frame(cur,raw[fid]) if bs else raw[fid]
                strict_good=[]
                retro_good=[]
                provenance=None
                reason="already_present"
                if bs:
                    expected=expected_words(bs)
                    strict=timeline.strict(frame,expected)
                    decoded=[(b,decode_binding(b,frame,strict)) for b in bs]
                    strict_good=[(b,v) for b,v in decoded if v and v["state"]=="good"]
                    pending=[b for b,v in decoded if v is None]
                    reason="strict_or_value_rejected"
                    if pending and not strict_only:
                        expect_pending=expected_words(pending)
                        if any(expect_pending[int(k)]!=v for k,v in strict.items()
                               if int(k) in expect_pending):
                            reason="identity_conflict"
                        else:
                            accepted=timeline.brackets(frame,expect_pending)
                            if accepted:
                                identity,provenance=accepted
                                decoded=[(b,decode_binding(b,frame,identity)) for b in pending]
                                retro_good=[(b,v) for b,v in decoded if v and v["state"]=="good"]
                                reason="bracket_or_value_rejected"
                            else:
                                reason="insufficient_brackets"
                out.append((frame,bs,strict_good,retro_good,provenance,reason))
            return out
        finally:
            db.rollback()


def partition_occupied(cur,frame,strict,bracket):
    """Quarantine occupied evidence keys; never rewrite or claim equivalence.

    Exact current evidence was already checked by the caller. A historical
    revision may be valid but is NOT evidence of the current mapping.
    All occupied keys remain unresolved in the current-revision accounting.
    """
    good=strict+bracket
    ids=tuple(b["field_id"] for b,v in good)
    if not ids:
        return strict,bracket,[]
    cur.execute("SELECT e.field_id,e.frame_id,e.poll_id,e.mapping_revision,e.signal_id,"
                "s.quality,s.ingest_source FROM rakurs_decoded_evidence e "
                "LEFT JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id "
                "AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc "
                "WHERE e.device_id=%s AND e.observed_at_utc=%s AND e.field_id IN ("+
                replay.marks(ids)+")",
                (frame["device_id"],frame["captured_at_utc"],*ids))
    rows=cur.fetchall()
    occupied={r["field_id"]:r for r in rows}
    if len(occupied)!=len(rows) or not set(occupied)<=set(ids):
        raise ValueError("Duplicate or unexpected occupied evidence")
    protected=[]
    for b,v in good:
        old=occupied.get(b["field_id"])
        if old is None:
            continue
        differences=[k for k in ("frame_id","poll_id") if old[k]!=frame[k]]
        differences.extend(k for k in ("mapping_revision","signal_id")
                           if old[k]!=(v["mapping_revision"] if k=="mapping_revision" else b[k]))
        sample_verified=(old["quality"]=="good" and old["ingest_source"]=="rakurs_verified_decoder")
        kind=("previous_revision" if differences==["mapping_revision"] and sample_verified
              else "other_occupied_evidence")
        protected.append({"field_id":b["field_id"],"field_key":b["field_key"],
                          "kind":kind,"differences":differences,
                          "existing":old,"proposed_revision":v["mapping_revision"],
                          "proposed_frame_id":frame["frame_id"],"proposed_poll_id":frame["poll_id"],
                          "proposed_signal_id":b["signal_id"],"proposed_raw_words":v["words"],
                          "proposed_value_decimal":v["value_decimal"],
                          "proposed_value_text":v["value_text"],
                          "equivalence_verified":False})
    return ([x for x in strict if x[0]["field_id"] not in occupied],
            [x for x in bracket if x[0]["field_id"] not in occupied],protected)


def apply_frame(db,item,protected=None):
    frame,missing,strict,bracket,proof,reason=item
    good=strict+bracket
    if not good:
        return 0,0
    db.begin()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            if cur.fetchone()["last_poll_id"]<frame["poll_id"]:
                raise ValueError("Checkpoint moved backwards")
            ids=tuple(b["field_id"] for b,v in good)
            cur.execute("SELECT * FROM rakurs_decoder_bindings WHERE device_id=%s AND field_id IN ("+
                        replay.marks(ids)+") FOR SHARE",(frame["device_id"],*ids))
            rows=cur.fetchall()
            by_field={b["field_id"]:b for b in rows}
            if len(rows)!=len(ids) or len(by_field)!=len(ids):
                raise ValueError("Binding set changed")
            for b,v in good:
                fresh=by_field[b["field_id"]]
                if fresh["enabled"]!=1 or any(b[k]!=value for k,value in fresh.items()):
                    raise ValueError("Binding changed after plan")
            # Confirm current joined mapping and unit metadata, not merely revision.
            cur.execute(replay.BINDINGS_SQL+" AND b.device_id=%s AND b.field_id IN ("+
                        replay.marks(ids)+")",(frame["device_id"],*ids))
            current=cur.fetchall()
            if len(current)!=len(good) or {b["field_id"]:b for b in current}!={b["field_id"]:b for b,v in good}:
                raise ValueError("Current mapping changed after plan")
            existing=replay.existing_evidence(cur,(frame["frame_id"],))
            still_missing=replay.candidates(current,frame,existing,False)
            if {b["field_id"] for b in still_missing}!=set(ids):
                raise ValueError("Evidence changed after plan; retry from fresh snapshot")
            strict,bracket,blocked=partition_occupied(cur,frame,strict,bracket)
            if blocked and protected is None:
                raise ValueError("Occupied evidence requires explicit quarantine reporting")
            good=strict+bracket
            if not good:
                db.rollback()
                if protected is not None:
                    protected.extend(blocked)
                return 0,0
            written=write_decoded_frame(db,frame,good)
            if written!=len(good):
                raise ValueError("Conflicting decoded evidence")
            if bracket:
                encoded=json.dumps(proof,sort_keys=True,separators=(",",":"))
                for offset in range(0,len(bracket),16):
                    chunk=bracket[offset:offset+16]
                    args=tuple(x for b,v in chunk for x in (
                        frame["frame_id"],b["field_id"],frame["device_id"],frame["poll_id"],
                        frame["captured_at_utc"],v["mapping_revision"],retro.POLICY,encoded))
                    cur.execute("INSERT INTO rakurs_historical_replay_evidence "
                        "(frame_id,field_id,device_id,poll_id,observed_at_utc,mapping_revision,policy,proof_json,replayed_at_utc) VALUES "+
                        ",".join(["(%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))"]*len(chunk)),args)
                    if cur.rowcount!=len(chunk):
                        raise ValueError("Historical provenance insert mismatch")
        db.commit()
        if protected is not None:
            protected.extend(blocked)
        return len(strict),len(bracket)
    except BaseException:
        db.rollback()
        raise


def main():
    from datetime import datetime
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidates",type=Path,required=True)
    p.add_argument("--after-frame",type=int,default=0)
    p.add_argument("--max-frames",type=int,default=128)
    p.add_argument("--max-seconds",type=int,default=60)
    p.add_argument("--strict-only",action="store_true",help="No after-frame identity inference; exact approved identity only")
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    if not 1<=args.max_frames<=2048 or not 1<=args.max_seconds<=180 or args.after_frame<0:
        p.error("Invalid work budget")
    if args.apply and os.getenv("RAKURS_HISTORICAL_BULK_APPROVED")!="YES":
        p.error("Explicit approval required")
    # File order is a stable deterministic work queue; preserve it exactly.
    rows=[]
    seen=set()
    reached=args.after_frame==0
    for line in args.candidates.read_text().splitlines():
        r=json.loads(line)
        fid=r["frame_id"]
        if fid in seen or r["device_id"] not in (1,2):
            raise ValueError("Invalid candidate queue")
        seen.add(fid)
        if not reached:
            reached=fid==args.after_frame
            continue
        r["at"]=datetime.fromisoformat(r["at"])
        if r["at"].tzinfo is not None:
            raise ValueError("Expected naive UTC candidate time")
        rows.append(r)
    if not reached:
        raise ValueError("Resume frame absent from queue")
    start=monotonic()
    totals=Counter()
    last=args.after_frame
    db=worker.connect()
    try:
        for batch in groups(rows[:args.max_frames]):
            if monotonic()-start>=args.max_seconds:
                break
            plans=plan(db,batch,strict_only=args.strict_only)
            for item in plans:
                if monotonic()-start>=args.max_seconds:
                    break
                f,missing,strict,bracket,proof,reason=item
                protected=[]
                a,b=apply_frame(db,item,protected) if args.apply else (0,0)
                strict_eligible=a if args.apply else len(strict)
                retro_eligible=b if args.apply else len(bracket)
                eligible=strict_eligible+retro_eligible
                remaining=len(missing)-(a+b if args.apply else eligible)
                if protected:
                    state="protected_existing_evidence"
                elif remaining==0:
                    state="restored" if eligible else "already_present"
                else:
                    state=reason
                detail={"frame_id":f["frame_id"],"device_id":f["device_id"],
                        "at":f["captured_at_utc"],"missing":len(missing),
                        "strict_eligible":strict_eligible,"retro_eligible":retro_eligible,
                        "strict_written":a,"retro_written":b,
                        "remaining":remaining,"protected_fields":protected,
                        "state":state,"decode_state":reason}
                replay.emit("BULK_FRAME",detail)
                last=f["frame_id"]
                totals.update({"frames":1,"missing":len(missing),"eligible":eligible,
                               "written":a+b,"remaining":detail["remaining"],
                               "protected_fields":len(protected)})
                sleep(.01)
    finally:
        db.close()
    replay.emit("BULK_SUMMARY",{"after_frame":last,"mode":"apply" if args.apply else "plan",
                "stats":dict(totals),"strict_only":args.strict_only,"elapsed_seconds":round(monotonic()-start,3),
                "pending_frames":len(rows)-totals["frames"]})
    print("DECODER_CHECKPOINT_MODIFIED=NO")
    print("HISTORICAL_BULK=PASS")


if __name__=="__main__":
    main()
