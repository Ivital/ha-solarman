#!/usr/bin/env bash
# Read-only incident triage. No restart, no device requests.
set -Eeuo pipefail
export SYSTEMD_PAGER=cat
date --iso-8601=seconds
echo '=== SERVICES ==='
for u in rakurs-poller rakurs-decoder rakurs-standalone nginx; do
    case "$u" in nginx) unit=nginx.service;; *) unit="$u.service";; esac
    echo "UNIT=$unit"
    systemctl show "$unit" --no-pager -p ActiveState -p SubState -p MainPID -p NRestarts -p ExecMainStartTimestamp -p Result
done
echo '=== FILESYSTEM ==='
df -h / /var/lib /opt
df -i / /var/lib /opt
echo '=== JOURNAL (since 11:55 Kyiv) ==='
journalctl -u rakurs-poller.service -u rakurs-decoder.service -u rakurs-standalone.service \
    --since '2026-12-15 11:55:00' --no-pager -n 100 -o short-iso
echo '=== OUTBOX INVENTORY (metadata only) ==='
if [[ -d /var/lib/rakurs-poller/outbox ]]; then
    find /var/lib/rakurs-poller/outbox -maxdepth 1 -type f -printf '%f %s bytes %TY-%Tm-%Td %TH:%TM:%TS\n'
fi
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
from datetime import datetime, timezone
from standalone.app import open_db
from pymysql import MySQLError

def emit(name, rows):
    print(name,json.dumps(rows,default=str,ensure_ascii=False),flush=True)

errors=[]
def read(name,sql,args=()):
    db=None
    try:
        db=open_db()
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=2500")
            c.execute(sql,args)
            result=c.fetchall()
        emit(name,result)
        return result
    except (MySQLError,RuntimeError,TimeoutError) as exc:
        emit("READ_ERROR",{"query":name,"type":type(exc).__name__,"detail":str(exc)[:200]})
        errors.append(name)
        return []
    finally:
        if db is not None and db.open:
            db.close()

read("MYSQL_CLOCK","SELECT UTC_TIMESTAMP(6) AS utc_now")
read("POLL_SETTINGS","SELECT enabled,interval_seconds FROM rakurs_poll_settings WHERE id=1")
read("POLL_RUNTIME","SELECT worker_heartbeat_utc,state,last_device_id,last_error,last_attempt_utc,last_success_utc FROM rakurs_poll_runtime WHERE id=1")
top=read("LATEST_POLL_ID","SELECT id,observed_at_utc FROM rakurs_modbus_poll_runs ORDER BY id DESC LIMIT 1")
pos=read("DECODER_PROGRESS","SELECT last_poll_id,updated_at_utc FROM rakurs_decoder_progress WHERE id=1")
if top and pos:
    emit("DECODER_ID_DISTANCE",top[0]["id"]-pos[0]["last_poll_id"])
keys=("pv_power","load_power","grid_power","battery_power","battery_soc","pv_energy_total","load_energy_total","grid_import_total","battery_charge_total")
signals=read("SIGNAL_IDS","SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN ("+",".join(["%s"]*len(keys))+")",keys)
for did in (1,2):
    read("LATEST_POLLS_"+str(did),
         "SELECT id,poll_uid,observed_at_utc,finished_at_utc,status,quality,ingest_source,request_count,response_count,exception_count "
         "FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) WHERE device_id=%s "
         "ORDER BY observed_at_utc DESC,id DESC LIMIT 8",(did,))
    for sig in signals:
        read("LATEST_SAMPLE_"+str(did)+"_"+sig["signal_key"],
             "SELECT observed_at_utc,value_decimal,quality,ingest_source FROM rakurs_samples FORCE INDEX (PRIMARY) "
             "WHERE device_id=%s AND signal_id=%s ORDER BY observed_at_utc DESC LIMIT 2",
             (did,sig["id"]))
emit("READ_ERRORS",errors)
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
PY
