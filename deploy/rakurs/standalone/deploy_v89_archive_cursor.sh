#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
BASE=5c2799292ca7428d8cff6786cb61b0484cedc6e5
TARGET=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
REPORT="$HOME/RAKURS-V89-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
ASSETS=(rakurs-v7.js rakurs-chart.js app.js app-stable-20261124.js app-parallel-twin-20261125.js)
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
assert "rakurs-chart.js?v=git-"+blob("rakurs-chart.js") in (p/"templates/index.html").read_text()
print("SYNTAX_AND_CACHE=PASS")
PY
for f in "${ASSETS[@]}"; do node --check "$HERE/static/$f"; done
for t in test_rakurs_v88_3_modbus_coverage.py test_rakurs_v88_bulk.py test_rakurs_parallel.py test_rakurs_full_register_scan.py; do
    sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 /var/lib/rakurs/.venv/bin/python "$ROOT/tests/$t" -q
done
node "$ROOT/tests/test_rakurs_v7_model.js"
node "$ROOT/tests/test_rakurs_chart.js"
api_check(){
sudo -u rakurs env PYTHONPATH="$1" PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret /var/lib/rakurs/.venv/bin/python - <<'PY'
import json,time
from standalone import app as m
with m.open_db() as db:
    with db.cursor() as cur:
        cur.execute("SELECT id,session_version FROM rakurs_users WHERE is_active=1 ORDER BY role='viewer' DESC,id LIMIT 1")
        account=cur.fetchone()
assert account
client=m.app.test_client()
with client.session_transaction(base_url="https://localhost") as s:
    s["uid"]=account["id"];s["ver"]=account["session_version"];s["at"]=int(time.time())
from datetime import datetime, timedelta
from decimal import Decimal
for device,expected in (("deye_inverter_1",213),("deye_inverter_2",201)):
    r=client.get("/api/v1/modbus-fields",query_string={"device":device},base_url="https://localhost")
    assert r.status_code==200
    c=r.get_json()["coverage"]
    assert c["catalog"]==624 and c["active"]==expected and c["verified"]==expected,c
    print("MODBUS_COVERAGE",device,json.dumps(c),flush=True)
with m.app.app_context():
    sample=m.one("SELECT x.observed_at_utc,x.value_decimal FROM rakurs_samples x "
        "JOIN rakurs_signals s ON s.id=x.signal_id WHERE x.device_id=1 AND s.signal_key='pv_power' AND x.value_decimal IS NOT NULL AND x.observed_at_utc<=UTC_TIMESTAMP(6)-INTERVAL 5 MINUTE "
        "ORDER BY x.observed_at_utc DESC LIMIT 1")
assert sample and sample["observed_at_utc"] and sample["value_decimal"] is not None
at=sample["observed_at_utc"]
def frame(mode,stamp):
    start=time.monotonic()
    r=client.get("/api/v1/parallel/frame",query_string={"mode":mode,"at":stamp.isoformat(timespec="microseconds")+"Z"},base_url="https://localhost")
    assert r.status_code==200,(mode,r.status_code)
    data=r.get_json()
    assert len(data["devices"])==2 and data["frame_mode"]==mode
    assert data["aggregate_verified"] is False
    print("FRAME",mode,"cursor",data["at"],"elapsed_ms",round((time.monotonic()-start)*1000),
          "counts",[len(d["values"]) for d in data["devices"]],flush=True)
    for d in data["devices"]:
        for key,row in d["values"].items():
            actual=datetime.fromisoformat(row["observed_at_utc"].replace("Z","+00:00")).replace(tzinfo=None)
            delta=(stamp-actual)//timedelta(microseconds=1)
            if mode=="exact":assert delta==0
            else:assert 0<=delta<=90000000 and row["cursor_lag_us"]==delta
    return data
def check_oracle(data,stamp,mode):
    # Independent primary-key lookup for every expected channel, including
    # absent and NULL records. Do not assume that adjacent microseconds
    # have the same measurement, and do not compare Decimal formatting.
    with m.app.app_context():
        devices=m.parallel_registered_devices()
        for d in devices:
            actual=next(x for x in data["devices"] if x["device_key"]==d["device_key"])["values"]
            for key in m.PARALLEL_SIGNAL_KEYS:
                expected=m.one("SELECT x.observed_at_utc,x.value_decimal,x.quality,s.unit "
                    "FROM rakurs_samples x JOIN rakurs_signals s ON s.id=x.signal_id "
                    "WHERE x.device_id=%s AND s.signal_key=%s AND x.observed_at_utc BETWEEN %s AND %s "
                    "ORDER BY x.observed_at_utc DESC LIMIT 1",
                    (d["id"],key,stamp if mode=="exact" else stamp-timedelta(seconds=90),stamp))
                got=actual.get(key)
                def normalized(row):
                    if row is None:return None
                    t=row["observed_at_utc"]
                    if isinstance(t,str):t=datetime.fromisoformat(t.replace("Z","+00:00")).replace(tzinfo=None)
                    v=row["value_decimal"]
                    return (t,None if v is None else Decimal(str(v)),row["quality"],row["unit"])
                print("CURSOR_ORACLE",mode,d["device_key"],key,"API",normalized(got),"DB",normalized(expected),flush=True)
                assert normalized(got)==normalized(expected),(mode,d["device_key"],key,got,expected)
exact=frame("exact",at)
prior=frame("prior",at)
shifted_at=at+timedelta(microseconds=1)
shifted=frame("prior",shifted_at)
for data,stamp,mode in ((exact,at,"exact"),(prior,at,"prior"),(shifted,shifted_at,"prior")):
    check_oracle(data,stamp,mode)
for data in (exact,prior):
    row=next(d for d in data["devices"] if d["device_key"]=="deye_inverter_1")["values"]["pv_power"]
    print("PV_CURSOR",data["frame_mode"],row,flush=True)
    assert row["observed_at_utc"]==m.serialize(at),row
    assert Decimal(str(row["value_decimal"]))==Decimal(str(sample["value_decimal"])),(row,sample)
print("V89_CURSOR_API=PASS")
PY
}
echo "=== CANDIDATE REAL API ==="
api_check "$ROOT/deploy/rakurs"
BACKUP="$(sudo mktemp -d /var/backups/rakurs-v89.XXXXXXXX)"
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
echo "RAKURS_V89_DEPLOY=PASS"
