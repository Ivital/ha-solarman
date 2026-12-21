#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
# Deploy reviewed verified_decode.py to /opt/rakurs-decoder from exact green main SHA.
# Preserves rakurs-poller, nginx, decoder checkpoint and existing bindings. Rolls back on error.
usage(){
    echo "Usage: deploy_decoder_verified_decode_main.sh <40-hex-sha>" >&2
    exit 2
}
[[ $# == 1 ]] || usage
EXPECTED=$1
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]] || usage

REPO=/home/ivital/deye-monitoring-src
TARGET=/opt/rakurs-decoder/standalone
FILE=verified_decode.py
REPORT="$HOME/RAKURS-DECODER-VD-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1

BACKUP=""
CHANGED=0
cleanup(){
    local status=$?
    set +e
    if [ "$status" -ne 0 ] && [ "$CHANGED" -eq 1 ]; then
        echo "=== DECODER ROLLBACK ==="
        sudo cp -a "$BACKUP/$FILE" "$TARGET/$FILE.rollback" &&
            sudo mv -Tf "$TARGET/$FILE.rollback" "$TARGET/$FILE" ||
            echo "ROLLBACK_FAILED=$FILE"
        sudo systemctl restart rakurs-decoder.service
        systemctl show rakurs-decoder.service -p ActiveState -p SubState -p MainPID
        sudo journalctl -u rakurs-decoder.service -n 30 --no-pager -o cat
    fi
    echo "EXIT_STATUS=$status"
    echo "REPORT=$REPORT"
}
trap cleanup EXIT

sudo -v
test "$(git -C "$REPO" rev-parse HEAD)" = "$EXPECTED"

echo "=== PRE-FLIGHT SYNC CHECK ==="
sudo cmp -s "/opt/rakurs/standalone/$FILE" "$REPO/deploy/rakurs/standalone/$FILE" || {
    echo "ERROR: deploy web first so /opt/rakurs/standalone/$FILE matches $EXPECTED" >&2
    exit 1
}

echo "=== DECODER UNIT TESTS ==="
for t in test_rakurs_verified_decode.py test_rakurs_c062_identity.py; do
    sudo env PYTHONPATH="$REPO/deploy/rakurs" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
        /var/lib/rakurs/.venv/bin/python "$REPO/tests/$t" -v
done

echo "=== BACKUP & ATOMIC INSTALL ==="
BACKUP="$(sudo mktemp -d /var/backups/rakurs-decoder-vd.XXXXXXXX)"
sudo cp -a "$TARGET/$FILE" "$BACKUP/$FILE"
echo "BACKUP=$BACKUP"
CHANGED=1
sudo cp -a "$TARGET/$FILE" "$TARGET/$FILE.new"
sudo sh -c 'cat "$1" > "$2"' sh "$REPO/deploy/rakurs/standalone/$FILE" "$TARGET/$FILE.new"
sudo mv -Tf "$TARGET/$FILE.new" "$TARGET/$FILE"
sudo cmp "$REPO/deploy/rakurs/standalone/$FILE" "$TARGET/$FILE"
sudo cmp "/opt/rakurs/standalone/$FILE" "$TARGET/$FILE"
echo "WEB_DECODER_SYNC=MATCH"

sudo systemctl restart rakurs-decoder.service

echo "=== DECODER HEALTH CHECK ==="
sudo -u rakurs-decoder env PYTHONPATH=/opt/rakurs-decoder PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
    RAKURS_DECODER_PASSWORD_FILE=/etc/rakurs-decoder/mysql_password \
    RAKURS_MYSQL_CA_FILE=/etc/rakurs-decoder/mysql-ca.pem \
    RAKURS_MYSQL_REQUIRE_TLS=1 \
    /opt/rakurs-decoder/.venv/bin/python - <<'PY'
import json, subprocess, time
from standalone.decoder_worker import connect

def service():
    return dict(
        line.split("=", 1)
        for line in subprocess.check_output(
            ["systemctl", "show", "rakurs-decoder.service", "-p", "ActiveState", "-p", "SubState", "-p", "MainPID", "-p", "NRestarts"],
            text=True,
        ).splitlines()
    )

def snapshot():
    db = connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute(
                "SELECT last_poll_id, updated_at_utc, "
                "(SELECT MAX(id) FROM rakurs_modbus_poll_runs) AS newest_poll_id, "
                "TIMESTAMPDIFF(SECOND, updated_at_utc, UTC_TIMESTAMP(6)) AS checkpoint_age_seconds "
                "FROM rakurs_decoder_progress WHERE id=1"
            )
            row = cur.fetchone()
            assert row is not None
            cur.execute(
                "SELECT device_id, COUNT(*) AS enabled FROM rakurs_decoder_bindings "
                "WHERE enabled=1 GROUP BY device_id ORDER BY device_id"
            )
            row["bindings"] = cur.fetchall()
        db.rollback()
        return row
    finally:
        db.close()

first = stable = stable_since = None
for attempt in range(19):
    state = service()
    row = snapshot()
    print("DECODER_HEALTH", attempt, json.dumps({"service": state, **row}, default=str), flush=True)
    assert {b["device_id"] for b in row["bindings"]} == {1, 2}, row["bindings"]
    if state["ActiveState"] == "active" and state["SubState"] == "running" and int(state["MainPID"]) > 0:
        key = (state["MainPID"], state["NRestarts"])
        if stable != key:
            stable = key
            first = row["last_poll_id"]
            stable_since = time.monotonic()
        elif (
            time.monotonic() - stable_since >= 15
            and row["last_poll_id"] > first
            and 0 <= row["checkpoint_age_seconds"] <= 60
            and 0 <= row["newest_poll_id"] - row["last_poll_id"] <= 128
        ):
            print("DECODER_PROGRESS_HEALTH=PASS", flush=True)
            break
    else:
        stable = first = stable_since = None
    if attempt < 18:
        time.sleep(5)
else:
    raise SystemExit("DECODER_PROGRESS_HEALTH=FAIL")
PY

for svc in rakurs-poller rakurs-decoder rakurs-standalone nginx; do
    echo "SERVICE=$svc"
    systemctl is-active "$svc.service"
done
echo "MODBUS_COMMANDS=0 CHECKPOINT_RESET=0 BINDINGS_CHANGED=0"
echo "DECODER_VERIFIED_DECODE_DEPLOY=PASS"
