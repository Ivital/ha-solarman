#!/usr/bin/env bash
# Explicit DBA approval of the two exact observed identity variants.
# No Modbus I/O, service restart, raw/decoded archive or checkpoint mutation.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in RAKURS_MYSQL_REQUIRE_TLS=*|RAKURS_MYSQL_CA_FILE=*) ENV_ARGS+=("$ENTRY");; esac
done < "/proc/$PID/environ"
BACKUP=$(mktemp -d /var/backups/rakurs-1186.XXXXXXXX)
echo "BACKUP=$BACKUP"
env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs APPROVAL_BACKUP="$BACKUP" \
 /var/lib/rakurs/.venv/bin/python -B -u - <<'PY'
import getpass,json,os
from collections import Counter
from datetime import timedelta
from pathlib import Path
import pymysql
from standalone.mysql_transport import VerifiedTLSConnection,mysql_tls_options
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone.verified_decode import (parse_json,approved_mapping_revisions,
    approved_identity_variants,rule_revision,binding_span,decode_binding)

COUNTS={1:220,2:206}
ADDR={str(a) for a in (3,4,5,6,7,11,12,14,15,17,18,19,20)}
print("MySQL DBA username [Ivital]: ",end="",flush=True)
with open("/dev/tty",encoding="utf-8") as tty:
    username=tty.readline().strip() or "Ivital"
db=VerifiedTLSConnection(host="192.168.5.30",port=3306,database="rakurs",
    user=username,password=getpass.getpass("MySQL DBA password: "),autocommit=False,
    charset="utf8mb4",cursorclass=pymysql.cursors.DictCursor,
    connect_timeout=7,read_timeout=15,write_timeout=15,**mysql_tls_options(require_verified=True))
def save(name,value):
    path=Path(os.environ["APPROVAL_BACKUP"])/name
    with path.open("x",encoding="utf-8") as f:
        json.dump(value,f,default=str,ensure_ascii=False,indent=2)
        f.flush()
        os.fsync(f.fileno())
    return str(path)

try:
    print("Type APPROVE-1186-C062-PAIR: ",end="",flush=True)
    with open("/dev/tty",encoding="utf-8") as tty:
        if tty.readline().strip()!="APPROVE-1186-C062-PAIR":
            raise PermissionError("Explicit DBA approval required")
    db.begin()
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        c.execute("SET SESSION innodb_lock_wait_timeout=10")
        c.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
        checkpoint=c.fetchone()["last_poll_id"]
        c.execute("SELECT UTC_TIMESTAMP(6) AS now_utc")
        now=c.fetchone()["now_utc"]
        c.execute("SELECT d.id,d.serial_number,d.model,m.modbus_address,m.slot_no "
                  "FROM rakurs_devices d JOIN rakurs_parallel_members m ON m.device_id=d.id "
                  "WHERE d.kind='inverter' AND m.member_kind='physical' "
                  "AND m.member_verified=1 AND m.transport_verified=1 ORDER BY d.id")
        devices=c.fetchall()
        if len(devices)!=2 or {d["id"] for d in devices}!={1,2} or any(
            d["slot_no"]!=d["id"] or d["modbus_address"]!=d["id"] or
            d["model"]!="SUN-20K-SG05LP3-EU-SM2" for d in devices):
            raise ValueError("Unexpected physical pair")
        c.execute("SELECT * FROM rakurs_decoder_bindings WHERE enabled=1 ORDER BY device_id,field_id FOR UPDATE")
        bindings=c.fetchall()
        if dict(Counter(b["device_id"] for b in bindings))!=COUNTS:
            raise ValueError("Unexpected active binding inventory")
        observed={}
        for d in devices:
            did=d["id"]
            c.execute(FRAME_SQL+"WHERE p.device_id=%s AND p.slave_id=%s AND p.id<=%s "
                      "AND p.observed_at_utc BETWEEN %s AND %s AND p.quality='good' "
                      "AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                      "AND f.status='ok' AND f.function_code=3 AND f.start_address=584 AND f.requested_count=125 "
                      "ORDER BY p.observed_at_utc DESC,p.id DESC LIMIT 1",
                      (did,did,checkpoint,now-timedelta(minutes=2),now))
            raw=c.fetchone()
            if raw is None:raise ValueError("No recent completed wide frame")
            frame=verified_frame(c,raw)
            ident=identity_for(c,frame,{int(k) for k in ADDR})
            if set(ident)!=ADDR or ident["15"]!=4486 or ident["18"]!=49250:
                raise ValueError("Current identity differs from qualified 1186/C062")
            serial=b"".join(ident[str(a)].to_bytes(2,"big") for a in range(3,8)).decode("ascii")
            if serial!=d["serial_number"]:raise ValueError("Identity serial mismatch")
            observed[did]=(frame,ident,serial)
        plans=[]
        for b in bindings:
            did=b["device_id"]
            frame,ident,serial=observed[did]
            old=parse_json(b["identity_words_json"])
            if b["serial_number"]!=serial or set(old)!=ADDR or old["15"]!=4485 or old["18"]!=49248:
                raise ValueError("Unexpected canonical binding")
            expected={**old,"15":4486,"18":49250}
            if ident!=expected:raise ValueError("Additional identity change")
            rule=parse_json(b["rule_json"])
            args=(serial,b["function_code"],b["start_address"],b["word_count"])
            base=rule_revision(rule,old,*args)
            if base!=b["mapping_revision"]:raise ValueError("Base mapping hash mismatch")
            previous=approved_mapping_revisions(b)
            variants=parse_json(b["identity_variants_json"]) or []
            approved=approved_identity_variants(b)
            if did==1 and not any(i=={**old,"18":49250} for i,_ in approved):
                raise ValueError("Previous MASTER C062 approval absent")
            new=rule_revision(rule,expected,*args)
            if new in previous:
                if not any(i==expected and r==new for i,r in approved):
                    raise ValueError("Existing revision mismatch")
                plans.append((b,None,new))
                continue
            if len(variants)>=8:raise ValueError("Variant limit")
            variant=dict(base_revision=base,mapping_revision=new,identity=expected,
                         approval="Operator approved 1186/C062 exact identity; 426 bindings examined in preflight",
                         identity_frame_id=frame["frame_id"],approved_at_utc=str(now))
            combined=[*variants,variant]
            if approved_mapping_revisions({**b,"identity_variants_json":combined})!=(*previous,new):
                raise ValueError("New variant validation failed")
            plans.append((b,combined,new))
        count=sum(v is not None for _,v,_ in plans)
        if count not in (0,426):
            raise ValueError("Mixed prior activation; no partial update")
        backup=save("bindings-before.json",{"checkpoint":checkpoint,"utc":now,"bindings":bindings})
        save("approval-plan.json",[{"device_id":b["device_id"],"field_id":b["field_id"],
             "base_revision":b["mapping_revision"],"new_revision":new,"variants":v}
             for b,v,new in plans])
        print("BINDINGS_BACKUP="+backup,flush=True)
        for b,v,new in plans:
            if v is None:continue
            c.execute("UPDATE rakurs_decoder_bindings SET identity_variants_json=%s "
                      "WHERE device_id=%s AND field_id=%s AND enabled=1 AND mapping_revision=%s",
                      (json.dumps(v,ensure_ascii=False),b["device_id"],b["field_id"],b["mapping_revision"]))
            if c.rowcount!=1:raise ValueError("Approval update mismatch")
        c.execute("SELECT * FROM rakurs_decoder_bindings WHERE enabled=1 ORDER BY device_id,field_id")
        actual=c.fetchall()
        if len(actual)!=426:raise ValueError("Binding inventory changed")
        for current,(old,variants,new) in zip(actual,plans):
            if any(current[k]!=old[k] for k in old if k!="identity_variants_json"):
                raise ValueError("Nonvariant binding mutation")
            if new not in approved_mapping_revisions(current):
                raise ValueError("New identity not authorized")
        c.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")
        if c.fetchone()["last_poll_id"]!=checkpoint:raise ValueError("Checkpoint changed")
    db.commit()
    print("IDENTITY_1186_APPROVAL=PASS")
    print("APPROVED_BINDINGS=426")
    print("NEW_VARIANTS="+str(count))
    print("BASE_RULES_UNCHANGED=PASS")
    print("CHECKPOINT_UNCHANGED="+str(checkpoint))
    print("RAW_AND_DECODED_ARCHIVE_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
except BaseException:
    db.rollback()
    raise
finally:
    db.close()
PY
