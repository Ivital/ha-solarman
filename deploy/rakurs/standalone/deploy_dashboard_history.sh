#!/usr/bin/env bash
# Targeted V86.9 deployment, no full release exchange and no global replay.
set -Eeuo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
BASE=1b9b024c6d25b90a9b91138e41934a0e7d4cf503
TARGET=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
POLLER=/opt/rakurs-poller/standalone
REPORT="$HOME/RAKURS-V86-9-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
sudo -v
FILES=(app.py templates/index.html static/rakurs-v7-model.js static/rakurs-v7.js static/rakurs-equipment-routes.js static/app-parallel-twin-20261125.js static/app.js static/app-stable-20261124.js)
ASSETS=(rakurs-v7-model.js rakurs-v7.js rakurs-equipment-routes.js app-parallel-twin-20261125.js app.js app-stable-20261124.js)
CHANGED=0
DB_APPLIED=0
BACKUP=""
cleanup(){
    local status=$?
    set +e
    if [ "$status" -ne 0 ] && [ "$CHANGED" -eq 1 ]; then
        echo "=== FILE ROLLBACK ==="
        for file in "${FILES[@]}"; do
            sudo cp -a "$BACKUP/backend/$file" "$TARGET/$file.rollback"
            sudo mv -Tf "$TARGET/$file.rollback" "$TARGET/$file"
        done
        for file in "${ASSETS[@]}"; do
            sudo cp -a "$BACKUP/public/$file" "$PUBLIC/$file.rollback"
            sudo mv -Tf "$PUBLIC/$file.rollback" "$PUBLIC/$file"
        done
        sudo cp -a "$BACKUP/full_register_scan.py" "$POLLER/full_register_scan.py.rollback"
        sudo mv -Tf "$POLLER/full_register_scan.py.rollback" "$POLLER/full_register_scan.py"
        sudo systemctl restart rakurs-poller.service rakurs-standalone.service
        systemctl is-active rakurs-poller.service rakurs-standalone.service
        if [ "$DB_APPLIED" -eq 1 ]; then
            echo "ADDITIVE_DB_BINDINGS_RETAINED; DECODER REMAINS COMPATIBLE"
        fi
    fi
    echo "EXIT_STATUS=$status"
    echo "REPORT=$REPORT"
}
trap cleanup EXIT
echo "=== ACTIVE INTEGRITY ==="
git -C "$ROOT" merge-base --is-ancestor "$BASE" HEAD
for file in "${FILES[@]}"; do
    git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$file" | sudo cmp - "$TARGET/$file"
done
for file in "${ASSETS[@]}"; do
    sudo cmp "$TARGET/static/$file" "$PUBLIC/$file"
done
git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/full_register_scan.py" | sudo cmp - "$POLLER/full_register_scan.py"
for file in decoder_worker.py verified_decode.py; do
    git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$file" | sudo cmp - "/opt/rakurs-decoder/standalone/$file"
done
echo "BASE_INTEGRITY=PASS"
echo "=== TARGETED PREFLIGHT ==="
python3 - "$HERE" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1])
for name in ("app.py","full_register_scan.py","commission_dashboard_signals.py"):
    compile((p/name).read_bytes(),name,"exec")
print("PYTHON_SYNTAX=PASS")
PY
for file in "${ASSETS[@]}"; do node --check "$HERE/static/$file"; done
node "$ROOT/tests/test_rakurs_v7_model.js"
sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 /var/lib/rakurs/.venv/bin/python "$ROOT/tests/test_rakurs_parallel.py" -q
sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 /opt/rakurs-poller/.venv/bin/python "$ROOT/tests/test_rakurs_full_register_scan.py" FullRegisterScanTests.test_atomic_layout_and_priority -q
sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 /opt/rakurs-poller/.venv/bin/python - "$ROOT" <<'PY'
import json,sys
from pathlib import Path
from standalone.commission_dashboard_signals import EXISTING, NEW, BMS
from standalone.verified_decode import dashboard_value
from decimal import Decimal
root=Path(sys.argv[1])/"deploy/rakurs"
fields={f["key"]:f for f in json.loads((root/"modbus_full_catalog.json").read_text())["field_definitions"]}
signals={m["key"]:m for group in json.loads((root/"signal_catalog.json").read_text())["groups"].values() for m in group}
keys=list(EXISTING.values())+[f["signal_key"] for f in NEW+BMS]
assert len(EXISTING)==16 and len(NEW)==17 and len(BMS)==8
assert len(set(keys))==len(keys)
for key,signal in EXISTING.items():
    dashboard_value(Decimal(1),fields[key]["unit"],signals[signal]["unit"])
for f in NEW+BMS:
    field=fields[f["field_key"]]
    assert f["name"]==field["name"] and f["unit"]==field["unit"]
    assert f["addresses"] in field["register_sets"]
    dashboard_value(Decimal(1),f["unit"],signals[f["signal_key"]]["unit"])
print("PROFILE_CATALOG=PASS")
PY
echo "=== BACKUP ==="
BACKUP="$(sudo mktemp -d /var/backups/rakurs-v86-9.XXXXXXXX)"
for file in "${FILES[@]}"; do
    sudo install -d "$BACKUP/backend/$(dirname "$file")"
    sudo cp -a "$TARGET/$file" "$BACKUP/backend/$file"
done
sudo install -d "$BACKUP/public"
for file in "${ASSETS[@]}"; do sudo cp -a "$PUBLIC/$file" "$BACKUP/public/$file"; done
sudo cp -a "$POLLER/full_register_scan.py" "$BACKUP/full_register_scan.py"
echo "BACKUP=$BACKUP"
CHANGED=1
echo "=== RECURRING CAPTURE ==="
sudo install -o root -g root -m 0644 "$HERE/full_register_scan.py" "$POLLER/full_register_scan.py.new"
sudo mv -Tf "$POLLER/full_register_scan.py.new" "$POLLER/full_register_scan.py"
sudo systemctl restart rakurs-poller.service
systemctl is-active rakurs-poller.service
echo "=== PHYSICAL SIGNAL PROJECTION AND BOUNDED BACKFILL ==="
sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs-poller/mysql-ca.pem /opt/rakurs-poller/.venv/bin/python -m standalone.commission_dashboard_signals --apply
DB_APPLIED=1
echo "=== INSTALL WEB RELEASE ==="
for file in "${FILES[@]}"; do
    sudo install -o root -g rakurs -m 0640 "$HERE/$file" "$TARGET/$file.new"
    sudo mv -Tf "$TARGET/$file.new" "$TARGET/$file"
    sudo cmp "$HERE/$file" "$TARGET/$file"
done
for file in "${ASSETS[@]}"; do
    sudo install -o root -g root -m 0644 "$HERE/static/$file" "$PUBLIC/$file.new"
    sudo mv -Tf "$PUBLIC/$file.new" "$PUBLIC/$file"
    sudo cmp "$HERE/static/$file" "$PUBLIC/$file"
done
sudo systemctl restart rakurs-standalone.service
echo "=== AUTHENTICATED API ACCEPTANCE ==="
sudo -u rakurs env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret /var/lib/rakurs/.venv/bin/python - <<'PY'
import time,json
from datetime import datetime,timedelta,timezone
from standalone import app as m
with m.open_db() as db:
    with db.cursor() as cur:
        cur.execute("SELECT id,session_version FROM rakurs_users WHERE is_active=1 ORDER BY id LIMIT 1")
        account=cur.fetchone()
assert account
client=m.app.test_client()
with client.session_transaction(base_url="https://localhost") as s:
    s["uid"]=account["id"];s["ver"]=account["session_version"];s["at"]=int(time.time())
def get(path,**query):
    response=client.get(path,query_string=query,base_url="https://localhost")
    assert response.status_code==200,(path,response.status_code)
    return response.get_json()
keys=("pv_power","pv_energy_today","pv_energy_total","battery_soc","battery_power","battery_current","battery_capacity","grid_power","grid_l1_power","grid_l2_power","grid_l3_power","ct1_power","external_ct1_power","load_power","load_consumption_l1_power","load_consumption_l2_power","load_consumption_l3_power","output_power","output_l1_power","output_l2_power","output_l3_power","inverter_temperature","bms_voltage","bms_soc","bms_max_charge_current","bms_max_discharge_current")
required=("battery_power","battery_current","battery_capacity","load_power","load_consumption_l1_power","load_consumption_l2_power","load_consumption_l3_power","output_l1_power","output_l2_power","output_l3_power","ct1_power","external_ct1_power")
end=datetime.now(timezone.utc);start=end-timedelta(hours=6)
snapshot=get("/api/v1/parallel/snapshot")
assert len(snapshot["devices"])==2 and snapshot["aggregation_verified"] is False
for d in snapshot["devices"]:
    device=d["device_key"]
    values={}
    for i in range(0,len(keys),20):
        values.update(get("/api/v1/latest",device=device,keys=",".join(keys[i:i+20]))["values"])
    print("DEVICE",device)
    for key in keys:
        row=values.get(key,{})
        print("LATEST",key,json.dumps({"value":row.get("value_decimal"),"unit":row.get("unit"),"time":row.get("observed_at_utc"),"source":row.get("ingest_source")},ensure_ascii=False))
    for key in required:
        assert values.get(key,{}).get("value_decimal") is not None,(device,key,"missing latest")
    for key in ("battery_power","load_power","output_l1_power"):
        points=get("/api/v1/history/range",device=device,key=key,start=start.isoformat(),end=end.isoformat(),resolution="auto")["points"]
        print("HISTORY",device,key,len(points))
        assert points,(device,key,"missing history")
print("DASHBOARD_LATEST_AND_HISTORY=PASS")
PY
for service in rakurs-poller rakurs-decoder rakurs-standalone nginx; do echo "SERVICE=$service"; systemctl is-active "$service.service"; done
echo "RAKURS_V86_9_DEPLOY=PASS"
