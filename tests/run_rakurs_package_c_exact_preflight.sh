#!/usr/bin/env bash
# Exact package-C destination and provenance preflight. No writes or Modbus.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 && -f "$1" ]]
printf "%s  %s\n" d6c865df57474b351c08413ccef5c1815103fc576987f59c83eb2352e8603189 "$1" | sha256sum -c -
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - 3<"$1" <<'PY'
import json, os
from collections import Counter, defaultdict
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from standalone import app as web
from standalone.decoder_worker import FRAME_SQL, SOURCE_SQL, verified_frame, identity_for
from standalone.verified_decode import (parse_json,approved_identity_variants,binding_span,
                                        decode_binding,dashboard_value)
from pymysql.err import OperationalError

POLICY="historical_bracket_600_v1"
LIMIT_SECONDS=600
IDENTITY_ADDRESSES=frozenset((3,4,5,6,7,11,12,14,15,17,18,19,20))


def accepted_identity(frame,expected,proof,cache):
    """Check actual source frames, not the diagnostic flags alone."""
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
    if not 0<span<=LIMIT_SECONDS:
        return None
    return identity,{"policy":POLICY,"span_seconds":span,"frame_id":frame["frame_id"],
                     "poll_id":frame["poll_id"],"device_id":frame["device_id"],
                     "slave_id":frame["slave_id"],"observed_at_utc":stamp.isoformat()+"Z",
                     "sources":sources}



def emit(tag,**kw):
    print(tag,json.dumps(kw,default=str,ensure_ascii=False),flush=True)

package=defaultdict(list)
field_keys=set();signal_keys=set()
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        r=json.loads(line)
        if r["policy"]!="bracket_good_vacant" or r["proof"]["policy"]!=POLICY:
            raise ValueError("Unexpected policy")
        key=(r["device"],r["field_id"],r["at"])
        if key in field_keys:raise ValueError("Duplicate field")
        field_keys.add(key)
        if r["signal_id"] is not None:
            key=(r["device"],r["signal_id"],r["at"])
            if key in signal_keys:raise ValueError("Duplicate signal")
            signal_keys.add(key)
        package[r["frame_id"]].append(r)
assert (len(field_keys),len(signal_keys),len(package))==(352,227,28)
db=web.open_db()
errors=[];totals=Counter()
def query(sql,args=()):
    if not sql.startswith("SELECT "):raise ValueError("SELECT only")
    cur.execute(sql,args)
    return cur.fetchall()
def one(sql,args=()):
    rows=query(sql,args)
    if len(rows)!=1:raise ValueError("Expected one row")
    return rows[0]
def begin():
    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
def source(fid,cache):
    if fid not in cache:
        cache[fid]=verified_frame(cur,one(FRAME_SQL+"WHERE f.id=%s",(fid,)))
    return cache[fid]
def nearest(frame,addr,before,cache):
    stamp=frame["captured_at_utc"]
    # Wider search only to quantify missing proof. Eligibility remains 600 seconds.
    lo,hi=(stamp-timedelta(hours=1),stamp) if before else (stamp,stamp+timedelta(hours=1))
    op="<" if before else ">"
    order="DESC" if before else "ASC"
    rows=query("SELECT r.frame_id FROM rakurs_modbus_register_samples r "
        "WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=%s "
        "AND r.observed_at_utc BETWEEN %s AND %s AND r.observed_at_utc"+op+"%s "
        "AND r.quality='good' AND r.ingest_source IN "+SOURCE_SQL+
        " ORDER BY r.observed_at_utc "+order+",r.poll_id "+order+",r.frame_id "+order+" LIMIT 1",
        (frame["device_id"],addr,lo,hi,stamp))
    if not rows:return None
    x=source(rows[0]["frame_id"],cache)
    offset=addr-x["start_address"]
    if not 0<=offset<len(x["words"]):raise ValueError("Source register span mismatch")
    if any(x[k]!=frame[k] for k in ("device_id","slave_id","serial_number","transport")):
        raise ValueError("Source device identity mismatch")
    return {"frame_id":x["frame_id"],"poll_id":x["poll_id"],"at":x["captured_at_utc"],"word":x["words"][offset]}
def variants(b):
    return [(parse_json(b["identity_words_json"]),b["mapping_revision"]),*approved_identity_variants(b)]
def vacant_keys(frame,bs):
    did=frame["device_id"];at=frame["captured_at_utc"]
    def occupied(table,col,keys):
        out=set()
        for key in sorted(set(keys)):
            rows=query("SELECT "+col+" FROM "+table+" FORCE INDEX (PRIMARY)"
                       +" WHERE device_id=%s AND "+col+"=%s AND observed_at_utc=%s",
                       (did,key,at))
            if rows:out.add(key)
        return out
    fields=[b["field_id"] for b in bs]
    signals=[b["signal_id"] for b in bs if b["signal_id"] is not None]
    e=occupied("rakurs_decoded_evidence","field_id",fields)
    f=occupied("rakurs_modbus_field_samples","field_id",fields)
    s=occupied("rakurs_samples","signal_id",signals)
    return e,f,s


def same(a,b):
    return json.loads(json.dumps(a,default=str,sort_keys=True))==json.loads(json.dumps(b,default=str,sort_keys=True))

def check_frame(fid,rs):
    begin()
    try:
        frame=source(fid,{})
        did=frame["device_id"];at=frame["captured_at_utc"]
        if frame["poll_id"]>checkpoint:raise ValueError("Beyond decoder checkpoint")
        if any((r["device"],r["poll_id"],datetime.fromisoformat(r["at"]))!=(did,frame["poll_id"],at) for r in rs):
            raise ValueError("Frame package identity mismatch")
        bs=[by_key[(did,r["field_id"])] for r in rs]
        fields,evidence_present,signals=vacant_keys(frame,bs)
        if fields or evidence_present or signals:
            raise ValueError("Destination key occupied")
        for r in rs:
            old=query("SELECT frame_id,field_id FROM rakurs_historical_replay_evidence "
                      "WHERE frame_id=%s AND field_id=%s",(fid,r["field_id"]))
            if old:raise ValueError("Historical provenance key occupied")
        addresses={int(k) for b in bs for k in parse_json(b["identity_words_json"])}
        if addresses!=IDENTITY_ADDRESSES:raise ValueError("Unexpected identity addresses")
        strict=identity_for(cur,frame,addresses)
        cache={}
        pair={a:(nearest(frame,a,True,cache),nearest(frame,a,False,cache)) for a in sorted(addresses)}
        if not all(l and r for l,r in pair.values()):raise ValueError("Missing nearest identity observation")
        proof_rows={a:{"address":a,"before":{"frame_id":l["frame_id"],"matches":True},
                      "after":{"frame_id":r["frame_id"],"matches":True}} for a,(l,r) in pair.items()}
        nsignals=0
        for r,b in zip(rs,bs):
            if b["signal_id"]!=r["signal_id"] or b["signal_key"]!=r["signal_key"]:
                raise ValueError("Signal mapping mismatch")
            allowed=[expected for expected,revision in variants(b) if revision==r["mapping_revision"]]
            if len(allowed)!=1:raise ValueError("Package revision is not uniquely approved")
            expected=allowed[0];wanted={int(k):v for k,v in expected.items()}
            if set(wanted)!=addresses or any(expected.get(k)!=word for k,word in strict.items()):
                raise ValueError("Prior identity contradicts package")
            if any(l["word"]!=wanted[a] or u["word"]!=wanted[a] for a,(l,u) in pair.items()):
                raise ValueError("Nearest identity observation contradicts package")
            accepted=accepted_identity(frame,wanted,[proof_rows[a] for a in sorted(addresses)],cache)
            if accepted is None:raise ValueError("Retrospective identity proof rejected")
            identity,proof=accepted
            if not same(proof,r["proof"]):raise ValueError("Identity proof differs from package")
            v=decode_binding(b,frame,identity)
            if not v or v["state"]!="good":raise ValueError("Raw value no longer qualifies")
            if v["mapping_revision"]!=r["mapping_revision"] or v["words"]!=r["raw_words"] or v["value_text"]!=r["text_value"]:
                raise ValueError("Raw words, text or revision mismatch")
            if v["value_decimal"]!=(D(r["value"]) if r["value"] is not None else None):
                raise ValueError("Decoded decimal mismatch")
            sv=dashboard_value(v["value_decimal"],b["field_unit"],b["signal_unit"]) if b["signal_id"] is not None else None
            if sv!=(D(r["signal_value"]) if r["signal_value"] is not None else None):
                raise ValueError("Signal decimal mismatch")
            nsignals+=b["signal_id"] is not None
        emit("PACKAGE_C_FRAME",frame_id=fid,device=did,fields=len(rs),signals=nsignals,
             span_seconds=rs[0]["proof"]["span_seconds"],exact_proof=True,destinations="vacant")
        return len(rs),nsignals
    finally:db.rollback()

try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        begin()
        checkpoint=one("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")["last_poll_id"]
        bindings=query("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
                        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                        "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                        "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                        "AND m.member_verified=1 AND m.transport_verified=1")
        db.rollback()
        by_key={(b["device_id"],b["field_id"]):b for b in bindings}
        if len(by_key)!=426:raise ValueError("Unexpected active binding inventory")
        for fid,rows in sorted(package.items()):
            for attempt in (1,2):
                try:
                    n,m=check_frame(fid,rows)
                    totals.update(frames=1,fields=n,signals=m,proofs=n)
                    break
                except Exception as exc:
                    db.rollback()
                    if attempt==1 and isinstance(exc,OperationalError) and exc.args[0] in (1205,1213,3024):
                        emit("PACKAGE_C_RETRY",frame_id=fid,error=repr(exc));continue
                    errors.append(fid);emit("PACKAGE_C_ERROR",frame_id=fid,error=repr(exc));break
finally:db.close()
complete=not errors and totals==Counter(frames=28,fields=352,signals=227,proofs=352)
emit("PACKAGE_C_PREFLIGHT_SUMMARY",complete=complete,stats=dict(totals),errors=errors,
     checkpoint=checkpoint,policy=POLICY,mode="read_only")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("PACKAGE_C_PREFLIGHT="+("PASS" if complete else "FAIL"))
raise SystemExit(not complete)
PY
