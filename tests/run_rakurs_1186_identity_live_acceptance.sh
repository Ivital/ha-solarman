#!/usr/bin/env bash
# Post-approval live evidence verification. Read-only; no hardware or checkpoint writes.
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
from datetime import timedelta
from standalone.app import open_db,parallel_registered_devices
from standalone.paired_snapshot import physical_pair
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone.verified_decode import (parse_json,approved_mapping_revisions,
    approved_identity_variants,binding_span,decode_binding,rule_revision,dashboard_value)
from standalone.counter_estimates import SITE_COUNTERS

EXPECTED_COUNTS={1:220,2:206}
ADDR={str(a) for a in (3,4,5,6,7,11,12,14,15,17,18,19,20)}
def existing_evidence(cur,ids):
    if not ids:
        return set()
    cur.execute("SELECT e.frame_id,e.field_id,e.mapping_revision,e.signal_id,"
                "e.poll_id,e.device_id,e.observed_at_utc "
                "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
                "STRAIGHT_JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id "
                "AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc "
                "WHERE e.frame_id IN ("+",".join(["%s"]*len(ids))+") AND s.quality='good' "
                "AND s.ingest_source='rakurs_verified_decoder' LIMIT "+str(len(ids)*624+1),ids)
    rows=cur.fetchall()
    if len(rows)>len(ids)*624:
        raise ValueError("Evidence overflow")
    return {(r["frame_id"],r["field_id"],r["mapping_revision"],r["signal_id"],
             r["poll_id"],r["device_id"],r["observed_at_utc"]) for r in rows}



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
        checkpoint=query("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")[0]["last_poll_id"]
        assert checkpoint>1339955, "Decoder has not advanced past approval checkpoint"
        emit("LIVE_CHECKPOINT",approval=1339955,current=checkpoint)
        pair=physical_pair(parallel_registered_devices(query))
        assert pair is not None and set(pair)=={1,2}
        bindings=query("SELECT b.*,f.unit AS field_unit,s.unit AS signal_unit,s.signal_key "
                        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                        "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                        "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                        "AND m.member_verified=1 AND m.transport_verified=1")
        assert dict(Counter(b["device_id"] for b in bindings))==EXPECTED_COUNTS
        success=True
        for did in (1,2):
            own=[b for b in bindings if b["device_id"]==did]
            plans={}
            expected_identity=None
            for b in own:
                old=parse_json(b["identity_words_json"])
                assert set(old)==ADDR and old["15"]==4485 and old["18"]==49248
                assert b["serial_number"]==pair[did]["serial_number"]
                if did==1:
                    assert any(i=={**old,"18":49250} for i,_ in approved_identity_variants(b))
                proposed={**old,"15":4486,"18":49250}
                if expected_identity is None:expected_identity=proposed
                assert proposed==expected_identity
                args=(b["serial_number"],b["function_code"],b["start_address"],b["word_count"])
                rule=parse_json(b["rule_json"])
                assert rule_revision(rule,old,*args)==b["mapping_revision"]
                revision=rule_revision(rule,proposed,*args)
                existing=parse_json(b["identity_variants_json"]) or []
                prior=approved_mapping_revisions(b)
                assert revision in prior and any(i==proposed and rev==revision for i,rev in approved_identity_variants(b))
                plans[b["field_id"]]=b
            emit("APPROVED_INVENTORY",device=did,bindings=len(plans),
                 register15="0x1186",register18="0xC062",rules_changed=0)
            polls=query("SELECT id FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                        "WHERE device_id=%s AND id>%s AND id<=%s AND observed_at_utc BETWEEN %s AND %s "
                        "AND quality='good' AND ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                        "ORDER BY observed_at_utc DESC LIMIT 1200",(did,1339955,checkpoint,now-timedelta(minutes=8),now))
            ids=tuple(r["id"] for r in polls)
            if not ids or len(ids)>=1200:
                raise ValueError("Recent poll inventory missing or capped")
            frames=query(FRAME_SQL+"WHERE p.id IN ("+",".join(["%s"]*len(ids))+") "
                         "AND f.status='ok' AND f.function_code IN (3,4) "
                         "ORDER BY f.captured_at_utc DESC",ids)
            seen={}
            counters={}
            frames_used=0
            archived=set()
            for raw in frames:
                needed=[b for field,b in plans.items() if field not in seen and
                        b["function_code"]==raw["function_code"] and
                        raw["start_address"]<=b["start_address"] and
                        b["start_address"]+binding_span(b)<=raw["start_address"]+raw["requested_count"]]
                if not needed:continue
                frame=verified_frame(c,raw)
                identity=identity_for(c,frame,{int(k) for k in ADDR})
                if identity!=expected_identity:
                    continue
                frames_used+=1
                evidence=existing_evidence(c,(frame["frame_id"],))
                for b in needed:
                    result=decode_binding(b,frame,identity)
                    state=result["state"] if result else "rejected"
                    key=b.get("signal_key")
                    if state=="good":
                        exact=(frame["frame_id"],b["field_id"],result["mapping_revision"],b["signal_id"],
                               frame["poll_id"],did,frame["captured_at_utc"])
                        if exact not in evidence:
                            continue
                        archived.add(b["field_id"])
                    seen[b["field_id"]]=state
                    if state=="good" and b.get("signal_id") is not None:
                        value=dashboard_value(result["value_decimal"],b["field_unit"],b["signal_unit"])
                        if key in SITE_COUNTERS:
                            assert value>=0
                            counters[key]=str(value)
                        if key in (*SITE_COUNTERS,"pv_power","load_power","grid_power","battery_power","battery_soc"):
                            emit("ARCHIVED_VALUE",device=did,key=key,value=value,
                                 at=frame["captured_at_utc"],poll_id=frame["poll_id"],revision=result["mapping_revision"])
                if len(seen)==len(plans):break
            missing=sorted(set(plans)-set(seen))
            states=dict(Counter(seen.values()))
            emit("DEVICE_LIVE_ACCEPTANCE",device=did,bindings=len(plans),examined=len(seen),archived_good_fields=len(archived),
                 frames=frames_used,states=states,unexamined_field_ids=missing,
                 counters=counters,counter_count=len(counters))
            # Require exact identity match, all bound fields examined, no generic
            # rejection and all cumulative counters numeric. Sentinels and
            # semantic out-of-range states remain visible and never force good.
            success &= not missing and not states.get("rejected",0) and set(counters)==set(SITE_COUNTERS)
        print("MYSQL_WRITES=0")
        print("MODBUS_COMMANDS_SENT=0")
        print("IDENTITY_1186_LIVE_ACCEPTANCE="+("PASS" if success else "INCOMPLETE"))
        if not success:raise SystemExit(2)
finally:
    if db.open:db.close()
PY
