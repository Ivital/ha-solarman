#!/usr/bin/env bash
# Read-only diagnostic report of the previously qualified historical slot-2 variant.
# Proposed revision is NOT approved. No mapping or archive changes.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 && -f "$1" ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs \
 /var/lib/rakurs/.venv/bin/python -B -u - 3<"$1" <<'PY'
import os,json,sys
from collections import Counter,defaultdict
from datetime import datetime
from standalone.app import open_db
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone.verified_decode import approved_mapping_revisions,parse_json,decode_binding,rule_revision
from standalone.counter_estimates import SITE_COUNTERS

def log(event,**data):
    print(event,json.dumps(data,default=str),file=sys.stderr,flush=True)

frames=defaultdict(dict)
complete=False
summary=None
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        complete |= line.strip()=="HISTORICAL_VARIANT_QUALIFICATION=COMPLETE"
        if line.startswith("HISTORICAL_VARIANT_SUMMARY "):
            summary=json.loads(line.split(" ",1)[1])
        if not line.startswith("HISTORICAL_VARIANT_FIELD "):continue
        r=json.loads(line.split(" ",1)[1])
        fid,field=r["frame_id"],r["field_id"]
        assert fid>0 and field>0 and field not in frames[fid]
        assert 0<r["poll_id"]<=1340720
        assert datetime(2026,12,15,10,5)<=datetime.fromisoformat(r["at"])<datetime(2026,12,15,11,35)
        frames[fid][field]=r
assert complete and summary["approved"] is False
assert summary["candidate_states"]["good"]==13439 and summary["candidate_states"]["counter_good"]==372
assert sum(map(len,frames.values()))==13439
db=open_db()
counts=Counter()
try:
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        c.execute("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id LEFT JOIN rakurs_signals s ON s.id=b.signal_id JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number JOIN rakurs_parallel_members m ON m.device_id=d.id WHERE b.enabled=1 AND b.device_id=2 AND d.kind='inverter' AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1")
        rows=c.fetchall()
        db.rollback()
        assert len(rows)==206
        proposed={}
        for b in rows:
            old=parse_json(b["identity_words_json"])
            assert old["15"]==4485 and old["18"]==49248
            candidate={**old,"15":4486}
            args=(b["serial_number"],b["function_code"],b["start_address"],b["word_count"])
            rule=parse_json(b["rule_json"])
            assert rule_revision(rule,old,*args)==b["mapping_revision"]
            revision=rule_revision(rule,candidate,*args)
            assert revision not in approved_mapping_revisions(b)
            virtual={**b,"identity_variants_json":[*(parse_json(b["identity_variants_json"]) or []),{"base_revision":b["mapping_revision"],"identity":candidate,"mapping_revision":revision}]}
            assert revision in approved_mapping_revisions(virtual)
            proposed[b["field_id"]]=(b,candidate,revision,virtual)
        ordered=sorted(frames,key=lambda fid:(min(r["poll_id"] for r in frames[fid].values()),fid))
        for offset in range(0,len(ordered),8):
            ids=tuple(ordered[offset:offset+8])
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            c.execute(FRAME_SQL+"WHERE f.id IN ("+",".join(["%s"]*len(ids))+")",ids)
            rawrows=c.fetchall()
            assert len(rawrows)==len(ids)
            for raw in rawrows:
                fid=raw["frame_id"]
                assert raw["device_id"]==raw["slave_id"]==2
                frame=verified_frame(c,raw)
                addresses={int(k) for field in frames[fid] for k in proposed[field][1]}
                identity=identity_for(c,frame,addresses)
                for field,r in sorted(frames[fid].items()):
                    b,candidate,revision,virtual=proposed[field]
                    assert raw["poll_id"]==r["poll_id"] and raw["captured_at_utc"]==datetime.fromisoformat(r["at"])
                    assert revision==r["mapping_revision"] and identity==candidate
                    assert decode_binding(b,frame,identity) is None
                    result=decode_binding(virtual,frame,identity)
                    assert result and result["state"]=="good" and result["mapping_revision"]==revision
                    counter=b["signal_key"] in SITE_COUNTERS
                    assert counter==r["counter"]
                    record=dict(device=2,field=b["field_key"],unit=b["field_unit"],measured_at_utc=raw["captured_at_utc"].isoformat(timespec="microseconds")+"Z",value=result["value_decimal"],text_value=result["value_text"],raw_words=result["words"],source_frame=fid,source_poll=raw["poll_id"],proposed_revision=revision,revision_approved=False,diagnostic_only=True)
                    print(json.dumps(record,default=str,ensure_ascii=False,separators=(",",":")))
                    counts["measurements"]+=1
                    if counter:counts["counters"]+=1
                counts["frames"]+=1
            db.rollback()
            if offset%128==0 or offset+8>=len(ordered):log("HISTORICAL_REPORT_PROGRESS",**counts)
finally:
    try:db.rollback()
    finally:db.close()
assert counts["measurements"]==13439 and counts["counters"]==372 and counts["frames"]==len(frames)
log("HISTORICAL_REPORT",**counts,approved=False,result="PASS",diagnostic_only=True)
print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nHISTORICAL_REPORT=COMPLETE",file=sys.stderr)
PY
