#!/usr/bin/env bash
# Compatibility test of the existing bulk planner only. No apply mode.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 2 && -f "$1" && -f "$2/standalone/historical_bulk.py" ]]
SOURCE=$(realpath "$2")
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH="$SOURCE" RAKURS_AUDIT_SOURCE="$SOURCE" \
 /var/lib/rakurs/.venv/bin/python -B -u - 3<"$1" <<'PY'
import os,json,sys
from pathlib import Path
sys.path.insert(0,os.environ["RAKURS_AUDIT_SOURCE"])
from datetime import datetime
from collections import Counter
from standalone.app import open_db
from standalone import historical_bulk
from standalone.historical_bulk import groups,plan
assert Path(historical_bulk.__file__).resolve().is_relative_to(Path(os.environ["RAKURS_AUDIT_SOURCE"]).resolve())
print("BULK_PLANNER_SOURCE="+historical_bulk.__file__,flush=True)

expected={}
queue=[]
complete=False
summary=None
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        if line.strip()=="STRICT_REPLAY_PLAN=COMPLETE":
            complete=True
        if line.startswith("STRICT_PLAN_SUMMARY "):
            summary=json.loads(line.split(" ",1)[1])
        if not line.startswith("STRICT_PLAN_FRAME "):
            continue
        r=json.loads(line.split(" ",1)[1])
        fid=r["frame_id"]
        ids=set(r["field_ids"])
        assert fid not in expected and ids and len(ids)==len(r["field_ids"])
        at=datetime.fromisoformat(r["at"])
        assert at.tzinfo is None and datetime(2026,12,15,10,5)<=at<datetime(2026,12,15,11,35)
        assert r["device"] in (1,2) and 0<r["poll_id"]<=1340720
        expected[fid]=ids
        queue.append(dict(frame_id=fid,poll_id=r["poll_id"],device_id=r["device"],at=at))
assert complete and summary["strict_good"]==43716
assert sum(map(len,expected.values()))==43716
queue.sort(key=lambda r:(r["device_id"],r["at"],r["poll_id"],r["frame_id"]))
def emit(k,v):
    print(k,json.dumps(v,default=str,ensure_ascii=False),flush=True)
counts=Counter()
db=open_db()
try:
    for group in groups(queue):
        for frame,missing,strict,bracket,proof,reason in plan(db,group,strict_only=True):
            fid=frame["frame_id"]
            actual={b["field_id"] for b,result in strict}
            want=expected[fid]
            assert not bracket
            counts["frames"]+=1
            counts["expected"]+=len(want)
            counts["eligible"]+=len(actual)
            counts["missing_from_plan"]+=len(want-actual)
            counts["unexpected_in_plan"]+=len(actual-want)
            if actual!=want:
                emit("BULK_PLAN_MISMATCH",dict(frame_id=fid,missing=sorted(want-actual),unexpected=sorted(actual-want)))
        if counts["frames"]%256<len(group) or counts["frames"]==len(queue):
            emit("BULK_PLAN_PROGRESS",dict(counts))
finally:
    db.rollback()
    db.close()
ok=(counts["frames"]==len(queue) and counts["expected"]==counts["eligible"]==43716
    and not counts["missing_from_plan"] and not counts["unexpected_in_plan"])
emit("BULK_PLAN_COMPATIBILITY",dict(counts,result="PASS" if ok else "FAIL",mode="read_only"))
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
if not ok:raise SystemExit(2)
PY
