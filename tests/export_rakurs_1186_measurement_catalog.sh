#!/usr/bin/env bash
# Enrich the verified measurement report with catalog metadata and normalized signal values.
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
from standalone.verified_decode import approved_mapping_revisions,dashboard_value
from standalone.counter_estimates import SITE_COUNTERS

frames={}
expected=set()
complete=False
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        complete |= line.strip()=="STRICT_REPLAY_PLAN=COMPLETE"
        if not line.startswith("STRICT_PLAN_FRAME "):continue
        r=json.loads(line.split(" ",1)[1])
        fid=r["frame_id"]
        assert fid not in frames
        frames[fid]=(r["device"],r["poll_id"],datetime.fromisoformat(r["at"]))
        for field in r["field_ids"]:
            assert (fid,field) not in expected
            expected.add((fid,field))
assert complete and len(frames)==2466 and len(expected)==43716

db=open_db()
try:
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        c.execute("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.enabled=1 AND b.device_id IN (1,2)")
        rows=c.fetchall()
        db.rollback()
finally:
    db.close()
assert Counter(b["device_id"] for b in rows)=={1:220,2:206}
bindings={(b["device_id"],b["field_key"]):b for b in rows}
assert len(bindings)==len(rows)
revs={k:set(approved_mapping_revisions(b)) for k,b in bindings.items()}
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
        assert r["revision"] in revs[k]
        assert r["quality"]=="good" and r["unit"]==b["field_unit"]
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
assert seen==expected and counts["counters"]==1145
assert counts["mapped_signals"]+counts["field_only"]==43716
print("ENRICHED_EXPORT "+json.dumps(dict(counts,frames=len(frames),result="PASS",independent_value_redecode=False)),file=sys.stderr)
print("MYSQL_WRITES=0",file=sys.stderr)
print("MODBUS_COMMANDS_SENT=0",file=sys.stderr)
print("ENRICHED_EXPORT=COMPLETE",file=sys.stderr)
PY
