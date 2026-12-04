#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
BASE=dc540d24fefcdec314dad5c7300da6fdaa30f3ef
TARGET=/opt/rakurs-decoder/standalone
REPORT="$HOME/RAKURS-V88-2-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
BACKUP=""
CHANGED=0
cleanup(){
    local status=$?
    set +e
    if [ "$status" -ne 0 ] && [ "$CHANGED" -eq 1 ]; then
        echo "=== DECODER ROLLBACK ==="
        sudo cp -a "$BACKUP/decoder_worker.py" "$TARGET/decoder_worker.py.rollback" &&
            sudo mv -Tf "$TARGET/decoder_worker.py.rollback" "$TARGET/decoder_worker.py" ||
            echo "ROLLBACK_FAILED=decoder_worker.py"
        sudo systemctl restart rakurs-decoder.service
        systemctl show rakurs-decoder.service -p ActiveState -p SubState -p MainPID
        sudo journalctl -u rakurs-decoder.service -n 40 --no-pager -o cat
    fi
    echo "EXIT_STATUS=$status"
    echo "REPORT=$REPORT"
}
trap cleanup EXIT
sudo -v
git -C "$ROOT" merge-base --is-ancestor "$BASE" HEAD
echo "=== ACTIVE INTEGRITY ==="
for f in decoder_worker.py verified_decode.py; do
    git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$f" | sudo cmp - "$TARGET/$f"
done
git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/full_register_scan.py" | sudo cmp - /opt/rakurs-poller/standalone/full_register_scan.py
git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/app.py" | sudo cmp - /opt/rakurs/standalone/app.py
echo "BASE_INTEGRITY=PASS"
echo "=== DECODER TESTS ==="
sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 /var/lib/rakurs/.venv/bin/python "$ROOT/tests/test_rakurs_verified_decode.py" -v
sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 /opt/rakurs-decoder/.venv/bin/python "$ROOT/tests/test_rakurs_v88_2_decoder_recovery.py" -v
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
stable_since=None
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
            stable_since=time.monotonic()
        elif time.monotonic()-stable_since>=15 and row["last_poll_id"]>first and 0<=row["checkpoint_age_seconds"]<=60 and 0<=row["newest_poll_id"]-row["last_poll_id"]<=128:
            print("DECODER_PROGRESS_HEALTH=PASS",flush=True)
            break
    else:
        stable=None
        first=None
        stable_since=None
    if attempt<18:time.sleep(5)
else:
    raise SystemExit("DECODER_PROGRESS_HEALTH=FAIL")
PY
}
echo "=== BACKUP ==="
BACKUP="$(sudo mktemp -d /var/backups/rakurs-v88-2.XXXXXXXX)"
sudo cp -a "$TARGET/decoder_worker.py" "$BACKUP/decoder_worker.py"
echo "BACKUP=$BACKUP"
CHANGED=1
sudo cp -a "$TARGET/decoder_worker.py" "$TARGET/decoder_worker.py.new"
sudo sh -c 'cat "$1" > "$2"' sh "$HERE/decoder_worker.py" "$TARGET/decoder_worker.py.new"
sudo mv -Tf "$TARGET/decoder_worker.py.new" "$TARGET/decoder_worker.py"
sudo cmp "$HERE/decoder_worker.py" "$TARGET/decoder_worker.py"
sudo systemctl restart rakurs-decoder.service
decoder_health AFTER
for service in rakurs-poller rakurs-decoder rakurs-standalone nginx; do
    echo "SERVICE=$service"
    systemctl is-active "$service.service"
done
echo "MODBUS_COMMANDS=0 CHECKPOINT_RESET=0 BINDINGS_CHANGED=0"
echo "RAKURS_V88_2_DEPLOY=PASS"
