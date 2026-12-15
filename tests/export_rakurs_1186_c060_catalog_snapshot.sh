#!/usr/bin/env bash
# Read-only catalog snapshot for administrator-approved historical C060 review.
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
from collections import Counter
from standalone.app import open_db
from standalone.verified_decode import approved_mapping_revisions,parse_json,rule_revision
expected={}
counts=Counter()
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        r=json.loads(line)
        assert r["device"]==2 and r["revision_approved"] is False and r["diagnostic_only"] is True
        fid=r["field_id"]
        value=(r["proposed_revision"],r["signal_id"])
        assert expected.setdefault(fid,value)==value
        counts["measurements"]+=1
assert len(expected)==206 and counts["measurements"]==13439
db=open_db()
try:
    with db.cursor() as c:
        c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        c.execute("SELECT b.* FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number JOIN rakurs_parallel_members m ON m.device_id=d.id WHERE b.device_id=2 AND b.enabled=1 AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1")
        rows=c.fetchall()
        db.rollback()
finally:
    db.close()
assert len(rows)==206 and {b["field_id"] for b in rows}==set(expected)
for b in sorted(rows,key=lambda b:b["field_id"]):
    old=parse_json(b["identity_words_json"])
    rule=parse_json(b["rule_json"])
    variants=parse_json(b["identity_variants_json"])
    assert old["15"]==4485 and old["18"]==49248
    args=(b["serial_number"],b["function_code"],b["start_address"],b["word_count"])
    assert rule_revision(rule,old,*args)==b["mapping_revision"]
    new_identity={**old,"15":4486}
    new_rev=rule_revision(rule,new_identity,*args)
    assert (new_rev,b["signal_id"])==expected[b["field_id"]]
    assert new_rev not in approved_mapping_revisions(b)
    new_variant={"base_revision":b["mapping_revision"],"identity":new_identity,"mapping_revision":new_rev}
    virtual={**b,"identity_variants_json":[*(variants or []),new_variant]}
    assert len(virtual["identity_variants_json"])<=8
    assert new_rev in approved_mapping_revisions(virtual)
    record=dict(device_id=2,field_id=b["field_id"],signal_id=b["signal_id"],serial_number=b["serial_number"],function_code=b["function_code"],start_address=b["start_address"],word_count=b["word_count"],base_revision=b["mapping_revision"],base_rule=rule,base_identity=old,previous_variants=variants,proposed_revision=new_rev,proposed_identity=new_identity)
    print(json.dumps(record,ensure_ascii=False,separators=(",",":")))
print("C060_CATALOG_SNAPSHOT=PASS bindings=206 measurements=13439 MYSQL_WRITES=0",file=sys.stderr)
PY
