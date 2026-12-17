"""Explicit retrospective identity policy, separate from live decoding.

Actual measured words are unchanged. Identity is inferred only from matching
verified observations bracketing the historical frame within 600 seconds.
The residual risk of an unobserved device/firmware change is acknowledged.
A companion provenance record commits atomically with each restored field.
"""
import argparse
from collections import Counter
import json
import os
import time

from . import historical_replay as replay
from . import decoder_worker as worker
from .verified_decode import decode_binding, parse_json, write_decoded_frame

POLICY="historical_bracket_600_v1"
LIMIT_SECONDS=600
V1062_POLICY="historical_bracket_v1062_900_v1"
V1062_LIMIT_SECONDS=900
IDENTITY_ADDRESSES=frozenset((3,4,5,6,7,11,12,14,15,17,18,19,20))


def accepted_identity(frame,expected,proof,cache,*,policy=POLICY):
    """Check actual source frames, not the diagnostic flags alone."""
    # Extended policy is admitted only by the exact-manifest web import gate.
    limits={POLICY:LIMIT_SECONDS,V1062_POLICY:V1062_LIMIT_SECONDS}
    if policy not in limits:return None
    if set(expected)!=IDENTITY_ADDRESSES or any(type(v) is not int or not 0<=v<=65535
                                               for v in expected.values()):
        return None
    if frame["device_id"] not in (1,2) or frame["slave_id"]!=frame["device_id"]:
        return None
    if frame["transport"] not in ("gateway","modbus-tcp"):
        return None
    if len(proof)!=len(expected) or {x["address"] for x in proof}!=set(expected):
        return None
    stamp=frame["captured_at_utc"]
    oldest=latest=stamp
    sources=[]
    identity={}
    for item in proof:
        address=item["address"]
        detail={"address":address,"expected_word":expected[address]}
        for side in ("before","after"):
            record=item[side]
            if not record or record["matches"] is not True:
                return None
            source=cache.get(record["frame_id"])
            if not source or source["frame_id"]!=record["frame_id"] or any(
                source[k]!=frame[k] for k in ("device_id","slave_id","serial_number","transport")
            ) or source["function_code"]!=3:
                return None
            at=source["captured_at_utc"]
            if side=="before":
                if not at<stamp or not source["poll_id"]<frame["poll_id"]:
                    return None
                oldest=min(oldest,at)
            else:
                if not stamp<at or not frame["poll_id"]<source["poll_id"]:
                    return None
                latest=max(latest,at)
            offset=address-source["start_address"]
            if not 0<=offset<len(source["words"]) or source["words"][offset]!=expected[address]:
                return None
            detail[side]={"frame_id":source["frame_id"],"poll_id":source["poll_id"],
                          "observed_at_utc":at.isoformat()+"Z","raw_uint16":source["words"][offset]}
        sources.append(detail)
        identity[str(address)]=expected[address]
    span=(latest-oldest).total_seconds()
    if not 0<span<=limits[policy]:
        return None
    return identity,{"policy":policy,"span_seconds":span,"frame_id":frame["frame_id"],
                     "poll_id":frame["poll_id"],"device_id":frame["device_id"],
                     "slave_id":frame["slave_id"],"observed_at_utc":stamp.isoformat()+"Z",
                     "sources":sources}


def process(db,fid,*,apply=False,core_only=True):
    """One historical frame per transaction; live checkpoint never modified."""
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        if apply:
            db.begin()
        else:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")
        checkpoint=cur.fetchone()
        if not checkpoint:
            raise ValueError("Missing checkpoint")
        cur.execute(worker.FRAME_SQL+"WHERE f.id=%s",(fid,))
        raw=cur.fetchone()
        if not raw or raw["poll_id"]>checkpoint["last_poll_id"]:
            raise ValueError("Frame not behind checkpoint")
        cur.execute(replay.BINDINGS_SQL+" AND b.device_id=%s",(raw["device_id"],))
        bindings=cur.fetchall()
        missing=replay.candidates(bindings,raw,replay.existing_evidence(cur,(fid,)),core_only)
        detail={"frame_id":fid,"slot":raw["device_id"],"at":raw["captured_at_utc"],
                "missing":len(missing),"eligible":0,"written":0,"policy":POLICY}
        if not missing:
            db.rollback()
            return dict(detail,state="already_present_or_no_binding")
        frame=worker.verified_frame(cur,raw)
        expected={}
        for b in missing:
            for k,v in parse_json(b["identity_words_json"]).items():
                k=int(k)
                if k in expected and expected[k]!=v:
                    raise ValueError("Conflicting identity mapping")
                expected[k]=v
        strict=worker.identity_for(cur,frame,set(expected))
        if any(expected[int(k)]!=v for k,v in strict.items()):
            db.rollback()
            return dict(detail,state="identity_conflict")
        cache={}
        proof=replay.bracket_audit(cur,frame,expected,cache)
        accepted=accepted_identity(frame,expected,proof,cache)
        if accepted is None:
            db.rollback()
            return dict(detail,state="insufficient_brackets")
        identity,provenance=accepted
        decoded=[(b,decode_binding(b,frame,identity)) for b in missing]
        good=[(b,v) for b,v in decoded if v and v["state"]=="good"]
        detail.update(eligible=len(good),span_seconds=provenance["span_seconds"],
                      rejected=len(missing)-len(good),
                      fields=[b["field_key"] for b,v in good])
        if not good:
            db.rollback()
            return dict(detail,state="value_rejected")
        if not apply:
            db.rollback()
            return dict(detail,state="eligible")
        # Serialize just the short write phase with live decoding.
        cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
        if cur.fetchone()["last_poll_id"]<frame["poll_id"]:
            raise ValueError("Checkpoint moved backwards")
        # Lock the relevant binding rows and confirm the selected revisions
        # remain enabled. Never change a binding or replace existing evidence.
        for b,v in good:
            cur.execute("SELECT mapping_revision,enabled,signal_id FROM rakurs_decoder_bindings "
                        "WHERE device_id=%s AND field_id=%s FOR SHARE",
                        (b["device_id"],b["field_id"]))
            rows=cur.fetchall()
            if len(rows)!=1 or rows[0]["enabled"]!=1 or rows[0]["mapping_revision"]!=b["mapping_revision"] or rows[0]["signal_id"]!=b["signal_id"]:
                raise ValueError("Binding changed during replay")
        n=write_decoded_frame(db,frame,good)
        if n!=len(good):
            raise ValueError("Concurrent or conflicting decoded evidence")
        proof_json=json.dumps(provenance,sort_keys=True,separators=(",",":"))
        for b,v in good:
            cur.execute("INSERT INTO rakurs_historical_replay_evidence "
                        "(frame_id,field_id,device_id,poll_id,observed_at_utc,mapping_revision,"
                        "policy,proof_json,replayed_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))",
                        (fid,b["field_id"],frame["device_id"],frame["poll_id"],
                         frame["captured_at_utc"],b["mapping_revision"],POLICY,proof_json))
            if cur.rowcount!=1:
                raise ValueError("Missing retrospective provenance")
        db.commit()
        return dict(detail,state="restored",written=n)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--frame-ids",nargs="+",type=int,required=True)
    p.add_argument("--all-fields",action="store_true")
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    if not 1<=len(args.frame_ids)<=128 or min(args.frame_ids)<=0 or len(set(args.frame_ids))!=len(args.frame_ids):
        p.error("Expected 1-128 unique positive frame IDs")
    if args.apply and os.getenv("RAKURS_HISTORICAL_BRACKET_APPROVED")!="YES":
        p.error("Explicit historical policy approval required")
    totals=Counter()
    for fid in args.frame_ids:
        db=worker.connect()
        try:
            row=process(db,fid,apply=args.apply,core_only=not args.all_fields)
        except BaseException:
            try:db.rollback()
            except Exception:pass
            raise
        finally:
            try:db.close()
            except Exception:pass
        replay.emit("HISTORICAL_IDENTITY_FRAME",row)
        totals.update({"frames":1,"missing_fields":row["missing"],"eligible_fields":row["eligible"],
                       "written_fields":row["written"],"state_"+row["state"]:1})
        time.sleep(.10)
    replay.emit("HISTORICAL_IDENTITY_SUMMARY",{"policy":POLICY,"mode":"apply" if args.apply else "plan",
                                             "stats":dict(totals)})
    print("DECODER_CHECKPOINT_MODIFIED=NO")
    print("HISTORICAL_IDENTITY_REPLAY=PASS")


if __name__=="__main__":
    main()
