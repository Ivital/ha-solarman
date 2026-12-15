#!/usr/bin/env bash
# Diagnostic only. Uses installed code and read-only Web credentials.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 ]]
[[ "$1" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z$ ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs AUDIT_START="$1" \
    /var/lib/rakurs/.venv/bin/python -B -u - <<'PY'
import json,os
from collections import Counter
from datetime import datetime,timedelta
from decimal import Decimal
from standalone.app import open_db,parallel_registered_devices
from standalone.counter_estimates import SITE_COUNTERS,site_counter_rows_sql
from standalone.temporal_alignment import counter_intervals,counter_value
from standalone.verified_decode import approved_mapping_revisions

def emit(label, **data):
    print(label,json.dumps(data,default=str,ensure_ascii=False),flush=True)

lo=datetime.strptime(os.environ["AUDIT_START"],"%Y-%m-%dT%H:%M:%SZ")
hi=lo+timedelta(hours=1)
db=open_db()
try:
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=2500")
        c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            c.execute(sql,args)
            return c.fetchall()
        cutoff=query("SELECT UTC_TIMESTAMP(6) AS now_utc")[0]["now_utc"]
        if hi+timedelta(seconds=120)>cutoff:
            raise ValueError("Audit requires a closed historical hour")
        devices=parallel_registered_devices(query)
        from standalone.paired_snapshot import physical_pair
        assert physical_pair(devices) is not None
        strict_count=variant_count=0
        sums={mode:{} for mode in ("strict","approved_variants")}
        for d in devices:
            for key in SITE_COUNTERS:
                bindings=query(
                    "SELECT b.* FROM rakurs_decoder_bindings b "
                    "JOIN rakurs_signals s ON s.id=b.signal_id "
                    "WHERE b.device_id=%s AND b.enabled=1 AND b.serial_number=%s "
                    "AND s.signal_key=%s",(d["id"],d["serial_number"],key))
                if len(bindings)!=1:
                    emit("BINDING_MISSING",device=d["id"],counter=key,count=len(bindings))
                    continue
                revisions=approved_mapping_revisions(bindings[0])
                sql=site_counter_rows_sql()
                anchor="AND e.mapping_revision=b.mapping_revision AND b.signal_id=m.signal_id"
                assert sql.count(anchor)==1
                sql=sql.replace(anchor,"AND e.mapping_revision IN ("+
                    ",".join(["%s"]*len(revisions))+") AND b.signal_id=m.signal_id")
                sql=sql.replace("SELECT m.observed_at_utc,",
                    "SELECT (e.mapping_revision=b.mapping_revision) AS base_match,m.observed_at_utc,",1)
                raw=query(sql,(*revisions,d["id"],lo-timedelta(seconds=120),
                                hi+timedelta(seconds=120),key,10001))
                if len(raw)>10000:
                    raise ValueError("Sample limit")
                reports={}
                for mode in ("strict","approved_variants"):
                    points=[]
                    valid=0
                    for r in raw:
                        good=(r["quality"]=="good" and r["archive_evidence_state"]=="recorded"
                            and r["mapping_revision"] in revisions
                            and (mode!="strict" or r["base_match"]==1))
                        v=counter_value(r["value_decimal"],r["unit"]) if good else None
                        valid+=v is not None
                        points.append((r["observed_at_utc"],v,r["mapping_revision"]))
                    row=counter_intervals(points,[(lo,hi,"hour","hour")],cutoff)[0]
                    reports[mode]={"state":row["state"],"value":row["value"],
                        "covered_seconds":row["covered_seconds"],"reasons":row["reasons"],
                        "max_gap_seconds":row["max_gap_seconds"],"valid_points":valid}
                    if row["value"] is not None and row["covered_seconds"]==3600:
                        sums[mode][d["id"],key]=row["value"]
                emit("COUNTER_AUDIT",device=d["id"],counter=key,rows=len(raw),
                     approved_revisions=len(revisions),base_revision=bindings[0]["mapping_revision"],
                     revisions=dict(Counter(str(r["mapping_revision"]) for r in raw)),
                     evidence=dict(Counter(r["archive_evidence_state"] for r in raw)),**reports)
        for mode,values in sums.items():
            if len(values)==14:
                totals={k:sum((values[d,k] for d in (1,2)),Decimal(0)) for k in SITE_COUNTERS}
                incoming=sum((totals[k] for k in ("pv_energy_total","grid_import_total",
                    "battery_discharge_total","generator_energy_total")),Decimal(0))
                outgoing=sum((totals[k] for k in ("load_energy_total","grid_export_total",
                    "battery_charge_total")),Decimal(0))
                emit("COMMON_AUDIT",mode=mode,complete=14,totals=totals,
                     incoming=incoming,outgoing=outgoing,residual=incoming-outgoing,
                     aggregation_verified=False)
            else:
                emit("COMMON_AUDIT",mode=mode,complete=len(values),
                     missing=[(d,k) for d in (1,2) for k in SITE_COUNTERS if (d,k) not in values])
finally:
    if db.open:
        db.close()
print("HISTORICAL_COUNTER_AUDIT=COMPLETE")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
PY
