#!/usr/bin/env bash
# Incident inspection only. Never writes archive, bindings or checkpoint.
set -Eeuo pipefail
[[ $EUID == 0 ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs \
 /var/lib/rakurs/.venv/bin/python -B -u - <<'PY'
import json
from collections import Counter
from datetime import datetime,timedelta
from standalone.app import open_db
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone.verified_decode import parse_json,approved_identity_variants,binding_span,decode_binding

def emit(event,**data):
    print(event,json.dumps(data,default=str,ensure_ascii=False),flush=True)

db=open_db()
try:
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            c.execute(sql,args)
            return c.fetchall()
        now=query("SELECT UTC_TIMESTAMP(6) AS now_utc")[0]["now_utc"]
        emit("CLOCK",utc=now)
        bindings=query("SELECT b.*,f.unit AS field_unit,s.unit AS signal_unit "
                        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                        "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                        "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                        "AND m.member_verified=1 AND m.transport_verified=1")
        emit("ACTIVE_BINDINGS",counts=dict(Counter(b["device_id"] for b in bindings)))
        # Inspect recent actual telemetry frames and compare with last good hour.
        for did in (1,2):
            own=[b for b in bindings if b["device_id"]==did]
            addresses={int(k) for b in own for k in parse_json(b["identity_words_json"])}
            emit("IDENTITY_ADDRESSES",device=did,addresses=sorted(addresses))
            for label,lo,hi in [
                ("before",datetime(2026,12,15,10,5),datetime(2026,12,15,10,13)),
                ("after",datetime(2026,12,15,10,14),datetime(2026,12,15,10,20)),
                ("recent",now-timedelta(minutes=3),now)]:
                polls=query("SELECT id FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                            "WHERE device_id=%s AND observed_at_utc BETWEEN %s AND %s "
                            "AND quality='good' AND ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                            "ORDER BY observed_at_utc DESC LIMIT 400",(did,lo,hi))
                ids=tuple(r["id"] for r in polls)
                if not ids:
                    emit("NO_POLLS",device=did,window=label)
                    continue
                frames=query(FRAME_SQL+"WHERE p.id IN ("+",".join(["%s"]*len(ids))+") "
                             "AND f.status='ok' AND f.function_code=3 ORDER BY f.captured_at_utc DESC",ids)
                emit("FRAME_INVENTORY",device=did,window=label,polls=len(ids),frames=len(frames),
                     layout=dict(Counter(str(f["start_address"])+":"+str(f["requested_count"]) for f in frames)))
                seen=set()
                for raw in frames:
                    candidates=[b for b in own if b["function_code"]==raw["function_code"] and
                        raw["start_address"]<=b["start_address"] and
                        b["start_address"]+binding_span(b)<=raw["start_address"]+raw["requested_count"]]
                    if not candidates:
                        continue
                    layout=(raw["start_address"],raw["requested_count"])
                    if layout in seen or len(seen)>=3:
                        continue
                    seen.add(layout)
                    try:
                        frame=verified_frame(c,raw)
                        needed={int(k) for b in candidates for k in parse_json(b["identity_words_json"])}
                        identity=identity_for(c,frame,needed)
                        counts=Counter()
                        mismatches=Counter()
                        for b in candidates:
                            expected=parse_json(b["identity_words_json"])
                            approved=[expected]+[i for i,_ in approved_identity_variants(b)]
                            matched=any(all(identity.get(str(k))==v for k,v in i.items()) for i in approved)
                            result=decode_binding(b,frame,identity)
                            counts[(result["state"] if result else "rejected")]+=1
                            if not matched:
                                best=min(approved,key=lambda i:sum(identity.get(str(k))!=v for k,v in i.items()))
                                for k,v in best.items():
                                    if identity.get(str(k))!=v:
                                        # Never print serial words. Firmware differences only.
                                        mismatches[(str(k),str(v) if int(k)>=11 else "redacted",
                                                    str(identity.get(str(k))) if int(k)>=11 else
                                                    ("missing" if str(k) not in identity else "redacted"))]+=1
                        emit("FRAME_DECODE",device=did,window=label,poll_id=frame["poll_id"],
                             at=frame["captured_at_utc"],layout=layout,candidates=len(candidates),
                             states=dict(counts),missing_identity=sorted(needed-{int(k) for k in identity}),
                             identity_differences=[dict(address=k,expected=v,observed=w,bindings=n)
                                                   for (k,v,w),n in mismatches.items()])
                    except Exception as exc:
                        emit("FRAME_ERROR",device=did,window=label,poll_id=raw["poll_id"],
                             error=type(exc).__name__,detail=str(exc)[:200])
finally:
    if db.open:db.close()
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("IDENTITY_INCIDENT_AUDIT=COMPLETE")
PY
