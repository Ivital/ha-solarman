#!/usr/bin/env bash
# Enrich historical diagnostic report with catalog metadata; revision registration is not performed.
# Read-only metadata lookup; no decoding or archive modification.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 2 && -f "$1" && -f "$2" ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs \
 /var/lib/rakurs/.venv/bin/python -B -u - 3<"$1" 4<"$2" <<'PY'
import os,json,sys
from collections import Counter
from datetime import datetime
from decimal import Decimal
from standalone.app import open_db
from standalone.verified_decode import approved_mapping_revisions,dashboard_value,parse_json,rule_revision
from standalone.counter_estimates import SITE_COUNTERS

frames={}
expected={}
complete=False
summary=None
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        complete |= line.strip()=="HISTORICAL_VARIANT_QUALIFICATION=COMPLETE"
        if line.startswith("HISTORICAL_VARIANT_SUMMARY "):
            summary=json.loads(line.split(" ",1)[1])
        if not line.startswith("HISTORICAL_VARIANT_FIELD "):continue
        r=json.loads(line.split(" ",1)[1])
        fid=r["frame_id"]
        at=datetime.fromisoformat(r["at"])
        assert datetime(2026,12,15,10,5)<=at<datetime(2026,12,15,11,35)
        assert 0<r["poll_id"]<=1340720
        frame=(2,r["poll_id"],at)
        assert frames.setdefault(fid,frame)==frame
        key=(fid,r["field_id"])
        assert key not in expected
        expected[key]=r
assert complete and summary["approved"] is False
assert len(frames)==663 and len(expected)==13439
assert summary["candidate_states"]["good"]==13439 and summary["candidate_states"]["counter_good"]==372

db=open_db()
try:
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        c.execute("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.enabled=1 AND b.device_id=2")
        rows=c.fetchall()
        db.rollback()
finally:
    db.close()
assert Counter(b["device_id"] for b in rows)=={2:206}
bindings={(b["device_id"],b["field_key"]):b for b in rows}
assert len(bindings)==len(rows)
revs={}
for k,b in bindings.items():
    old=parse_json(b["identity_words_json"])
    assert old["15"]==4485 and old["18"]==49248
    args=(b["serial_number"],b["function_code"],b["start_address"],b["word_count"])
    rule=parse_json(b["rule_json"])
    assert rule_revision(rule,old,*args)==b["mapping_revision"]
    rev=rule_revision(rule,{**old,"15":4486},*args)
    revs[k]=(rev,rev in approved_mapping_revisions(b))
seen=set()
counts=Counter()
with os.fdopen(4,encoding="utf-8") as f:
    for line in f:
        r=json.loads(line,parse_float=Decimal)
        k=(r["device"],r["field"])
        b=bindings[k]
        fid=r["source_frame"]
        stamp=r["measured_at_utc"]
        assert stamp.endswith("Z")
        assert frames[fid]==(r["device"],r["source_poll"],datetime.fromisoformat(stamp[:-1]))
        key=(fid,b["field_id"])
        assert key in expected and key not in seen
        assert r["device"]==2 and r["revision_approved"] is False and r["diagnostic_only"] is True
        assert r["proposed_revision"]==revs[k][0]==expected[key]["mapping_revision"]
        assert not revs[k][1]
        assert r["unit"]==b["field_unit"]
        assert expected[key]["counter"]==(b["signal_key"] in SITE_COUNTERS)
        assert isinstance(r["raw_words"],list) and len(r["raw_words"])==b["word_count"]
        assert all(type(w) is int and 0<=w<=65535 for w in r["raw_words"])
        if r["value"] is not None:assert Decimal(str(r["value"])).is_finite()
        else:assert r["text_value"] is not None
        signal_value=None
        if b["signal_id"] is not None:
            assert r["value"] is not None
            signal_value=dashboard_value(Decimal(str(r["value"])),b["field_unit"],b["signal_unit"])
            assert signal_value.is_finite() and abs(signal_value)<Decimal("1000000000000000")
            assert signal_value==signal_value.quantize(Decimal(".000000001"))
            counts["mapped_signals"]+=1
        else:
            counts["field_only"]+=1
        record={**r,"field_id":b["field_id"],"signal_id":b["signal_id"],"signal_key":b["signal_key"],"signal_unit":b["signal_unit"],"signal_value":signal_value}
        print(json.dumps(record,default=str,ensure_ascii=False,separators=(",",":")))
        seen.add(key)
        counts["measurements"]+=1
        counts["device_"+str(r["device"])]+=1
        if b["signal_key"] in SITE_COUNTERS:counts["counters"]+=1
assert seen==set(expected) and counts["counters"]==372
assert counts["mapped_signals"]+counts["field_only"]==13439
print("HISTORICAL_CATALOG_REPORT "+json.dumps(dict(counts,frames=len(frames),result="PASS",revision_registered=False,diagnostic_only=True,independent_value_redecode=False)),file=sys.stderr)
print("MYSQL_WRITES=0",file=sys.stderr)
print("MODBUS_COMMANDS_SENT=0",file=sys.stderr)
print("HISTORICAL_CATALOG_REPORT=COMPLETE",file=sys.stderr)
PY
