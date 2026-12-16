#!/usr/bin/env bash
# Diagnostic only: compare ambiguous BMS words with adjacent verified inverter battery power.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 && -f "$1" ]]
printf '%s  %s\n' 3506e37929367b1a41587e3bb6bd30bc0ceaf3fc5abb387a6d0949950d71893f "$1" | sha256sum -c -
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - 3<"$1" <<'PY'
import json,os
from collections import Counter,defaultdict
from datetime import datetime,timedelta
from decimal import Decimal as D
from standalone import app as web
from standalone.decoder_worker import FRAME_SQL,verified_frame
from standalone.verified_decode import parse_json,binding_offsets,decode_words,approved_mapping_revisions
from pymysql.err import OperationalError

def emit(tag,**kw):
    print(tag,json.dumps(kw,default=str,ensure_ascii=False),flush=True)

targets=[]
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        if not line.startswith("FULL_INVENTORY_FRAME "):continue
        r=json.loads(line.split(" ",1)[1])
        if r["device_id"]==1 and 119 in r["by_state"].get("missing_evidence",[]):
            targets.append(r)
assert len(targets)==len({r["frame_id"] for r in targets})==3538

db=web.open_db()
errors=[];counts=Counter();hist=Counter()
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
def adjacent(stamp,before):
    lo,hi=(stamp-timedelta(seconds=3),stamp) if before else (stamp,stamp+timedelta(seconds=3))
    order="DESC" if before else "ASC"
    rows=query("SELECT s.observed_at_utc,s.value_decimal,e.frame_id,e.poll_id,e.mapping_revision "
        "FROM rakurs_modbus_field_samples s FORCE INDEX (PRIMARY) "
        "JOIN rakurs_decoded_evidence e ON e.device_id=s.device_id AND e.field_id=s.field_id "
        "AND e.observed_at_utc=s.observed_at_utc "
        "WHERE s.device_id=1 AND s.field_id=156 AND s.observed_at_utc BETWEEN %s AND %s "
        "AND s.quality='good' AND s.ingest_source='rakurs_verified_decoder' "
        "AND s.value_decimal IS NOT NULL AND e.mapping_revision IN ("+
        ",".join(["%s"]*len(revisions))+") "
        "ORDER BY s.observed_at_utc "+order+" LIMIT 1",(lo,hi,*revisions))
    if not rows:return None
    r=rows[0]
    return dict(at=r["observed_at_utc"],delta_seconds=(r["observed_at_utc"]-stamp).total_seconds(),
                power_w=r["value_decimal"]*scale,frame_id=r["frame_id"],poll_id=r["poll_id"],
                revision=r["mapping_revision"])
def power_bin(x):
    x=abs(x)
    for edge,label in ((25,"0-25W"),(75,"25-75W"),(150,"75-150W"),(300,"150-300W"),(1000,"300-1000W")):
        if x<=edge:return label
    return "above_1000W"

def inspect(row):
    begin()
    try:
        fid=row["frame_id"];frame=verified_frame(cur,one(FRAME_SQL+"WHERE f.id=%s",(fid,)))
        stamp=frame["captured_at_utc"]
        if (frame["poll_id"]!=row["poll_id"] or frame["device_id"]!=1 or
            stamp!=datetime.fromisoformat(row["at"]) or frame["poll_id"]>checkpoint):
            raise ValueError("Frame identity mismatch")
        off=bms["start_address"]-frame["start_address"]
        ix=[off+i for i in binding_offsets(bms)]
        if min(ix)<0 or max(ix)>=len(frame["words"]):raise ValueError("BMS context outside verified raw frame")
        words=[frame["words"][i] for i in ix]
        _,_,state=decode_words(words,parse_json(bms["rule_json"]))
        if state!="unverified_current_regime":
            counts["other_raw_state"]+=1
            return
        soc,voltage,raw=words
        a=adjacent(stamp,True);b=adjacent(stamp,False)
        bin_="no_two_sided_power"
        if a and b:
            # No interpolation or inference of actual BMS current. Use larger
            # absolute observed branch power as conservative diagnostic context.
            bin_=power_bin(max(abs(a["power_w"]),abs(b["power_w"])))
        emit("BMS_CURRENT_CONTEXT",frame_id=fid,at=stamp,soc=soc,voltage_v=D(voltage)/100,
             raw_word=raw,candidate_signed_a=0 if raw==0 else -1,
             before=a,after=b,power_context=bin_,interpretation="diagnostic_only")
        counts["ambiguous"]+=1
        hist[raw,bin_]+=1
    finally:db.rollback()

try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        begin()
        checkpoint=one("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")["last_poll_id"]
        bindings=query("SELECT b.*,f.field_key,f.unit AS field_unit FROM rakurs_decoder_bindings b "
                       "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                       "WHERE b.device_id=1 AND b.field_id IN (119,156) AND b.enabled=1")
        db.rollback()
        by_id={b["field_id"]:b for b in bindings}
        bms=by_id[119];power=by_id[156]
        assert bms["field_key"]=="p3_0119" and power["field_key"]=="p3_0156"
        assert [bms["start_address"]+i for i in binding_offsets(bms)]==[214,215,216]
        assert parse_json(bms["rule_json"])["mode"]=="deye_bms_current"
        assert bms["mapping_revision"]=="91ec5a76d369a88f750e0b0343e0853f32b0f759db95bf50bb310789e12e165a"
        scale={"W":D(1),"kW":D(1000)}[power["field_unit"]]
        revisions=tuple(approved_mapping_revisions(power))
        assert revisions
        emit("BMS_CONTEXT_SCOPE",targets=len(targets),bms_rule=parse_json(bms["rule_json"]),
             bms_addresses=[214,215,216],power_field=power["field_key"],power_unit=power["field_unit"],
             max_side_seconds=3,mode="read_only")
        for i,row in enumerate(targets,1):
            for attempt in (1,2):
                try:inspect(row);break
                except Exception as exc:
                    db.rollback()
                    if attempt==1 and isinstance(exc,OperationalError) and exc.args[0] in (1205,1213,3024):
                        continue
                    errors.append(row["frame_id"])
                    emit("BMS_CONTEXT_ERROR",frame_id=row["frame_id"],error=repr(exc));break
            if i%250==0:emit("BMS_CONTEXT_PROGRESS",processed=i,total=len(targets),counts=dict(counts))
finally:db.close()
for (raw,bin_),n in sorted(hist.items()):
    emit("BMS_CONTEXT_HISTOGRAM",raw_word=raw,power_context=bin_,count=n)
complete=not errors and counts["ambiguous"]==3526 and counts["other_raw_state"]==12
emit("BMS_CONTEXT_SUMMARY",complete=complete,counts=dict(counts),errors=errors,
     two_sided=sum(n for (raw,bin_),n in hist.items() if bin_!="no_two_sided_power"),
     semantics_proven=False,policy_changed=False)
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("BMS_CONTEXT_AUDIT="+("PASS" if complete else "REVIEW"))
raise SystemExit(not complete)
PY
