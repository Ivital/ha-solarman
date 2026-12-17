"""V1063: residual identity and live freshness audit; read-only, no hardware."""
from bisect import bisect_left,bisect_right
from collections import Counter,defaultdict
from datetime import datetime,timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
from standalone import app
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone import historical_bulk as bulk,historical_replay as replay
from standalone.verified_decode import (parse_json,approved_identity_variants,
    decode_binding,dashboard_value)

DIGEST="c4f443bf4a8e3f97719177a8b776dd56629b0a0db14f593b6ec18b301dc70395"
ADDRESSES=(3,4,5,6,7,11,12,14,15,17,18,19,20)
COUNTS={"proposed_same_profile":350,"equivalent_values_revision_ambiguous":67,
    "startup_future_only_review":14,"unapproved_identity_quarantine":68,"pf_document_only":5}
def canonical(v):
    return json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=False,default=str)
def emit(tag,**v):
    print(tag,canonical(v),flush=True)
def require(ok,msg):
    if not ok:raise ValueError(msg)
def profiles(b):
    return [(parse_json(b["identity_words_json"]),b["mapping_revision"]),
            *approved_identity_variants(b)]
def decode(b,f,identity):
    x=decode_binding(b,f,identity)
    if not x or x["state"]!="good":return None
    return dict(field=x["value_decimal"],text=x["value_text"],words=x["words"],
        revision=x["mapping_revision"],signal=dashboard_value(x["value_decimal"],
        b["field_unit"],b["signal_unit"]) if b["signal_id"] is not None else None)
def observed(timeline,f):
    stamp=f["captured_at_utc"];sides={"before":{},"after":{}};proof={}
    for a in ADDRESSES:
        times=timeline.times[a];i=bisect_left(times,stamp);j=bisect_right(times,stamp)
        proof[str(a)]={}
        for side,k in (("before",i-1),("after",j)):
            if not 0<=k<len(times):continue
            r=timeline.rows[a][k];word=timeline.source(f,a,r)
            sides[side][str(a)]=word
            proof[str(a)][side]=dict(frame=r["frame_id"],poll=r["poll_id"],
                at=r["observed_at_utc"],age_s=abs((times[k]-stamp).total_seconds()),
                value=word if a not in range(3,8) else "redacted")
        for r in timeline.rows[a][i:j]:
            timeline.source(f,a,r)
    return sides,proof

def residual(c,rows,checkpoint):
    c.execute(replay.BINDINGS_SQL)
    bs={(b["device_id"],b["field_id"]):b for b in c.fetchall()}
    grouped=defaultdict(list)
    for r in rows:
        if r["classification"] not in ("proposed_same_profile","pf_document_only"):
            grouped[r["frame"]].append(r)
    require(len(grouped)==13,"residual frame count")
    counts=Counter()
    for fid,rs in sorted(grouped.items()):
        c.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
        raw=c.fetchone();require(raw is not None,"missing frame")
        f=verified_frame(c,raw);stamp=f["captured_at_utc"];d=f["device_id"]
        require(f["poll_id"]<=checkpoint and f["slave_id"]==d,"frame admission")
        # Wider diagnostic window than V1062; no authorization to extrapolate.
        timeline=bulk.Timeline(c,d,stamp-timedelta(minutes=15),stamp+timedelta(minutes=15),ADDRESSES,
            horizon=timedelta(seconds=900))
        sides,proof=observed(timeline,f)
        strict=identity_for(c,f,set(ADDRESSES))
        all_ts=[x["at"] for a in proof.values() for x in a.values()]
        lo=min(all_ts,default=stamp);hi=max(all_ts,default=stamp)
        transitions={};intervening=0
        for a in ADDRESSES:
            vals=[]
            for rr in timeline.rows[a]:
                if lo<=rr["observed_at_utc"]<=hi:
                    value=timeline.source(f,a,rr);intervening+=1
                    if not vals or vals[-1][1]!=value:
                        vals.append((rr["frame_id"],value))
            if a not in range(3,8) and len(vals)>1:transitions[str(a)]=vals
        emit("V1063_FRAME",frame=fid,device=d,at=stamp,classification=rs[0]["classification"],
            strict_addresses=sorted(strict),strict_nonserial={k:v for k,v in strict.items() if int(k) not in range(3,8)},
            nearest=proof,intervening_observations=intervening,observed_transitions=transitions)
        for r in rs:
            b=bs[d,r["field_id"]]
            require((r["device"],r["poll"],datetime.fromisoformat(r["at_utc"]),r["field"],r["signal_id"])==
                (d,f["poll_id"],stamp,b["field_key"],b["signal_id"]),"target mismatch")
            c.execute("SELECT frame_id,poll_id,mapping_revision FROM rakurs_decoded_evidence WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",
                (d,b["field_id"],stamp))
            existing=c.fetchone()
            candidates=[]
            for words,rev in profiles(b):
                x=decode(b,f,words)
                if x is not None:
                    candidates.append(dict(revision=rev,decoded=x,
                        differs_before=[k for k,v in sides["before"].items() if words.get(k)!=v],
                        differs_after=[k for k,v in sides["after"].items() if words.get(k)!=v],
                        differs_strict=[k for k,v in strict.items() if words.get(k)!=v]))
            numeric={canonical({k:v for k,v in x["decoded"].items() if k!="revision"}) for x in candidates}
            counts[r["classification"]]+=1
            emit("V1063_FIELD",frame=fid,device=d,field_id=b["field_id"],field=b["field_key"],
                signal_id=b["signal_id"],classification=r["classification"],existing=existing,
                strict_decoded=decode(b,f,strict),approved_profiles=candidates,
                all_approved_values_equal=bool(candidates) and len(numeric)==1,
                write_authorized=False)
    return counts

def freshness(c,end,checkpoint):
    start=end-timedelta(hours=6)
    for d in (1,2):
        for a in ADDRESSES:
            c.execute("SELECT frame_id,poll_id,observed_at_utc,raw_uint16 FROM rakurs_modbus_register_samples FORCE INDEX (ix_raw_register_device_time) "
                "WHERE device_id=%s AND function_code=3 AND register_address=%s AND observed_at_utc>=%s AND observed_at_utc<=%s "
                "AND poll_id<=%s AND quality='good' AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                "ORDER BY observed_at_utc,poll_id,frame_id LIMIT 20001",(d,a,start,end,checkpoint))
            rr=c.fetchall();require(len(rr)<=20000,"freshness overflow")
            times=[x["observed_at_utc"] for x in rr]
            gaps=[(b-a).total_seconds() for a,b in zip(times,times[1:])]
            emit("V1063_FRESHNESS",device=d,address=a,observations=len(rr),
                first=times[0] if times else None,last=times[-1] if times else None,
                max_internal_gap_s=max(gaps,default=None),gaps_over_300=sum(x>300 for x in gaps),
                stale_at_end_s=(end-times[-1]).total_seconds() if times else None,
                distinct_words=sorted({x["raw_uint16"] for x in rr}) if a not in range(3,8) else "redacted",
                window_start=start,window_end=end)

def main():
    p=Path(sys.argv[1]);lines=p.read_text(encoding="utf-8").splitlines()
    rows=[json.loads(x.split(" ",1)[1]) for x in lines if x.startswith("V1062_MANIFEST_ROW ")]
    require("V1062_MANIFEST_AUDIT=COMPLETE" in lines and len(rows)==504 and
        sha256(canonical(rows).encode()).hexdigest()==DIGEST and Counter(r["classification"] for r in rows)==COUNTS,
        "manifest changed")
    db=app.open_db()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=5000")
            c.execute("SET SESSION TRANSACTION READ ONLY")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            c.execute("SELECT last_poll_id,UTC_TIMESTAMP(6) AS now_utc FROM rakurs_decoder_progress WHERE id=1")
            x=c.fetchone();cp=x["last_poll_id"];end=x["now_utc"]
            require(cp>=1619199,"checkpoint regressed")
            emit("V1063_SCOPE",checkpoint=cp,now_utc=end,manifest_sha256=DIGEST)
            counts=residual(c,rows,cp)
            require(sum(counts.values())==149,"field count")
            freshness(c,end,cp)
            db.rollback()
            emit("V1063_SUMMARY",counts=counts,write_authorized=False,live_policy_changed=False,
                freshness_scope="13 identity addresses per device, last 6 hours, raw rows through checkpoint")
            print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1063_IDENTITY_AUDIT=COMPLETE",flush=True)
    finally:
        db.rollback();db.close()
if __name__=="__main__":main()
