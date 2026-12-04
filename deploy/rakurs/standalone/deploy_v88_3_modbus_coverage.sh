#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
BASE=c35e4501444652db75416d2d048319e2f48cef70
TARGET=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
REPORT="$HOME/RAKURS-V88-3-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
ASSETS=(rakurs-v7.js rakurs-register-routes.js app.js app-stable-20261124.js app-parallel-twin-20261125.js)
FILES=(app.py templates/index.html)
for f in "${ASSETS[@]}"; do FILES+=("static/$f"); done
BACKUP=""
CHANGED=0
cleanup(){
    local status=$?
    set +e
    if [ "$status" -ne 0 ] && [ "$CHANGED" -eq 1 ]; then
        echo "=== WEB ROLLBACK ==="
        for f in "${FILES[@]}"; do
            sudo cp -a "$BACKUP/backend/$f" "$TARGET/$f.rollback" && sudo mv -Tf "$TARGET/$f.rollback" "$TARGET/$f" || echo "ROLLBACK_FAILED=$f"
        done
        for f in "${ASSETS[@]}"; do
            sudo cp -a "$BACKUP/public/$f" "$PUBLIC/$f.rollback" && sudo mv -Tf "$PUBLIC/$f.rollback" "$PUBLIC/$f" || echo "ROLLBACK_FAILED=$f"
        done
        sudo systemctl restart rakurs-standalone.service
        systemctl is-active rakurs-standalone.service
    fi
    echo "EXIT_STATUS=$status"
    echo "REPORT=$REPORT"
}
trap cleanup EXIT
sudo -v
git -C "$ROOT" merge-base --is-ancestor "$BASE" HEAD
echo "=== ACTIVE INTEGRITY ==="
for f in "${FILES[@]}"; do git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$f" | sudo cmp - "$TARGET/$f"; done
for f in "${ASSETS[@]}"; do sudo cmp "$TARGET/static/$f" "$PUBLIC/$f"; done
git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/decoder_worker.py" | sudo cmp - /opt/rakurs-decoder/standalone/decoder_worker.py
git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/full_register_scan.py" | sudo cmp - /opt/rakurs-poller/standalone/full_register_scan.py
echo "BASE_INTEGRITY=PASS"
echo "=== TESTS ==="
python3 - "$HERE" <<'PY'
import hashlib,sys
from pathlib import Path
p=Path(sys.argv[1])
compile((p/"app.py").read_bytes(),"app.py","exec")
def blob(f):
    b=(p/"static"/f).read_bytes()
    return hashlib.sha1(b"blob "+str(len(b)).encode()+bytes([0])+b).hexdigest()[:16]
for f in ("app.js","app-stable-20261124.js","app-parallel-twin-20261125.js"):
    assert 'key==="registers"?"git-'+blob("rakurs-register-routes.js")+'"' in (p/"static"/f).read_text()
assert "app-parallel-twin-20261125.js?v=git-"+blob("app-parallel-twin-20261125.js") in (p/"templates/index.html").read_text()
assert "rakurs-v7.js?v=git-"+blob("rakurs-v7.js") in (p/"templates/index.html").read_text()
print("SYNTAX_AND_CACHE=PASS")
PY
for f in "${ASSETS[@]}"; do node --check "$HERE/static/$f"; done
for t in test_rakurs_v88_3_modbus_coverage.py test_rakurs_v88_bulk.py test_rakurs_parallel.py test_rakurs_full_register_scan.py; do
    sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 /var/lib/rakurs/.venv/bin/python "$ROOT/tests/$t" -q
done
node "$ROOT/tests/test_rakurs_v7_model.js"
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
for device,expected in (("deye_inverter_1",198),("deye_inverter_2",188)):
    start=time.monotonic()
    r=client.get("/api/v1/modbus-fields",query_string={"device":device},base_url="https://localhost")
    assert r.status_code==200,(device,r.status_code)
    data=r.get_json(); fields=data["fields"]; c=data["coverage"]
    print("MODBUS_COVERAGE",device,json.dumps(c), "elapsed_ms",round((time.monotonic()-start)*1000),flush=True)
    assert len(fields)==len({f["field_key"] for f in fields})==c["catalog"]==624
    assert c["active"]==expected,(device,c)
    assert c["fresh"]+c["archived"]==c["verified"]
    assert c["verified"]+c["unverified"]+c["missing"]==624
    assert c["verified"]+c["active_without_evidence"]==expected
    assert c["verified"]>0
    for f in fields:
        if f["coverage_state"]=="fresh":
            assert f["physical_verified"]==1 and 0<=f["age_seconds"]<=120
        if f["physical_verified"]==1:
            assert f["binding_active"]==1 and f["ingest_source"]=="rakurs_verified_decoder"
        if f["binding_active"] and f["coverage_state"] in ("missing","unverified"):
            print("ACTIVE_WITHOUT_CURRENT_EVIDENCE",device,f["field_key"],f["field_name"],flush=True)
    assert next(f for f in fields if f["field_key"]=="p3_0004")["physical_verified"]==1
    for key in ("p3_0004","p3_0010","p3_0220","p3_0155"):
        row=next(f for f in fields if f["field_key"]==key)
        print("FIELD",device,key,row["coverage_state"],row["value_decimal"],row["value_text"],row["observed_at_utc"],flush=True)
print("V88_3_COVERAGE_API=PASS")
PY
}
echo "=== CANDIDATE REAL API ==="
api_check "$ROOT/deploy/rakurs"
BACKUP="$(sudo mktemp -d /var/backups/rakurs-v88-3.XXXXXXXX)"
for f in "${FILES[@]}"; do sudo install -d "$BACKUP/backend/$(dirname "$f")"; sudo cp -a "$TARGET/$f" "$BACKUP/backend/$f"; done
sudo install -d "$BACKUP/public"
for f in "${ASSETS[@]}"; do sudo cp -a "$PUBLIC/$f" "$BACKUP/public/$f"; done
echo "BACKUP=$BACKUP"
CHANGED=1
for f in "${FILES[@]}"; do
    sudo cp -a "$TARGET/$f" "$TARGET/$f.new"
    sudo sh -c 'cat "$1" > "$2"' sh "$HERE/$f" "$TARGET/$f.new"
    sudo mv -Tf "$TARGET/$f.new" "$TARGET/$f"
    sudo cmp "$HERE/$f" "$TARGET/$f"
done
for f in "${ASSETS[@]}"; do
    sudo cp -a "$PUBLIC/$f" "$PUBLIC/$f.new"
    sudo sh -c 'cat "$1" > "$2"' sh "$HERE/static/$f" "$PUBLIC/$f.new"
    sudo mv -Tf "$PUBLIC/$f.new" "$PUBLIC/$f"
    sudo cmp "$HERE/static/$f" "$PUBLIC/$f"
done
sudo systemctl restart rakurs-standalone.service
echo "=== PRODUCTION REAL API ==="
api_check /opt/rakurs
for service in rakurs-poller rakurs-decoder rakurs-standalone nginx; do
    echo "SERVICE=$service"; systemctl is-active "$service.service"
done
echo "MYSQL_MEASUREMENT_WRITES=0 MODBUS_COMMANDS=0 CHECKPOINT_RESET=0"
echo "RAKURS_V88_3_DEPLOY=PASS"
