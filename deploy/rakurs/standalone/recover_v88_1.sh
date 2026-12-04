#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
BASE=a961d63ef9cc8a9bf06e37d50242086fdd39988b
TARGET=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
REPORT="$HOME/RAKURS-V88-1-RECOVERY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
ASSETS=()
POLLER=/opt/rakurs-poller/standalone
FILES=(app.py)
for f in "${ASSETS[@]}"; do FILES+=("static/$f"); done
BACKUP=""
CHANGED=0
DB_APPLIED=1
cleanup(){
    local status=$?
    set +e
    if [ "$status" -ne 0 ] && [ "$CHANGED" -eq 1 ]; then
        echo "=== WEB ROLLBACK ==="
        for f in "${FILES[@]}"; do sudo cp -a "$BACKUP/backend/$f" "$TARGET/$f.rollback" && sudo mv -Tf "$TARGET/$f.rollback" "$TARGET/$f" || echo "ROLLBACK_FAILED=$f"; done
        for f in "${ASSETS[@]}"; do sudo cp -a "$BACKUP/public/$f" "$PUBLIC/$f.rollback" && sudo mv -Tf "$PUBLIC/$f.rollback" "$PUBLIC/$f" || echo "ROLLBACK_FAILED=$f"; done
        sudo cp -a "$BACKUP/full_register_scan.py" "$POLLER/full_register_scan.py.rollback" && sudo mv -Tf "$POLLER/full_register_scan.py.rollback" "$POLLER/full_register_scan.py" || echo "ROLLBACK_FAILED=full_register_scan.py"
        sudo systemctl restart rakurs-poller.service rakurs-standalone.service
        systemctl is-active rakurs-poller.service rakurs-standalone.service
        sudo journalctl -u rakurs-decoder.service -n 65 --no-pager -o cat
    fi
    echo "EXISTING_BINDINGS_UNCHANGED=YES"
    echo "EXIT_STATUS=$status"
    echo "REPORT=$REPORT"
}
trap cleanup EXIT
sudo -v
git -C "$ROOT" merge-base --is-ancestor "$BASE" HEAD
echo "=== ACTIVE INTEGRITY ==="
for f in "${FILES[@]}"; do git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$f" | sudo cmp - "$TARGET/$f"; done
for f in "${ASSETS[@]}"; do sudo cmp "$TARGET/static/$f" "$PUBLIC/$f"; done
for f in decoder_worker.py verified_decode.py; do git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$f" | sudo cmp - "/opt/rakurs-decoder/standalone/$f"; done
for f in poll_worker.py candidate_capture.py full_register_scan.py; do git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$f" | sudo cmp - "$POLLER/$f"; done
echo "BASE_INTEGRITY=PASS"
echo "=== TESTED V88.1 CANDIDATE INTEGRITY ==="
CANDIDATE=377435748f7cf13a9ae778a90a06260d75f055be
for f in app.py full_register_scan.py; do
    git -C "$ROOT" show "$CANDIDATE:deploy/rakurs/standalone/$f" | cmp - "$HERE/$f"
done
echo "CANDIDATE_INTEGRITY=PASS"
decoder_health(){
    echo "=== DECODER HEALTH: $1 ==="
    systemctl show rakurs-decoder.service -p ActiveState -p SubState -p MainPID -p NRestarts -p ExecMainStatus -p Result
    sudo journalctl -u rakurs-decoder.service -n 65 --no-pager -o cat
    sudo -u rakurs-decoder env PYTHONPATH=/opt/rakurs-decoder PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 RAKURS_DECODER_PASSWORD_FILE=/etc/rakurs-decoder/mysql_password RAKURS_MYSQL_CA_FILE=/etc/rakurs-decoder/mysql-ca.pem RAKURS_MYSQL_REQUIRE_TLS=1 /opt/rakurs-decoder/.venv/bin/python - <<'PY'
import json,subprocess,time
from standalone.decoder_worker import connect
def service():
    return dict(line.split("=",1) for line in subprocess.check_output(
        ["systemctl","show","rakurs-decoder.service","-p","ActiveState","-p","SubState","-p","MainPID","-p","NRestarts"],
        text=True).splitlines())
def snapshot():
    db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute("SELECT last_poll_id,updated_at_utc,(SELECT MAX(id) FROM rakurs_modbus_poll_runs) AS newest_poll_id,TIMESTAMPDIFF(SECOND,updated_at_utc,UTC_TIMESTAMP(6)) AS checkpoint_age_seconds FROM rakurs_decoder_progress WHERE id=1")
            row=cur.fetchone()
            assert row is not None
            cur.execute("SELECT device_id,COUNT(*) AS enabled FROM rakurs_decoder_bindings WHERE enabled=1 GROUP BY device_id ORDER BY device_id")
            row["bindings"]=cur.fetchall()
        db.rollback()
        return row
    finally:db.close()
first=None
stable=None
for attempt in range(19):
    state=service()
    row=snapshot()
    print("DECODER_HEALTH",attempt,json.dumps({"service":state,**row},default=str),flush=True)
    assert {b["device_id"] for b in row["bindings"]}=={1,2} and sum(int(b["enabled"]) for b in row["bindings"])==386,row["bindings"]
    if state["ActiveState"]=="active" and state["SubState"]=="running" and int(state["MainPID"])>0:
        key=(state["MainPID"],state["NRestarts"])
        if stable!=key:
            stable=key
            first=row["last_poll_id"]
        elif row["last_poll_id"]>first and 0<=row["checkpoint_age_seconds"]<=60 and 0<=row["newest_poll_id"]-row["last_poll_id"]<=128:
            print("DECODER_PROGRESS_HEALTH=PASS",flush=True)
            break
    else:
        stable=None
        first=None
    if attempt<18:time.sleep(5)
else:
    raise SystemExit("DECODER_PROGRESS_HEALTH=FAIL")
PY
}
api_check(){
sudo -u rakurs env PYTHONPATH="$1" PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret /var/lib/rakurs/.venv/bin/python - <<'PY'
import json,time
from standalone import app as m
with m.open_db() as db:
    with db.cursor() as cur:
        cur.execute("SELECT id,session_version FROM rakurs_users WHERE is_active=1 ORDER BY id LIMIT 1")
        account=cur.fetchone()
assert account
client=m.app.test_client()
with client.session_transaction(base_url="https://localhost") as s:
    s["uid"]=account["id"];s["ver"]=account["session_version"];s["at"]=int(time.time())
for device in ("deye_inverter_1","deye_inverter_2"):
    keys=("inverter_serial","inverter_type","inverter_address","inverter_protocol","inverter_control_fw","inverter_comm_fw","inverter_status","inverter_relay","inverter_alarm","inverter_fault","inverter_power_rated","battery_corrected_capacity","grid_power_factor","grid_status","generator_status","pv_power","output_power","battery_soc")
    response=client.get("/api/v1/latest",query_string={"device":device,"keys":",".join(keys)},base_url="https://localhost")
    assert response.status_code==200,(device,response.status_code)
    values=response.get_json()["values"]
    assert values.get("inverter_serial",{}).get("metadata_report") is True,(device,values.get("inverter_serial"))
    assert values["inverter_serial"]["raw_value"]=={"deye_inverter_1":"2603200763","deye_inverter_2":"2509010154"}[device]
    assert values["inverter_address"]["raw_value"].startswith("Unit ID "+device[-1]+" ·"),(device,values["inverter_address"])
    for key in keys:
        row=values.get(key,{})
        print("LATEST",device,key,json.dumps({"value":row.get("value_decimal"),"text":row.get("raw_value"),"unit":row.get("unit"),"source":row.get("ingest_source"),"observed_at_utc":row.get("observed_at_utc")},ensure_ascii=False))
    for key in ("pv_power","output_power","battery_soc"):
        assert values.get(key,{}).get("value_decimal") is not None,(device,key)
response=client.get("/api/v1/parallel/snapshot",base_url="https://localhost")
assert response.status_code==200
assert len(response.get_json()["devices"])==2
print("V88_METADATA_API=PASS")
PY
}
decoder_health BEFORE
 echo "=== CANDIDATE API CHECK ==="
api_check "$ROOT/deploy/rakurs"
echo "=== BACKUP WEB FILES ==="
BACKUP="$(sudo mktemp -d /var/backups/rakurs-v88-1.XXXXXXXX)"
for f in "${FILES[@]}"; do sudo install -d "$BACKUP/backend/$(dirname "$f")"; sudo cp -a "$TARGET/$f" "$BACKUP/backend/$f"; done
sudo install -d "$BACKUP/public"
for f in "${ASSETS[@]}"; do sudo cp -a "$PUBLIC/$f" "$BACKUP/public/$f"; done
sudo cp -a "$POLLER/full_register_scan.py" "$BACKUP/full_register_scan.py"
echo "BACKUP=$BACKUP"
CHANGED=1
echo "=== FAIR CAPTURE INSTALL ==="
sudo install -o root -g root -m 0644 "$HERE/full_register_scan.py" "$POLLER/full_register_scan.py.new"
sudo mv -Tf "$POLLER/full_register_scan.py.new" "$POLLER/full_register_scan.py"
sudo cmp "$HERE/full_register_scan.py" "$POLLER/full_register_scan.py"
sudo systemctl restart rakurs-poller.service
systemctl is-active rakurs-poller.service
echo "EXISTING_BINDINGS_RETAINED=YES; REACTIVATION=SKIPPED"
echo "=== WEB DEPLOY ==="
CHANGED=1
for f in "${FILES[@]}"; do sudo install -o root -g rakurs -m 0640 "$HERE/$f" "$TARGET/$f.new"; sudo mv -Tf "$TARGET/$f.new" "$TARGET/$f"; sudo cmp "$HERE/$f" "$TARGET/$f"; done
for f in "${ASSETS[@]}"; do sudo install -o root -g root -m 0644 "$HERE/static/$f" "$PUBLIC/$f.new"; sudo mv -Tf "$PUBLIC/$f.new" "$PUBLIC/$f"; sudo cmp "$HERE/static/$f" "$PUBLIC/$f"; done
sudo systemctl restart rakurs-standalone.service
echo "=== PRODUCTION API ==="
api_check /opt/rakurs
decoder_health AFTER
for service in rakurs-poller rakurs-decoder rakurs-standalone nginx; do echo "SERVICE=$service"; systemctl is-active "$service.service"; done
echo "MODBUS_WRITE_COMMANDS=0 CHECKPOINT_RESET=0"
echo "RAKURS_V88_1_RECOVERY=PASS"
